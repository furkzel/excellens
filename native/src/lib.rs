//! Unified analysis engine: one checked parse per sheet, private staging, one atomic
//! publication, then indexed reads. No lock is held while Python code can run.

mod api;
mod expat;
mod formula;
mod index;
mod model;
mod publish;
mod scan;

use std::collections::{HashMap, HashSet};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, Mutex, MutexGuard};

use pyo3::create_exception;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyTuple};

use crate::api::{Candidate, Lease};
use crate::index::Analysis;
use crate::publish::Published;
use crate::scan::{Kind, Limits, Scanner, Sheet, Totals};

const ENGINE_VERSION: &str = "4.0.0.dev4";
const CHUNK_BYTES: usize = 65_536;
const BATCH_LIMIT: usize = 10_000;
/// Reservation granularity, and the room kept free before each chunk is parsed.
pub(crate) const STEP: usize = 256 << 10;
const HEADROOM: usize = 2 << 20;
/// Cells analyzed between cancellation polls and reservation checks.
const ANALYSIS_BATCH: usize = 4096;

create_exception!(excellens_native, NativeError, PyException);

fn code_for(detail: &str) -> &'static str {
    match detail {
        "xml_forbidden" => "POLICY",
        "xml_invalid" | "xml_root" | "row_order" | "cell_order" => "INVALID",
        "xml_limit"
        | "xml_record_limit"
        | "cell_budget"
        | "shared_string_budget"
        | "chunk_limit"
        | "batch_limit"
        | "memory_reservation"
        | "worker_reservation"
        | "scan_limit" => "LIMIT",
        "source_changed" => "CHANGED",
        "cancelled" => "CANCELLED",
        "stale" => "STALE",
        "operation" | "scope" => "UNSUPPORTED",
        _ => "INTERNAL",
    }
}

pub(crate) fn error(py: Python<'_>, stage: &str, detail: &str) -> PyErr {
    let code = code_for(detail);
    let err = NativeError::new_err(format!("{code} {stage} {detail}"));
    let value = err.value(py);
    for (name, text) in [("code", code), ("stage", stage), ("detail", detail)] {
        if let Err(failed) = value.setattr(name, text) {
            return failed;
        }
    }
    err
}

fn detail_of(py: Python<'_>, failed: &PyErr) -> String {
    failed
        .value(py)
        .getattr("detail")
        .and_then(|d| d.extract::<String>())
        .unwrap_or_else(|_| "internal".to_owned())
}

/// Records may be attribute objects or mappings.
pub(crate) fn field<'py, T: FromPyObject<'py>>(
    record: &Bound<'py, PyAny>,
    key: &str,
) -> PyResult<T> {
    record
        .getattr(key)
        .or_else(|_| record.get_item(key))?
        .extract()
}

/// Caller budget held for engine data; returned when the data is dropped.
pub(crate) struct Reservation {
    budget: PyObject,
    tokens: Vec<PyObject>,
    held: usize,
}

impl Reservation {
    pub(crate) fn new(py: Python<'_>, budget: &PyObject) -> Reservation {
        Reservation {
            budget: budget.clone_ref(py),
            tokens: Vec::new(),
            held: 0,
        }
    }

