//! Indexes derived from staged cells: structure facts, formula references and the
//! workbook-wide reverse dependency index. No worksheet is parsed again here.

use std::collections::{BTreeMap, HashMap};

use crate::formula::{self, Parsed};
use crate::model::{integer, numeric, rectangle, Cell, Source, Store, NONE};
use crate::scan::Sheet;

/// Qualifier id for a reference to the formula's own sheet.
pub const SAME_SHEET: u32 = u32::MAX;
/// PA01 builds region spans from at most this many populated rows.
const PA01_SPAN_WINDOW: usize = 5000;

#[derive(Clone, Copy)]
pub struct RawRef {
    pub cell: u32,
    pub qualifier: u32,
    pub bounds: (u32, u32, u32, u32),
}

#[derive(Clone, Copy, Default)]
pub struct Column {
    pub non_blank: u64,
    pub numbers: u64,
    pub dates: u64,
    pub text: u64,
    pub shared: u64,
    pub booleans: u64,
    pub errors: u64,
    pub other: u64,
    pub formulas: u64,
}

/// `(first_row, first_col, last_row, last_col, populated_rows)`
pub type Block = (u32, u32, u32, u32, u32);

#[derive(Default)]
pub struct Analysis {
    pub refs: Vec<RawRef>,
    pub qualifiers: Vec<String>,
    qualifier_ids: HashMap<String, u32>,
    /// Sorted by cell index: formulas with any unresolved reason.
    pub flagged: Vec<(u32, u16)>,
    /// Cell indexes of all formulas, in document order.
    pub formula_cells: Vec<u32>,
    pub formula_ordinals: Vec<u32>,
    pub local_points: Vec<bool>,
    /// Shared-formula child to anchor cell index.
    pub anchors: HashMap<u32, u32>,
    shared: HashMap<String, u32>,
    pub functions: BTreeMap<String, u64>,
    pub columns: BTreeMap<u32, Column>,
    pub populated: u64,
    pub formulas: u64,
    pub missing_cache: u64,
    pub errors: u64,
    pub max_row: u32,
    pub max_col: u32,
    pub blocks: Vec<Block>,
    /// Blocks from PA01's first-5000-row window, for parity with its region list.
    pub window_blocks: Vec<Block>,
    spans: Vec<(u32, u32, u32)>,
}

impl Analysis {
    pub fn footprint(&self) -> usize {
        self.refs.capacity() * std::mem::size_of::<RawRef>()
            + self.flagged.capacity() * 8
            + self.local_points.capacity()
            + (self.formula_cells.capacity() + self.formula_ordinals.capacity()) * 4
            + (self.anchors.len() + self.shared.len()) * 48
            + self.spans.capacity() * 12
            + self.columns.len() * 96
            + (self.blocks.len() + self.window_blocks.len()) * 20
            + self
                .qualifiers
                .iter()
                .map(|q| 2 * q.len() + 96)
                .sum::<usize>()
    }

    fn qualifier(&mut self, name: Option<String>) -> u32 {
        let Some(name) = name else { return SAME_SHEET };
        if let Some(&id) = self.qualifier_ids.get(&name) {
            return id;
        }
        let id = self.qualifiers.len() as u32;
        self.qualifiers.push(name.clone());
        self.qualifier_ids.insert(name, id);
        id
    }
}

/// Text to analyze for a formula cell, with the shift from its shared anchor.
pub fn formula_source<'a>(
    store: &'a Store,
    analysis: &Analysis,
    index: u32,
) -> Option<(&'a str, (i64, i64), u32)> {
    let cell = store.cell(index as usize);
    let own = store.get(cell.formula)?;
    if let Some(&anchor) = analysis.anchors.get(&index) {
        let from = store.cell(anchor as usize);
        let shift = (
            i64::from(cell.row) - i64::from(from.row),
            i64::from(cell.col) - i64::from(from.col),
        );
        if anchor_covers(store, &from, &cell) {
            return Some((store.get(from.formula)?, shift, anchor));
        }
    }
    Some((own, (0, 0), index))
}

pub fn shared_info<'a>(
    store: &'a Store,
    cell: &Cell,
) -> (Option<&'a str>, Option<&'a str>, Option<&'a str>) {
    if cell.info == NONE {
        return (None, None, None);
    }
    let (t, si, reference) = store.formulas[cell.info as usize];
    let get = |s: Option<crate::model::Span>| s.and_then(|s| store.get(s));
    (get(t), get(si), get(reference))
}

pub fn anchor_covers(store: &Store, anchor: &Cell, child: &Cell) -> bool {
    match shared_info(store, anchor).2.and_then(rectangle) {
        None => true,
        Some((r1, c1, r2, c2)) => {
            (r1..=r2).contains(&child.row) && (c1..=c2).contains(&u32::from(child.col))
        }
    }
}

