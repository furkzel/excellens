//! The immutable published revision: cross-sheet indexes and every read operation.

#[path = "discovery.rs"]
mod discovery;
use std::collections::{BTreeMap, HashMap};
use std::sync::Mutex;

use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyString, PyTuple};
use pyo3::BoundObject;

use crate::api::{Lease, ReadResult};
use crate::formula::{self, HIDES_DEPENDENTS, REASONS};
use crate::index::{self, Edge, Incoming, SAME_SHEET};
use crate::model::{coord, numeric, Cell, Source, Store};
use crate::{error, field, Reservation, Session, Staged, BATCH_LIMIT, STEP};

#[derive(Clone, Copy, PartialEq)]
enum Target {
    Sheet(usize),
    Restricted(usize),
    Missing,
}

pub(crate) struct Published {
    /// Aligned with `Session::inventory`; `None` for a restricted sheet.
    sheets: Vec<Option<Staged>>,
    index_of: HashMap<String, usize>,
    /// Per formula sheet, one entry per qualifier it uses.
    targets: Vec<Vec<Target>>,
    incoming: Vec<Incoming>,
    /// `(precedent sheet, formula sheet)` to reference count.
    edges: BTreeMap<(usize, usize), u64>,
    /// Per formula sheet: references into restricted sheets, and to unknown sheets.
    blocked: Vec<(u64, u64)>,
    /// Formulas whose dependencies the native index may miss.
    hiding: u64,
    strings: HashMap<u64, String>,
    strings_readable: bool,
    _memory: (Reservation, Option<Reservation>),
}

fn reason_names(bits: u16) -> Vec<&'static str> {
    REASONS
        .iter()
        .filter(|(bit, _)| bits & bit != 0)
        .map(|(_, name)| *name)
        .collect()
}

/// Sheet names are matched with Python's `str.casefold`, as PA01 does.
fn casefold(py: Python<'_>, text: &str) -> PyResult<String> {
    PyString::new(py, text).call_method0("casefold")?.extract()
}