    pub(crate) fn cover(&mut self, py: Python<'_>, needed: usize) -> Result<(), &'static str> {
        while self.held < needed {
            let token = self
                .budget
                .call_method1(py, "reserve", ("memory", STEP))
                .map_err(|_| "memory_reservation")?;
            self.tokens.push(token);
            self.held += STEP;
        }
        Ok(())
    }
}

impl Reservation {
    fn trim(&mut self, py: Python<'_>, needed: usize) -> PyResult<()> {
        while self.held >= needed + STEP {
            let token = self.tokens.pop().unwrap();
            self.budget.call_method1(py, "release", (token,))?;
            self.held -= STEP;
        }
        Ok(())
    }
}

impl Drop for Reservation {
    fn drop(&mut self) {
        Python::with_gil(|py| {
            for token in self.tokens.drain(..) {
                if let Err(failed) = self.budget.call_method1(py, "release", (token,)) {
                    failed.write_unraisable(py, None);
                }
            }
        });
    }
}

pub(crate) struct Staged {
    pub(crate) sheet: Box<Sheet>,
    pub(crate) analysis: Analysis,
    pub(crate) _memory: Reservation,
}

#[derive(Default)]
struct Inner {
    scanning: HashSet<String>,
    candidates: HashMap<String, (String, Staged)>,
    committed: HashMap<String, Staged>,
    published: Option<Arc<Published>>,
    failed: Option<String>,
    publishing: bool,
    next: u64,
}

impl Inner {
    /// Remove all data so the caller can drop it after unlocking.
    fn drain(&mut self) -> impl Sized {
        (
            std::mem::take(&mut self.candidates),
            std::mem::take(&mut self.committed),
            self.published.take(),
        )
    }
}

#[pyclass(frozen)]
pub(crate) struct Session {
    api: expat::Api,
    session_id: String,
    digest: Vec<u8>,
    provider: PyObject,
    pub(crate) revision: u64,
    permitted: HashSet<String>,
    /// Whole inventory: `(sheet_id, sheet_name)` sorted by id.
    pub(crate) inventory: Vec<(String, String)>,
    shared_strings_part: Option<String>,
    limits: Limits,
    max_scans: usize,
    active_scans: AtomicUsize,
    allow_visible_shared_strings: bool,
    pub(crate) styles: Vec<String>,
    pub(crate) budget: PyObject,
    cancel: PyObject,
    totals: Arc<Totals>,
    closed: AtomicBool,
    inner: Mutex<Inner>,
}

impl Session {
    fn lock(&self) -> MutexGuard<'_, Inner> {
        self.inner
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
    }

    pub(crate) fn cancelled(&self, py: Python<'_>) -> PyResult<bool> {
        Ok(self.closed.load(SeqCst) || self.cancel.call_method0(py, "is_set")?.extract(py)?)
    }

    fn usable(&self, py: Python<'_>, stage: &str) -> PyResult<()> {
        if self.cancelled(py)? {
            return Err(error(py, stage, "cancelled"));
        }
        let failed = self.lock().failed.clone();
        failed.map_or(Ok(()), |detail| Err(error(py, stage, &detail)))
    }

    /// Fail closed: drop everything and refuse later work.
    fn fail(&self, detail: &str) {
        let dropped = {
            let mut inner = self.lock();
            inner.failed.get_or_insert_with(|| detail.to_owned());
            inner.drain()
        };
        drop(dropped);
    }

    /// Feed every chunk through EOF. The GIL is held only to pull and reserve.
    pub(crate) fn parse(
        &self,
        py: Python<'_>,
        stage: &str,
        chunks: &Bound<'_, PyAny>,
        kind: Kind,
        memory: &mut Reservation,
    ) -> PyResult<Kind> {
        let fail = |detail: &str| error(py, stage, detail);
        let mut scanner = Scanner::new(self.api, self.limits, self.totals.clone(), kind)
            .ok_or_else(|| fail("internal"))?;
        memory.cover(py, HEADROOM).map_err(fail)?;
        let mut source = chunks.try_iter()?;
        loop {
            if self.cancelled(py)? {
                return Err(fail("cancelled"));
            }
            let Some(item) = source.next() else { break };
            let item = item?;
            let bytes = item.downcast::<PyBytes>()?.as_bytes();
            if bytes.is_empty() || bytes.len() > CHUNK_BYTES {
                return Err(fail("chunk_limit"));
            }
            let chunk = bytes.to_vec();
            memory
                .cover(py, scanner.footprint() + HEADROOM)
                .map_err(fail)?;
            py.allow_threads(|| {
                catch_unwind(AssertUnwindSafe(|| scanner.feed(&chunk))).unwrap_or(Err("internal"))
            })
            .map_err(fail)?;
        }
        memory
            .cover(py, scanner.footprint() + HEADROOM)
            .map_err(fail)?;
        py.allow_threads(|| {
            catch_unwind(AssertUnwindSafe(|| scanner.finish())).unwrap_or(Err("internal"))
        })
        .map_err(fail)
    }