/// Analyze cells `from..to` in document order. Call with consecutive ranges.
pub fn advance(sheet: &Sheet, analysis: &mut Analysis, styles: &[String], from: usize, to: usize) {
    let store = &sheet.store;
    for index in from..to {
        let cell = store.cell(index);
        let (column, row) = (u32::from(cell.col), cell.row);
        let formula = store.get(cell.formula);
        let value = store.get(cell.value);
        let blank = match cell.source {
            Source::Inline => value.is_none(),
            Source::Str => !cell.has_value,
            _ => value.is_none(),
        };
        if blank && formula.is_none() {
            continue;
        }
        analysis.populated += 1;
        analysis.max_row = analysis.max_row.max(row);
        analysis.max_col = analysis.max_col.max(column);
        match analysis.spans.last_mut() {
            Some(span) if span.0 == row => {
                span.1 = span.1.min(column);
                span.2 = span.2.max(column);
            }
            _ => analysis.spans.push((row, column, column)),
        }
        let stats = analysis.columns.entry(column).or_default();
        stats.non_blank += 1;
        if blank {
            stats.other += 1;
        } else {
            match cell.source {
                Source::Shared => stats.shared += 1,
                Source::Inline | Source::Str => stats.text += 1,
                Source::Bool if matches!(value, Some("0" | "1")) => stats.booleans += 1,
                Source::Error => {
                    stats.errors += 1;
                    analysis.errors += 1;
                }
                Source::IsoDate => stats.dates += 1,
                Source::Number if value.is_some_and(numeric) => {
                    let kind = if cell.style == 0 && styles.is_empty() {
                        "number"
                    } else {
                        styles
                            .get(cell.style as usize)
                            .map_or("unknown", String::as_str)
                    };
                    match kind {
                        "date_serial" => stats.dates += 1,
                        "number" | "percent" | "currency" => stats.numbers += 1,
                        _ => stats.other += 1,
                    }
                }
                _ => stats.other += 1,
            }
        }
        let Some(own) = formula else { continue };
        stats.formulas += 1;
        analysis.formulas += 1;
        analysis.formula_cells.push(index as u32);
        analysis.formula_ordinals.push(analysis.populated as u32);
        let cached = cell.has_value && (value.is_some() || cell.source == Source::Str);
        analysis.missing_cache += u64::from(!cached);

        let (kind, si, _) = shared_info(store, &cell);
        let mut reasons = 0;
        if kind.is_some_and(|k| k != "normal" && k != "shared") {
            reasons |= formula::ARRAY_OR_TABLE;
        }
        if let (Some("shared"), Some(si)) = (kind, si.filter(|s| !s.is_empty())) {
            if !own.trim().is_empty() {
                analysis.shared.insert(si.to_owned(), index as u32);
            } else if let Some(&anchor) = analysis.shared.get(si) {
                analysis.anchors.insert(index as u32, anchor);
            }
        }
        let parsed = match formula_source(store, analysis, index as u32) {
            Some((text, shift, _)) if !text.trim().is_empty() => formula::parse(text, shift),
            _ => Parsed {
                reasons: if kind == Some("shared") {
                    formula::SHARED_ANCHOR
                } else {
                    formula::UNSUPPORTED
                },
                ..Parsed::default()
            },
        };
        reasons |= parsed.reasons;
        // Keep shared anchors even if the anchor itself is not a reverse hit.
        let simple = own.strip_prefix('=').unwrap_or(own);
        let mut tokens = simple.split(['+', '-', '*', '/', '&']);
        analysis.local_points.push(
            reasons == 0
                && kind != Some("shared")
                && !parsed.references.is_empty()
                && parsed.references.iter().all(|link| {
                    let (r, c, r2, c2) = link.bounds;
                    link.sheet.is_none()
                        && (r, c) == (r2, c2)
                        && tokens.next().and_then(crate::model::coord) == Some((r, c))
                })
                && tokens.next().is_none(),
        );
        for name in parsed.functions {
            *analysis.functions.entry(name).or_default() += 1;
        }
        for reference in parsed.references {
            let qualifier = analysis.qualifier(reference.sheet);
            analysis.refs.push(RawRef {
                cell: index as u32,
                qualifier,
                bounds: reference.bounds,
            });
        }
        if reasons != 0 {
            analysis.flagged.push((index as u32, reasons));
        }
    }
}