pub(crate) fn build(
    session: &Session,
    py: Python<'_>,
    mut committed: HashMap<String, Staged>,
    strings: HashMap<u64, String>,
    strings_readable: bool,
    string_memory: Option<Reservation>,
) -> PyResult<Published> {
    let count = session.inventory.len();
    let mut folded = HashMap::new();
    let mut index_of = HashMap::new();
    let mut sheets = Vec::with_capacity(count);
    for (position, (id, name)) in session.inventory.iter().enumerate() {
        folded.insert(casefold(py, name)?, position);
        index_of.insert(id.clone(), position);
        sheets.push(committed.remove(id).filter(|s| !s.sheet.restricted));
    }

    let references: usize = sheets.iter().flatten().map(|s| s.analysis.refs.len()).sum();
    let mut memory = Reservation::new(py, &session.budget);
    memory
        .cover(
            py,
            references * 2 * std::mem::size_of::<Edge>() + count * 512 + STEP,
        )
        .map_err(|d| error(py, "commit", d))?;

    let mut targets = Vec::with_capacity(count);
    for (position, staged) in sheets.iter().enumerate() {
        let mut resolved = Vec::new();
        for name in staged.iter().flat_map(|s| &s.analysis.qualifiers) {
            resolved.push(match folded.get(&casefold(py, name)?) {
                Some(&at) if sheets[at].is_some() => Target::Sheet(at),
                Some(&at) => Target::Restricted(at),
                None => Target::Missing,
            });
        }
        debug_assert!(position == targets.len());
        targets.push(resolved);
    }

    let mut incoming: Vec<Incoming> = (0..count).map(|_| Incoming::default()).collect();
    let mut edges = BTreeMap::new();
    let mut blocked = vec![(0, 0); count];
    let mut hiding = 0;
    for position in 0..count {
        if session.cancelled(py)? {
            return Err(error(py, "commit", "cancelled"));
        }
        let Some(staged) = &mut sheets[position] else {
            continue;
        };
        hiding += staged
            .analysis
            .flagged
            .iter()
            .filter(|(_, r)| r & HIDES_DEPENDENTS != 0)
            .count() as u64;
        // The raw references move into the reverse index; precedents are re-read from text.
        let refs = std::mem::take(&mut staged.analysis.refs);
        let resolved = &targets[position];
        py.allow_threads(|| {
            for reference in refs {
                let target = match reference.qualifier {
                    SAME_SHEET => Target::Sheet(position),
                    id => resolved[id as usize],
                };
                match target {
                    Target::Sheet(at) => {
                        incoming[at].push(Edge {
                            bounds: reference.bounds,
                            sheet: position as u32,
                            cell: reference.cell,
                        });
                        *edges.entry((at, position)).or_insert(0) += 1;
                    }
                    Target::Restricted(_) => blocked[position].0 += 1,
                    Target::Missing => blocked[position].1 += 1,
                }
            }
        });
    }

    // Sorting the per-sheet indexes is independent work, shared among a bounded set of threads.
    let workers = session.worker_count().min(count.max(1));
    let token = session
        .budget
        .call_method1(py, "reserve", ("workers", workers));
    let (workers, token) = match token {
        Ok(token) => (workers, token),
        Err(_) => (
            1,
            session
                .budget
                .call_method1(py, "reserve", ("workers", 1))
                .map_err(|_| error(py, "commit", "worker_reservation"))?,
        ),
    };
    py.allow_threads(|| {
        let share = incoming.len().div_ceil(workers).max(1);
        std::thread::scope(|scope| {
            for part in incoming.chunks_mut(share) {
                scope.spawn(move || part.iter_mut().for_each(Incoming::seal));
            }
        });
    });
    session.budget.call_method1(py, "release", (token,))?;

    Ok(Published {
        sheets,
        index_of,
        targets,
        incoming,
        edges,
        blocked,
        hiding,
        strings,
        strings_readable,
        _memory: (memory, string_memory),
    })
}

struct Batch {
    data: PyObject,
    inspected: usize,
    eligible: usize,
    next: Option<usize>,
    coverage: &'static str,
    warnings: Vec<&'static str>,
}

fn object<'py, T: IntoPyObject<'py>>(py: Python<'py>, value: T) -> PyResult<PyObject> {
    Ok(value
        .into_pyobject(py)
        .map_err(Into::into)?
        .into_any()
        .into_bound()
        .unbind())
}

fn tuple(py: Python<'_>, items: Vec<PyObject>) -> PyResult<PyObject> {
    Ok(PyTuple::new(py, items)?.into_any().unbind())
}

/// `items[start..start + limit]` of a list of `total`.
fn window(total: usize, start: usize, limit: usize) -> (std::ops::Range<usize>, Option<usize>) {
    let end = total.min(start.saturating_add(limit));
    (start.min(total)..end, (end < total).then_some(end))
}

impl Published {
    /// PA01 `value()` for everything except date conversion, which the adapter owns.
    fn value(
        &self,
        py: Python<'_>,
        styles: &[String],
        cell: &Cell,
        raw: Option<&str>,
    ) -> PyResult<(String, PyObject)> {
        let text = |kind: &str, value: &str| Ok((kind.to_owned(), object(py, value)?));
        let empty = |kind: &str| Ok((kind.to_owned(), py.None()));
        match (cell.source, raw) {
            (Source::Inline, Some(value)) => text("text", value),
            (Source::Inline, None) => empty("blank"),
            (Source::Str, _) if cell.has_value => text("text", raw.unwrap_or("")),
            (_, None) => empty("blank"),
            (Source::Shared, Some(value)) => {
                match crate::model::integer(value, 0, i32::MAX as u64)
                    .and_then(|i| self.strings.get(&i))
                {
                    Some(found) => text("text", found),
                    None => empty("unavailable"),
                }
            }
            (Source::Bool, Some(flag @ ("0" | "1"))) => {
                let value = pyo3::types::PyBool::new(py, flag == "1")
                    .to_owned()
                    .into_any()
                    .unbind();
                Ok(("boolean".to_owned(), value))
            }
            (Source::Error, Some(value)) => text("error", value),
            (Source::IsoDate, Some(value)) => text("iso_date", value),
            (Source::Number, Some(value)) if numeric(value) => {
                let kind = if cell.style == 0 && styles.is_empty() {
                    "number"
                } else {
                    styles
                        .get(cell.style as usize)
                        .map_or("unknown", String::as_str)
                };
                text(kind, value)
            }
            _ => empty("unsupported"),
        }
    }