    pub(crate) fn with_worker<T>(
        &self,
        py: Python<'_>,
        stage: &str,
        work: impl FnOnce() -> PyResult<T>,
    ) -> PyResult<T> {
        let token = self
            .budget
            .call_method1(py, "reserve", ("workers", 1))
            .map_err(|_| error(py, stage, "worker_reservation"))?;
        let result = work();
        self.budget.call_method1(py, "release", (token,))?;
        result
    }

    /// Parse one sheet and derive its indexes, on the calling thread.
    fn scan_one(&self, py: Python<'_>, chunks: &Bound<'_, PyAny>) -> PyResult<Staged> {
        let mut memory = Reservation::new(py, &self.budget);
        let kind = self.parse(py, "scan", chunks, Kind::Sheet(Box::default()), &mut memory)?;
        let Kind::Sheet(sheet) = kind else {
            return Err(error(py, "scan", "internal"));
        };
        let mut analysis = Analysis::default();
        let total = sheet.store.len();
        let styles = &self.styles;
        let mut from = 0;
        while from < total {
            if self.cancelled(py)? {
                return Err(error(py, "scan", "cancelled"));
            }
            memory
                .cover(py, sheet.footprint() + analysis.footprint() + HEADROOM)
                .map_err(|d| error(py, "scan", d))?;
            let to = total.min(from + ANALYSIS_BATCH);
            py.allow_threads(|| {
                catch_unwind(AssertUnwindSafe(|| {
                    index::advance(&sheet, &mut analysis, styles, from, to)
                }))
            })
            .map_err(|_| error(py, "scan", "internal"))?;
            from = to;
        }
        py.allow_threads(|| index::finish(&mut analysis));
        memory
            .cover(py, sheet.footprint() + analysis.footprint())
            .map_err(|d| error(py, "scan", d))?;
        memory.trim(py, sheet.footprint() + analysis.footprint())?;
        Ok(Staged {
            sheet,
            analysis,
            _memory: memory,
        })
    }

    /// Publish once every permitted sheet is committed.
    fn publish_if_complete(&self, py: Python<'_>) -> PyResult<Option<u64>> {
        let committed = {
            let mut inner = self.lock();
            let complete = !inner.publishing
                && inner.published.is_none()
                && inner.scanning.is_empty()
                && inner.candidates.is_empty()
                && inner.committed.len() == self.permitted.len();
            if !complete {
                return Ok(None);
            }
            inner.publishing = true;
            std::mem::take(&mut inner.committed)
        };
        match self.build(py, committed) {
            Ok(published) => {
                let published = Arc::new(published);
                let closed = self.closed.load(SeqCst);
                let installed = {
                    let mut inner = self.lock();
                    let ready = !closed && inner.failed.is_none();
                    if ready {
                        inner.published = Some(published.clone());
                    }
                    ready
                };
                if installed {
                    Ok(Some(self.revision))
                } else {
                    Err(error(py, "commit", "cancelled"))
                }
            }
            Err(failed) => {
                self.fail(&detail_of(py, &failed));
                Err(failed)
            }
        }
    }