/// PA01 `_detect_contiguous_blocks` grouping. Table overlap and the 12-block cap stay with the caller.
fn blocks(spans: &[(u32, u32, u32)]) -> Vec<Block> {
    let mut out = Vec::new();
    let mut start = 0;
    for end in 1..=spans.len() {
        let joins = spans.get(end).is_some_and(|&(row, lo, hi)| {
            let (previous_row, previous_lo, previous_hi) = spans[end - 1];
            row - previous_row <= 2
                && lo <= previous_hi + 2
                && i64::from(hi) >= i64::from(previous_lo) - 2
        });
        if joins {
            continue;
        }
        let block = &spans[start..end];
        start = end;
        let first_col = block.iter().map(|s| s.1).min().unwrap_or(0);
        let last_col = block.iter().map(|s| s.2).max().unwrap_or(0);
        if block.len() >= 2 && last_col > first_col {
            out.push((
                block[0].0,
                first_col,
                block[block.len() - 1].0,
                last_col,
                block.len() as u32,
            ));
        }
    }
    out
}

pub fn finish(analysis: &mut Analysis) {
    let spans = std::mem::take(&mut analysis.spans);
    analysis.blocks = blocks(&spans);
    analysis.window_blocks = blocks(&spans[..spans.len().min(PA01_SPAN_WINDOW)]);
    analysis.shared = HashMap::new();
}

/// First cell at or after `row`; cells are stored in row-major order.
pub fn first_in_row(store: &Store, row: u32) -> usize {
    let (mut low, mut high) = (0, store.len());
    while low < high {
        let middle = low + (high - low) / 2;
        if store.cell(middle).row < row {
            low = middle + 1;
        } else {
            high = middle;
        }
    }
    low
}

pub fn find_cell(store: &Store, row: u32, col: u32) -> Option<usize> {
    let mut index = first_in_row(store, row);
    while index < store.len() {
        let cell = store.cell(index);
        if cell.row != row || u32::from(cell.col) > col {
            break;
        }
        if u32::from(cell.col) == col {
            return Some(index);
        }
        index += 1;
    }
    None
}

#[derive(Clone, Copy)]
pub struct Edge {
    pub bounds: (u32, u32, u32, u32),
    /// Index of the sheet holding the formula, and its cell index.
    pub sheet: u32,
    pub cell: u32,
}

const PAGE: usize = 256;

/// Everything pointing into one sheet. Single cells by coordinate, ranges by first row.
#[derive(Default)]
pub struct Incoming {
    cells: Vec<Edge>,
    ranges: Vec<Edge>,
    /// Largest last row within each page of `ranges`.
    reach: Vec<u32>,
}

impl Incoming {
    pub fn push(&mut self, edge: Edge) {
        let (r1, c1, r2, c2) = edge.bounds;
        if (r1, c1) == (r2, c2) {
            self.cells.push(edge);
        } else {
            self.ranges.push(edge);
        }
    }

    pub fn seal(&mut self) {
        self.cells
            .sort_unstable_by_key(|e| (e.bounds.0, e.bounds.1, e.sheet, e.cell));
        self.ranges
            .sort_unstable_by_key(|e| (e.bounds.0, e.sheet, e.cell));
        self.reach = self
            .ranges
            .chunks(PAGE)
            .map(|c| c.iter().map(|e| e.bounds.2).max().unwrap_or(0))
            .collect();
    }

    /// Unique `(sheet, cell)` formulas that reference the coordinate.
    pub fn contains_point(&self, row: u32, col: u32, source: u32, at: u32) -> bool {
        self.cells
            .binary_search_by_key(&(row, col, source, at), |e| {
                (e.bounds.0, e.bounds.1, e.sheet, e.cell)
            })
            .is_ok()
    }

    pub fn dependents(&self, row: u32, col: u32) -> Vec<(u32, u32)> {
        let mut out = Vec::new();
        let first = self
            .cells
            .partition_point(|e| (e.bounds.0, e.bounds.1) < (row, col));
        out.extend(
            self.cells[first..]
                .iter()
                .take_while(|e| (e.bounds.0, e.bounds.1) == (row, col))
                .map(|e| (e.sheet, e.cell)),
        );
        let limit = self.ranges.partition_point(|e| e.bounds.0 <= row);
        for (page, chunk) in self.ranges[..limit].chunks(PAGE).enumerate() {
            if self.reach[page] < row {
                continue;
            }
            out.extend(chunk.iter().filter_map(|e| {
                let (_, c1, r2, c2) = e.bounds;
                // Reversed ranges match nothing, as in the Python reverse scan.
                (row <= r2 && (c1..=c2).contains(&col)).then_some((e.sheet, e.cell))
            }));
        }
        out.sort_unstable();
        out.dedup();
        out
    }
}

/// Shared-string index of a cell, when it has a usable one.
pub fn shared_index(store: &Store, cell: &Cell) -> Option<u64> {
    (cell.source == Source::Shared)
        .then(|| store.get(cell.value))
        .flatten()
        .and_then(|v| integer(v, 0, i32::MAX as u64))
}