    /// `(row, col, kind, value, lexeme, formula, cache, shared)`
    fn cell(
        &self,
        py: Python<'_>,
        styles: &[String],
        staged: &Staged,
        at: usize,
        styled: bool,
    ) -> PyResult<PyObject> {
        let store: &Store = &staged.sheet.store;
        let cell = store.cell(at);
        let raw = store.get(cell.value);
        let (kind, value) = self.value(py, styles, &cell, raw)?;
        let lexeme = raw.filter(|_| cell.source == Source::Number);
        let formula = store.get(cell.formula);
        let cache = match formula {
            None => "none",
            Some(_) if cell.has_value && (raw.is_some() || cell.source == Source::Str) => "cached",
            Some(_) => "missing",
        };
        let info = index::shared_info(store, &cell);
        let shared = if info == (None, None, None) {
            py.None()
        } else {
            let anchor = match staged.analysis.anchors.get(&(at as u32)) {
                None => py.None(),
                Some(&from) => {
                    let from = store.cell(from as usize);
                    let covered = index::anchor_covers(store, &from, &cell);
                    object(
                        py,
                        (
                            store.get(from.formula),
                            from.row,
                            u32::from(from.col),
                            covered,
                        ),
                    )?
                }
            };
            object(py, (info.0, info.1, info.2, anchor))?
        };
        if styled {
            let style =
                (cell.explicit_style && cell.style != crate::model::NONE).then_some(cell.style);
            return object(
                py,
                (
                    cell.row,
                    u32::from(cell.col),
                    kind,
                    value,
                    lexeme,
                    formula,
                    cache,
                    shared,
                    style,
                ),
            );
        }
        object(
            py,
            (
                cell.row,
                u32::from(cell.col),
                kind,
                value,
                lexeme,
                formula,
                cache,
                shared,
            ),
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn cells(
        &self,
        py: Python<'_>,
        session: &Session,
        staged: &Staged,
        memory: &mut Reservation,
        styled: bool,
        formulas: bool,
        reverse: Option<(usize, usize, u32, u32)>,
        columns: (u32, u32),
        from: usize,
        to: usize,
        start: usize,
        limit: usize,
    ) -> PyResult<Batch> {
        let (range, mut next) = window(to - from, start, limit);
        let mut text_bytes = 0;
        let mut items = Vec::with_capacity(range.len());
        for offset in range {
            if offset % 4096 == 0 && session.cancelled(py)? {
                return Err(error(py, "read", "cancelled"));
            }
            // Repeated references to a large SST item can dwarf the tuple count.
            let store = &staged.sheet.store;
            let at = if formulas {
                staged.analysis.formula_cells[from + offset] as usize
            } else {
                from + offset
            };
            if let Some((src, dst, row, col)) = reverse {
                if staged.analysis.local_points[from + offset]
                    && (src != dst
                        || !self.incoming[dst].contains_point(row, col, src as u32, at as u32))
                {
                    continue;
                }
            }
            let cell = store.cell(at);
            if !(columns.0..=columns.1).contains(&u32::from(cell.col)) {
                continue;
            }
            let shared = index::shared_index(store, &cell).and_then(|i| self.strings.get(&i));
            let anchor = staged
                .analysis
                .anchors
                .get(&(at as u32))
                .and_then(|&i| store.get(store.cell(i as usize).formula));
            let (kind, si, reference) = index::shared_info(store, &cell);
            let size = if formulas {
                512 + store.get(cell.formula).map_or(0, |s| s.len().min(256) * 96)
            } else {
                0
            } + 4 * [
                store.get(cell.value),
                store.get(cell.formula),
                shared.map(String::as_str),
                anchor,
                kind,
                si,
                reference,
            ]
            .into_iter()
            .flatten()
            .map(str::len)
            .sum::<usize>();
            if !items.is_empty() && text_bytes + size > 512 * 1024 {
                next = Some(offset);
                break;
            }
            text_bytes += size;
            memory
                .cover(py, limit * 512 + text_bytes)
                .map_err(|d| error(py, "read", d))?;
            let item = self.cell(py, &session.styles, staged, at, styled)?;
            if formulas {
                let shape = store
                    .get(cell.formula)
                    .and_then(|s| discovery::direct(s, cell.row, u32::from(cell.col)));
                items.push(object(
                    py,
                    (item, staged.analysis.formula_ordinals[from + offset], shape),
                )?);
            } else {
                items.push(item);
            }
        }
        Ok(Batch {
            inspected: next.unwrap_or(to - from).saturating_sub(start),
            data: tuple(py, items)?,
            eligible: to - from,
            next,
            coverage: "exact",
            warnings: Vec::new(),
        })
    }

    /// `(status, sheet_id, first_row, first_col, last_row, last_col, qualifier)`
    fn precedents(
        &self,
        py: Python<'_>,
        session: &Session,
        position: usize,
        staged: &Staged,
        at: usize,
    ) -> PyResult<PyObject> {
        let store = &staged.sheet.store;
        let Some((text, shift, _)) = index::formula_source(store, &staged.analysis, at as u32)
        else {
            return tuple(py, Vec::new());
        };
        let mut items = Vec::new();
        for reference in formula::parse(text, shift).references {
            let target = match &reference.sheet {
                None => Target::Sheet(position),
                Some(name) => {
                    let id = staged.analysis.qualifiers.iter().position(|q| q == name);
                    id.map_or(Target::Missing, |id| self.targets[position][id])
                }
            };
            let (r1, c1, r2, c2) = reference.bounds;
            let item = match target {
                Target::Sheet(to) => object(
                    py,
                    (
                        "resolved",
                        &session.inventory[to].0,
                        r1,
                        c1,
                        r2,
                        c2,
                        py.None(),
                    ),
                )?,
                // Restricted targets disclose the sheet id only.
                Target::Restricted(to) => object(
                    py,
                    (
                        "restricted",
                        &session.inventory[to].0,
                        py.None(),
                        py.None(),
                        py.None(),
                        py.None(),
                        py.None(),
                    ),
                )?,
                Target::Missing => object(
                    py,
                    (
                        "missing_sheet",
                        py.None(),
                        r1,
                        c1,
                        r2,
                        c2,
                        reference.sheet.as_deref(),
                    ),
                )?,
            };
            items.push(item);
        }
        tuple(py, items)
    }

    fn structure(&self, py: Python<'_>, position: usize, staged: &Staged) -> PyResult<PyObject> {
        let (sheet, analysis) = (&staged.sheet, &staged.analysis);
        let out = PyDict::new(py);
        out.set_item("rows", sheet.rows)?;
        out.set_item("stored_cells", sheet.cells)?;
        out.set_item("populated_cells", analysis.populated)?;
        out.set_item("formula_cells", analysis.formulas)?;
        out.set_item("missing_cache", analysis.missing_cache)?;
        out.set_item("error_cells", analysis.errors)?;
        out.set_item("observed_rows", analysis.max_row)?;
        out.set_item("observed_cols", analysis.max_col)?;
        out.set_item("hidden_rows", sheet.hidden_rows)?;
        out.set_item(
            "hidden_columns",
            PyTuple::new(py, sheet.hidden_columns.iter())?,
        )?;
        out.set_item("merges", PyTuple::new(py, sheet.merges.iter())?)?;
        out.set_item("merge_limit", sheet.merge_limit)?;
        let columns = PyDict::new(py);
        for (column, stats) in &analysis.columns {
            let facts = PyDict::new(py);
            for (name, value) in [
                ("non_blank", stats.non_blank),
                ("numbers", stats.numbers),
                ("dates", stats.dates),
                ("text", stats.text),
                ("shared", stats.shared),
                ("booleans", stats.booleans),
                ("errors", stats.errors),
                ("other", stats.other),
                ("formulas", stats.formulas),
            ] {
                facts.set_item(name, value)?;
            }
            columns.set_item(column, facts)?;
        }
        out.set_item("columns", columns)?;
        out.set_item("functions", analysis.functions.clone())?;
        let mut reasons = BTreeMap::new();
        for (_, bits) in &analysis.flagged {
            for name in reason_names(*bits) {
                *reasons.entry(name).or_insert(0u64) += 1;
            }
        }
        out.set_item("unresolved_reasons", reasons)?;
        out.set_item("restricted_references", self.blocked[position].0)?;
        out.set_item("missing_sheet_references", self.blocked[position].1)?;
        Ok(out.into_any().unbind())
    }

    pub(crate) fn read(
        &self,
        session: &Session,
        py: Python<'_>,
        operation: &str,
        scope: &str,
        request: &Bound<'_, PyAny>,
    ) -> PyResult<Lease> {
        let job_id: String = field(request, "job_id")?;
        let generation: u64 = field(request, "generation")?;
        let wanted: u64 = field(request, "revision")?;
        let limit: usize = field(request, "batch_limit")?;
        let cursor: Option<Vec<u8>> = field(request, "cursor")?;
        let revision = session.revision;
        if wanted != revision {
            return Err(error(py, "read", "stale"));
        }
        if limit == 0 || limit > BATCH_LIMIT {
            return Err(error(py, "read", "batch_limit"));
        }
        let prefix = format!("{revision}\x00{operation}\x00{scope}\x00");
        let start = match &cursor {
            None => 0,
            Some(bytes) => std::str::from_utf8(bytes)
                .ok()
                .and_then(|c| c.strip_prefix(&prefix))
                .and_then(|c| c.parse::<usize>().ok())
                .ok_or_else(|| error(py, "read", "stale"))?,
        };
        let mut memory = Reservation::new(py, &session.budget);
        memory
            .cover(py, limit * 512)
            .map_err(|d| error(py, "read", d))?;
        let batch = self.batch(
            session,
            py,
            operation,
            scope,
            start,
            limit,
            &mut memory,
            request,
        )?;

        let result = ReadResult {
            job_id,
            generation,
            revision,
            scope: scope.to_owned(),
            coverage: batch.coverage.to_owned(),
            inspected: batch.inspected as u64,
            eligible: (batch.coverage != "none").then_some(batch.eligible as u64),
            truncation: batch.next.map(|_| "batch_limit".to_owned()),
            warnings: PyTuple::new(py, batch.warnings)?.unbind(),
            data: batch.data,
            next_cursor: batch.next.map(|at| {
                PyBytes::new(py, format!("{prefix}{at}").as_bytes())
                    .into_any()
                    .unbind()
            }),
        };
        Ok(Lease {
            result: Py::new(py, result)?,
            memory: Mutex::new(Some(memory)),
        })
    }

    fn batch(
        &self,
        session: &Session,
        py: Python<'_>,
        operation: &str,
        scope: &str,
        start: usize,
        limit: usize,
        memory: &mut Reservation,
        request: &Bound<'_, PyAny>,
    ) -> PyResult<Batch> {
        let bad = || error(py, "read", "scope");
        if operation == "dependencies" {
            if scope != "*" {
                return Err(bad());
            }
            let (range, next) = window(self.edges.len(), start, limit);
            let mut items = Vec::with_capacity(range.len());
            for (&(precedent, dependent), &references) in
                self.edges.iter().skip(range.start).take(range.len())
            {
                items.push(object(
                    py,
                    (
                        &session.inventory[precedent].0,
                        &session.inventory[dependent].0,
                        references,
                    ),
                )?);
            }
            return Ok(Batch {
                inspected: items.len(),
                data: tuple(py, items)?,
                eligible: self.edges.len(),
                next,
                coverage: if self.hiding == 0 { "exact" } else { "partial" },
                warnings: if self.hiding == 0 {
                    Vec::new()
                } else {
                    vec!["unresolved_formulas"]
                },
            });
        }
        if !matches!(
            operation,
            "observations"
                | "aggregate"
                | "discovery"
                | "formula_page"
                | "projection"
                | "styled_page"
                | "page"
                | "formulas"
                | "lineage"
                | "structure"
                | "regions"
        ) {
            return Err(error(py, "read", "operation"));
        }

        let (id, rest) = match operation {
            "projection" | "styled_page" | "page" | "lineage" => {
                scope.split_once('!').ok_or_else(bad)?
            }
            "formulas" | "formula_page" => scope.split_once('?').unwrap_or((scope, "")),
            _ => (scope, ""),
        };
        let position = *self.index_of.get(id).ok_or_else(bad)?;
        let Some(staged) = &self.sheets[position] else {
            return Ok(Batch {
                data: tuple(py, Vec::new())?,
                inspected: 0,
                eligible: 0,
                next: None,
                coverage: "none",
                warnings: vec!["restricted"],
            });
        };
        let store = &staged.sheet.store;
        let single = |data: PyObject| Batch {
            data,
            inspected: 1,
            eligible: 1,
            next: None,
            coverage: "exact",
            warnings: Vec::new(),
        };
        let mut batch = match operation {
            "aggregate" if start == 0 => {
                single(discovery::aggregate(py, session, request, memory)?)
            }
            "discovery" if start == 0 => {
                single(self.discovery(py, session, staged, request, memory)?)
            }
            "formula_page" => {
                let (reverse, to) = if rest.is_empty() {
                    (None, staged.analysis.formula_cells.len())
                } else {
                    let (target, rest) = rest.split_once('!').ok_or_else(bad)?;
                    let (address, cap) = rest.split_once(':').ok_or_else(bad)?;
                    let cap: u32 = cap.parse().map_err(|_| bad())?;
                    let dst = *self
                        .index_of
                        .get(target)
                        .filter(|&&i| self.sheets[i].is_some())
                        .ok_or_else(bad)?;
                    let (r, c) = coord(address).ok_or_else(bad)?;
                    (
                        Some((position, dst, r, c)),
                        staged
                            .analysis
                            .formula_ordinals
                            .partition_point(|&n| n <= cap),
                    )
                };
                self.cells(
                    py,
                    session,
                    staged,
                    memory,
                    true,
                    true,
                    reverse,
                    (1, 16384),
                    0,
                    to,
                    start,
                    limit,
                )?
            }
            "observations" => self.cells(
                py,
                session,
                staged,
                memory,
                false,
                false,
                None,
                (1, 16384),
                0,
                store.len(),
                start,
                limit,
            )?,
            "page" | "styled_page" | "projection" => {
                let (rest, columns) = if operation == "projection" {
                    let (rows, cols) = rest.split_once('!').ok_or_else(bad)?;
                    let (l, r) = cols.split_once(':').ok_or_else(bad)?;
                    let (l, r): (u32, u32) =
                        (l.parse().map_err(|_| bad())?, r.parse().map_err(|_| bad())?);
                    if l == 0 || r < l || r > 16384 {
                        return Err(bad());
                    }
                    (rows, (l, r))
                } else {
                    (rest, (1, 16384))
                };
                let (first, last) = rest.split_once(':').ok_or_else(bad)?;
                let first: u32 = first.parse().map_err(|_| bad())?;
                let last: u32 = last.parse().map_err(|_| bad())?;
                if first == 0 || last < first {
                    return Err(bad());
                }
                let from = index::first_in_row(store, first);
                let to = index::first_in_row(store, last.saturating_add(1));
                self.cells(
                    py,
                    session,
                    staged,
                    memory,
                    operation != "page",
                    false,
                    None,
                    columns,
                    from,
                    to,
                    start,
                    limit,
                )?
            }
            "structure" => single(self.structure(py, position, staged)?),
            "regions" => {
                let out = PyDict::new(py);
                out.set_item(
                    "pa01_window",
                    PyTuple::new(py, staged.analysis.window_blocks.iter())?,
                )?;
                out.set_item("all", PyTuple::new(py, staged.analysis.blocks.iter())?)?;
                single(out.into_any().unbind())
            }
            "formulas" => {
                if !matches!(rest, "" | "unresolved") {
                    return Err(bad());
                }
                let (flagged, all) = (&staged.analysis.flagged, &staged.analysis.formula_cells);
                let unresolved = rest == "unresolved";
                let total = if unresolved { flagged.len() } else { all.len() };
                let (range, next) = window(total, start, limit);
                let mut items = Vec::with_capacity(range.len());
                for position in range {
                    let at = if unresolved {
                        flagged[position].0
                    } else {
                        all[position]
                    };
                    let cell = store.cell(at as usize);
                    let source = index::formula_source(store, &staged.analysis, at);
                    let (text, shift, anchor) = source.unwrap_or(("", (0, 0), at));
                    let origin = store.cell(anchor as usize);
                    let bits = flagged
                        .binary_search_by_key(&at, |f| f.0)
                        .map_or(0, |i| flagged[i].1);
                    let reasons = reason_names(bits);
                    items.push(object(
                        py,
                        (
                            cell.row,
                            u32::from(cell.col),
                            text,
                            shift,
                            (origin.row, u32::from(origin.col)),
                            PyTuple::new(py, reasons)?,
                        ),
                    )?);
                }
                Batch {
                    inspected: items.len(),
                    data: tuple(py, items)?,
                    eligible: total,
                    next,
                    coverage: "exact",
                    warnings: Vec::new(),
                }
            }
            "lineage" => {
                let (row, col) = coord(rest).ok_or_else(bad)?;
                let at = index::find_cell(store, row, col);
                let precedents = match (at, start) {
                    (Some(at), 0) => self.precedents(py, session, position, staged, at)?,
                    _ => tuple(py, Vec::new())?,
                };
                let found = self.incoming[position].dependents(row, col);
                let (range, next) = window(found.len(), start, limit);
                let mut items = Vec::with_capacity(range.len());
                for &(from, cell) in &found[range] {
                    if let Some(source) = &self.sheets[from as usize] {
                        let cell = source.sheet.store.cell(cell as usize);
                        items.push(object(
                            py,
                            (
                                &session.inventory[from as usize].0,
                                cell.row,
                                u32::from(cell.col),
                            ),
                        )?);
                    }
                }
                let out = PyDict::new(py);
                let inspected = items.len();
                out.set_item("precedents", precedents)?;
                out.set_item("dependents", tuple(py, items)?)?;
                Batch {
                    data: out.into_any().unbind(),
                    inspected,
                    eligible: found.len(),
                    next,
                    coverage: if self.hiding == 0 { "exact" } else { "partial" },
                    warnings: if self.hiding == 0 {
                        Vec::new()
                    } else {
                        vec!["unresolved_formulas"]
                    },
                }
            }
            _ => return Err(error(py, "read", "operation")),
        };
        if !self.strings_readable
            && matches!(
                operation,
                "formula_page"
                    | "projection"
                    | "aggregate"
                    | "discovery"
                    | "observations"
                    | "styled_page"
                    | "page"
            )
        {
            batch.warnings.push("shared_strings_restricted");
        }
        Ok(batch)
    }
}