    fn build(&self, py: Python<'_>, committed: HashMap<String, Staged>) -> PyResult<Published> {
        let mut wanted = HashSet::new();
        let mut restricted_pool = self.inventory.len() > self.permitted.len();
        let mut wanted_memory = Reservation::new(py, &self.budget);
        for staged in committed.values() {
            let sheet = &staged.sheet;
            restricted_pool |=
                sheet.restricted || sheet.hidden_rows || !sheet.hidden_columns.is_empty();
            if self.shared_strings_part.is_none() {
                continue;
            }
            for start in (0..sheet.store.len()).step_by(ANALYSIS_BATCH) {
                if self.cancelled(py)? {
                    return Err(error(py, "commit", "cancelled"));
                }
                wanted_memory
                    .cover(py, (wanted.len() + ANALYSIS_BATCH) * 32)
                    .map_err(|d| error(py, "commit", d))?;
                py.allow_threads(|| {
                    for at in start..sheet.store.len().min(start + ANALYSIS_BATCH) {
                        if let Some(id) = index::shared_index(&sheet.store, &sheet.store.cell(at)) {
                            wanted.insert(id);
                        }
                    }
                });
            }
        }
        let readable = !restricted_pool || self.allow_visible_shared_strings;
        let mut strings = HashMap::new();
        let mut string_memory = None;
        if let (Some(part), true) = (&self.shared_strings_part, readable) {
            let chunks = self.provider.call1(py, (part,))?.into_bound(py);
            let mut memory = Reservation::new(py, &self.budget);
            let kind = Kind::Strings(scan::Strings::new(Arc::new(wanted), !restricted_pool));
            let parsed = self.with_worker(py, "commit", || {
                self.parse(py, "commit", &chunks, kind, &mut memory)
            })?;
            let Kind::Strings(parsed) = parsed else {
                return Err(error(py, "commit", "internal"));
            };
            let retained = parsed.retained_bytes();
            memory
                .cover(py, retained)
                .map_err(|d| error(py, "commit", d))?;
            memory.trim(py, retained)?;
            strings = parsed.found;
            string_memory = Some(memory);
        }
        drop(wanted_memory);
        publish::build(self, py, committed, strings, readable, string_memory)
    }

    pub(crate) fn worker_count(&self) -> usize {
        self.max_scans
    }
}

#[pymethods]
impl Session {
    /// Parse one permitted sheet into private staging. Returns facts, never values.
    /// Different sheets may be scanned from different threads, up to `max_scans`.
    fn scan(
        &self,
        py: Python<'_>,
        sheet_id: String,
        chunks: &Bound<'_, PyAny>,
        request: &Bound<'_, PyAny>,
    ) -> PyResult<Candidate> {
        self.usable(py, "scan")?;
        let _: String = field(request, "job_id")?;
        {
            let mut inner = self.lock();
            let taken = inner.publishing
                || inner.published.is_some()
                || inner.committed.contains_key(&sheet_id)
                || inner.candidates.values().any(|(id, _)| *id == sheet_id);
            if taken
                || !self.permitted.contains(&sheet_id)
                || !inner.scanning.insert(sheet_id.clone())
            {
                drop(inner);
                return Err(error(py, "scan", "stale"));
            }
        }
        // Asking for too many concurrent scans is refused without poisoning the session.
        if self.active_scans.fetch_add(1, SeqCst) >= self.max_scans {
            self.active_scans.fetch_sub(1, SeqCst);
            self.lock().scanning.remove(&sheet_id);
            return Err(error(py, "scan", "scan_limit"));
        }
        let outcome = self.with_worker(py, "scan", || self.scan_one(py, chunks));
        self.active_scans.fetch_sub(1, SeqCst);
        self.lock().scanning.remove(&sheet_id);
        let staged = match outcome {
            Ok(staged) => staged,
            Err(failed) => {
                self.fail(&detail_of(py, &failed));
                return Err(failed);
            }
        };
        self.usable(py, "scan")?;

        let sheet = &staged.sheet;
        let shared = staged
            .analysis
            .columns
            .values()
            .map(|c| c.shared)
            .sum::<u64>();
        let mut warnings: Vec<_> = sheet.warnings.iter().map(String::as_str).collect();
        if sheet.merge_limit {
            warnings.push("merge_limit");
        }
        warnings.sort_unstable();
        let mut candidate = Candidate {
            candidate_id: String::new(),
            sheet_id: sheet_id.clone(),
            state: if sheet.restricted {
                "restricted"
            } else {
                "permitted"
            }
            .to_owned(),
            rows: sheet.rows,
            cells: sheet.cells,
            nodes: sheet.nodes,
            hidden_rows: sheet.hidden_rows,
            hidden_columns: PyTuple::new(py, sheet.hidden_columns.iter())?.unbind(),
            merges: PyTuple::new(py, sheet.merges.iter())?.unbind(),
            dimension: sheet.dimension.clone(),
            tables: sheet.tables.clone(),
            widths: sheet.widths.clone(),
            rules: sheet.rules.clone(),
            max_row: staged.analysis.max_row,
            max_col: staged.analysis.max_col,
            populated: staged.analysis.populated,
            shared_refs: shared,
            warnings: PyTuple::new(py, warnings)?.unbind(),
        };
        let rejected = {
            let mut inner = self.lock();
            if inner.failed.is_some() || self.closed.load(SeqCst) {
                Some(staged)
            } else {
                inner.next += 1;
                candidate.candidate_id = format!("c-{}", inner.next);
                inner
                    .candidates
                    .insert(candidate.candidate_id.clone(), (sheet_id, staged));
                None
            }
        };
        if rejected.is_some() {
            drop(rejected);
            return Err(error(py, "scan", "cancelled"));
        }
        Ok(candidate)
    }

    /// Accept a candidate against a matching single-use permit. The commit that completes the
    /// inventory builds and publishes the revision, and returns its number.
    fn commit(
        &self,
        py: Python<'_>,
        candidate: &Bound<'_, PyAny>,
        permit: &Bound<'_, PyAny>,
    ) -> PyResult<Option<u64>> {
        self.usable(py, "commit")?;
        let id: String = field(candidate, "candidate_id")?;
        let permitted_id: String = field(permit, "candidate_id")?;
        let session_id: String = field(permit, "session_id")?;
        let digest: Vec<u8> = field(permit, "digest")?;
        let revision: u64 = field(permit, "policy_revision")?;
        let scope: Vec<String> = field(permit, "scope")?;
        let matches = id == permitted_id
            && session_id == self.session_id
            && digest == self.digest
            && revision == self.revision;
        let accepted = {
            let mut inner = self.lock();
            match inner.candidates.get(&id) {
                Some((sheet_id, _)) if matches && scope.contains(sheet_id) => {
                    let (sheet_id, staged) = inner.candidates.remove(&id).expect("checked above");
                    inner.committed.insert(sheet_id, staged);
                    true
                }
                _ => false,
            }
        };
        if !accepted {
            return Err(error(py, "commit", "stale"));
        }
        self.publish_if_complete(py)
    }

    /// Needed only when the inventory has no permitted sheet, so no commit can publish.
    fn publish(&self, py: Python<'_>) -> PyResult<Option<u64>> {
        self.usable(py, "commit")?;
        self.publish_if_complete(py)
    }

    /// A bounded result batch from the published revision.
    fn read(
        &self,
        py: Python<'_>,
        revision: u64,
        operation: &str,
        scope: &str,
        request: &Bound<'_, PyAny>,
    ) -> PyResult<Lease> {
        self.usable(py, "read")?;
        let published = self.lock().published.clone();
        let Some(published) = published.filter(|_| revision == self.revision) else {
            return Err(error(py, "read", "stale"));
        };
        published.read(self, py, operation, scope, request)
    }

    /// Combined worksheet and shared-string node charge.
    fn nodes(&self) -> u64 {
        self.totals.nodes.load(SeqCst)
    }

    fn invalidate(&self) {
        self.fail("source_changed");
    }

    /// Idempotent. Running scans observe it at their next chunk and release their own data.
    fn close(&self) -> PyResult<()> {
        if !self.closed.swap(true, SeqCst) {
            let dropped = self.lock().drain();
            drop(dropped);
        }
        Ok(())
    }
}

#[pyfunction]
fn capabilities(py: Python<'_>) -> PyResult<Bound<'_, PyDict>> {
    let result = PyDict::new(py);
    result.set_item("api", 1)?;
    result.set_item("schema", 1)?;
    result.set_item("engine_version", ENGINE_VERSION)?;
    result.set_item(
        "build_id",
        option_env!("EXCELLENS_BUILD_ID").unwrap_or("unidentified"),
    )?;
    let features = [
        "scan",
        "styled_page",
        "discovery",
        "aggregate",
        "formula_page",
        "projection",
        "fused_metadata",
        "commit",
        "page",
        "observations",
        "formulas",
        "lineage",
        "dependencies",
        "structure",
        "regions",
    ];
    result.set_item("features", PyTuple::new(py, features)?)?;
    let (major, minor, micro) = expat::load(py)?.version();
    result.set_item("xml_engine", format!("pyexpat {major}.{minor}.{micro}"))?;
    let limits = PyDict::new(py);
    limits.set_item("chunk_bytes", CHUNK_BYTES)?;
    limits.set_item("batch_limit", BATCH_LIMIT)?;
    limits.set_item("hidden_column_ranges", 2048)?;
    limits.set_item("merges_per_sheet", 2048)?;
    result.set_item("limits", limits)?;
    Ok(result)
}

#[pyfunction]
fn begin(
    py: Python<'_>,
    source: &Bound<'_, PyAny>,
    policy: &Bound<'_, PyAny>,
    budget: PyObject,
    cancel: PyObject,
) -> PyResult<Session> {
    let limits: Bound<'_, PyAny> = field(policy, "limits")?;
    let digest: Vec<u8> = field(source, "digest")?;
    let permitted: HashSet<String> = field::<Vec<String>>(policy, "permitted_sheets")?
        .into_iter()
        .collect();
    let names: Bound<'_, PyAny> = field(policy, "sheet_names")?;
    let mut inventory = Vec::new();
    for item in names.call_method0("items")?.try_iter()? {
        inventory.push(item?.extract::<(String, String)>()?);
    }
    inventory.sort();
    let known = inventory
        .iter()
        .filter(|(id, _)| permitted.contains(id))
        .count();
    if digest.len() != 32 || known != permitted.len() {
        return Err(error(py, "begin", "stale"));
    }
    if cancel.call_method0(py, "is_set")?.extract(py)? {
        return Err(error(py, "begin", "cancelled"));
    }
    let processors = std::thread::available_parallelism().map_or(1, |n| n.get());
    let max_scans = field::<usize>(&limits, "max_scans")
        .unwrap_or_else(|_| processors.min(8))
        .max(1);
    Ok(Session {
        api: expat::load(py)?,
        session_id: field(source, "session_id")?,
        digest,
        provider: field(source, "provider")?,
        revision: field(policy, "revision")?,
        permitted,
        inventory,
        shared_strings_part: field(policy, "shared_strings_part")?,
        limits: Limits {
            xml_depth: field(&limits, "xml_depth")?,
            xml_nodes: field(&limits, "xml_nodes")?,
            xml_names: field(&limits, "xml_names")?,
            record_nodes: field(&limits, "record_nodes")?,
            record_chars: field(&limits, "record_chars")?,
            cells: field(&limits, "cells")?,
            strings_bytes: field(&limits, "strings_bytes")?,
            regions: field(&limits, "regions").unwrap_or(40),
        },
        max_scans,
        active_scans: AtomicUsize::new(0),
        allow_visible_shared_strings: field(policy, "allow_visible_shared_strings")?,
        styles: field(policy, "styles")?,
        budget,
        cancel,
        totals: Arc::default(),
        closed: AtomicBool::new(false),
        inner: Mutex::default(),
    })
}

#[pymodule]
fn excellens_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("NativeError", module.py().get_type::<NativeError>())?;
    module.add_class::<Session>()?;
    module.add_class::<Candidate>()?;
    module.add_class::<api::ReadResult>()?;
    module.add_class::<Lease>()?;
    module.add_function(wrap_pyfunction!(capabilities, module)?)?;
    module.add_function(wrap_pyfunction!(begin, module)?)
}

#[cfg(test)]
mod tests {
    #[test]
    fn version_matches_cargo() {
        assert_eq!(
            super::ENGINE_VERSION,
            env!("CARGO_PKG_VERSION").replace("-dev.", ".dev")
        );
    }
}
