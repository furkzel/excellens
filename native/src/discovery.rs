//! Post-SST discovery on authorized packed cells. Keep Excel's display conversion for samples.
use super::*;
use std::collections::HashSet;
type Span = (u32, u32, u32, u32);
const TYPES: [&str; 6] = ["text", "number", "date", "boolean", "error", "other"];
#[derive(Default)]
struct Column {
    types: Vec<(&'static str, u32)>,
    distinct: HashSet<String>,
    numbers: Vec<(u32, String)>,
}
fn clip(value: &str) -> String {
    value.chars().take(80).collect()
}

// Same block boundaries as discover_regions. Only the first 60k types contribute.
fn blocks(spans: &[Span], types: &[(u32, u32, usize, bool)]) -> Vec<(u32, [[u32; 6]; 3], u32)> {
    let mut out = Vec::new();
    let (mut start, mut at) = (0, 0);
    for end in 1..=spans.len() {
        let (pr, pl, ph, _) = spans[end - 1];
        if let Some(&(r, l, h, _)) = spans.get(end) {
            let (a, b) = (h - l + 1, ph - pl + 1);
            if r - pr <= 2
                && l <= ph + 2
                && h + 2 >= pl
                && (r - pr < 2 || 2 * a.max(b) < 7 * a.min(b))
            {
                continue;
            }
        }
        let top = spans[start].0;
        let left = spans[start..end].iter().map(|s| s.1).min().unwrap();
        let mut counts = [[0; 6]; 3];
        let mut formulas = 0;
        while at < types.len() && types[at].0 <= pr {
            let (r, c, t, f) = types[at];
            at += 1;
            if c >= left + 64 {
                continue;
            }
            formulas += u32::from(f);
            if t < 6 {
                if r <= top + 1 {
                    counts[(r - top) as usize][t] += 1;
                }
                if c == left {
                    counts[2][t] += 1;
                }
            }
        }
        out.push((top, counts, formulas));
        start = end;
    }
    out
}
impl Published {
    pub(super) fn discovery(
        &self,
        py: Python<'_>,
        session: &Session,
        staged: &Staged,
        request: &Bound<'_, PyAny>,
        memory: &mut Reservation,
    ) -> PyResult<PyObject> {
        let (dr, dc): (u32, u32) = field(request, "steps")?;
        if dr == 0 || dc == 0 {
            return Err(error(py, "read", "scope"));
        }
        memory
            .cover(py, 1024 * 1024)
            .map_err(|d| error(py, "read", d))?;
        let styles: HashSet<u32> = field(request, "style_ids")?;
        let convert: PyObject = field(request, "convert")?;
        let progress: PyObject = field(request, "progress")?;
        let a = &staged.analysis;
        let store = &staged.sheet.store;
        let mut tiles: Vec<((u32, u32), [u32; 10], Option<(usize, u32)>)> = Vec::new();
        let mut keys = HashMap::new();
        let mut cols: BTreeMap<u32, Column> = BTreeMap::new();
        let mut headers = HashMap::new();
        let mut first_types = HashMap::new();
        let mut spans: Vec<Span> = Vec::new();
        let mut types = Vec::new();
        let mut states = HashMap::new();
        let (mut first, mut prev, mut gap, mut first_error) = (0, 0, false, None);
        let mut n = 0usize;
        let mut pending_formulas = 0usize;
        let mut samples = 0usize;
        let mut number_bytes = 0usize;
        let mut held = 0;
        for start in (0..store.len()).step_by(2048) {
            if session.cancelled(py)? {
                return Err(error(py, "read", "cancelled"));
            }
            if start % 32768 == 0 {
                progress.call1(py, (n - pending_formulas,))?;
            }
            let end = (start + 2048).min(store.len());
            // Borrow text from the immutable publication. Do not copy a shared string per use.
            let batch = py.allow_threads(|| {
                (start..end)
                    .filter_map(|at| {
                        let cell = store.cell(at);
                        let raw = store.get(cell.value);
                        let f = store.get(cell.formula).is_some();
                        let cached =
                            cell.has_value && (raw.is_some() || cell.source == Source::Str);
                        let (t, mut state, display, kind) = match (cell.source, raw) {
                            (Source::Str, _) if cell.has_value => {
                                (0, "value", raw.unwrap_or(""), "")
                            }
                            (_, None) if !f => return None,
                            (_, None) => (5, "empty", "", ""),
                            (Source::Inline, Some(s)) => (0, "value", s, ""),
                            (Source::Shared, Some(s)) => {
                                match crate::model::integer(s, 0, i32::MAX as u64)
                                    .and_then(|i| self.strings.get(&i))
                                {
                                    Some(v) => (0, "value", v.as_str(), ""),
                                    None => (5, "conversion_failed", "", ""),
                                }
                            }
                            (Source::Error, Some(s)) => (4, "excel_error", s, ""),
                            (Source::Bool, Some(s @ ("0" | "1"))) => {
                                (3, "value", if s == "1" { "TRUE" } else { "FALSE" }, "")
                            }
                            (Source::IsoDate, Some(s)) => (2, "value", s, "iso_date"),
                            (Source::Number, Some(s)) if numeric(s) => {
                                let k = if cell.style == 0 && session.styles.is_empty() {
                                    "number"
                                } else {
                                    session
                                        .styles
                                        .get(cell.style as usize)
                                        .map_or("unknown", String::as_str)
                                };
                                let t = match k {
                                    "number" | "percent" | "currency" => 1,
                                    "date_serial" => 2,
                                    _ => 5,
                                };
                                let zero = t == 1
                                    && !s
                                        .bytes()
                                        .take_while(|b| !matches!(b, b'e' | b'E'))
                                        .any(|b| matches!(b, b'1'..=b'9'));
                                (t, if zero { "numeric_zero" } else { "value" }, s, k)
                            }
                            _ => (5, "conversion_failed", "", ""),
                        };
                        if t == 0 {
                            let s = display.trim_matches(|c: char| {
                                c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
                            });
                            state = if s.is_empty() {
                                "empty_string"
                            } else if matches!(s, "-" | "--" | "---" | "—" | "–" | ".")
                                || ["na", "n/a", "tbd"]
                                    .iter()
                                    .any(|x| s.eq_ignore_ascii_case(x))
                            {
                                "placeholder_text"
                            } else {
                                "value"
                            };
                        }
                        Some((at, cell, f, cached, t, state, display, kind))
                    })
                    .collect::<Vec<_>>()
            });
            for (at, cell, f, cached, mut t, mut state, s, k) in batch {
                let need = 1024 * 1024
                    + tiles.len() * 1024
                    + types.len() * 48
                    + spans.len() * 1024
                    + samples * 448
                    + number_bytes;
                if need >= held {
                    held = need + 262144;
                    memory.cover(py, held).map_err(|d| error(py, "read", d))?;
                }
                let (r, c) = (cell.row, u32::from(cell.col));
                if first == 0 {
                    first = r;
                }
                if r != prev {
                    gap |= prev > 0 && r - prev >= 50;
                    prev = r;
                    if spans.len() < 8000 {
                        spans.push((r, c, c, 0));
                    }
                }
                if let Some(span) = spans.last_mut().filter(|x| x.0 == r) {
                    span.2 = c;
                    span.3 += 1;
                }
                let mut display = None;
                if c <= 64 || t == 2 {
                    let col = cols.entry(c.min(65)).or_default();
                    let number = t == 1 && !f && r > first && col.numbers.len() < 256;
                    let sample = c <= 64 && (r <= first + 3 || col.distinct.len() < 500 || number);
                    if k == "iso_date"
                        || (k == "date_serial"
                            && (sample
                                || !s
                                    .bytes()
                                    .take_while(|b| !matches!(b, b'e' | b'E'))
                                    .any(|b| matches!(b, b'1'..=b'9'))))
                        || (sample && !k.is_empty() && s.contains(['.', 'e', 'E']))
                    {
                        let (valid, zero, d): (bool, bool, String) =
                            convert.call1(py, (k, s, sample))?.extract(py)?;
                        if !valid {
                            t = 5;
                            state = "conversion_failed";
                        } else if zero {
                            state = "numeric_zero";
                        }
                        display = Some(d);
                    }
                    if c <= 64 {
                        let name = TYPES[t];
                        if r == first {
                            first_types.insert(c, name);
                        }
                        if let Some(v) = col.types.iter_mut().find(|v| v.0 == name) {
                            v.1 += 1;
                        } else {
                            col.types.push((name, 1));
                        }
                        if sample {
                            let d = display.as_deref().unwrap_or(s);
                            if !d.is_empty() {
                                if r <= first + 3 {
                                    headers.insert((r, c), clip(d));
                                }
                                if col.distinct.len() < 500 && col.distinct.insert(clip(d)) {
                                    samples += 1;
                                }
                            }
                            if number {
                                number_bytes += 512 + 4 * d.len();
                                col.numbers.push((r, d.to_owned()));
                            }
                        }
                    }
                }
                if f && !cached && state != "conversion_failed" {
                    state = "missing_formula_cache";
                }
                *states.entry(state).or_insert(0u64) += 1;
                if t == 4 && first_error.is_none() {
                    first_error = Some((r, c));
                }
                if n < 60000 || (f && spans.last().is_some_and(|v| v.0 == r)) {
                    types.push((r, c, if n < 60000 { t } else { 6 }, f));
                }
                n += 1;
                pending_formulas += usize::from(f);
                let key = ((r - 1) / dr, (c - 1) / dc);
                let i = *keys.entry(key).or_insert_with(|| {
                    tiles.push((key, [0; 10], None));
                    tiles.len() - 1
                });
                let (_, v, style) = &mut tiles[i];
                v[0] += 1;
                if t < 4 {
                    v[1 + t] += 1;
                }
                v[5] += u32::from(f);
                v[6] += u32::from(t == 4);
                v[7] += u32::from(f && !cached);
                v[8] += u32::from(state == "placeholder_text");
                v[9] += u32::from(state == "numeric_zero");
                if style.is_none() && cell.explicit_style && styles.contains(&cell.style) {
                    *style = Some((at, cell.style));
                }
            }
        }
        if n as u64 != a.populated {
            return Err(error(py, "read", "scope"));
        }
        let out = PyDict::new(py);
        out.set_item(
            "summary",
            (a.max_row, a.max_col, n, first, gap, first_error, a.errors),
        )?;
        out.set_item("states", states)?;
        out.set_item("formula_count", a.formulas)?;
        out.set_item("blocks", blocks(&spans, &types))?;
        out.set_item("spans", spans)?;
        out.set_item("headers", headers)?;
        out.set_item("first_types", first_types)?;
        out.set_item("tiles", tiles)?;
        out.set_item(
            "columns",
            cols.into_iter()
                .filter(|(c, _)| *c <= 64)
                .map(|(c, v)| {
                    (
                        c,
                        v.types,
                        v.distinct.len(),
                        v.numbers,
                        a.columns[&c].errors,
                    )
                })
                .collect::<Vec<_>>(),
        )?;
        Ok(out.into_any().unbind())
    }
}

type Point = (u32, u32);
type Direct = (
    String,
    Vec<(Option<String>, Point, Option<Point>)>,
    Option<String>,
    Option<String>,
);

// Only emit shapes whose tokenization and relative signature are unambiguous.
// Complex expressions, quoted qualifiers and shared children use the full semantic resolver.
pub(super) fn direct(text: &str, row: u32, col: u32) -> Option<Direct> {
    if text.len() > 256 || !text.is_ascii() {
        return None;
    }
    let mut body = text.strip_prefix('=').unwrap_or(text);
    let mut signature = String::new();
    let mut refs = Vec::new();
    let mut function = None;
    let mut operator = None;
    if let Some((name, rest)) = body.split_once('(') {
        if !matches!(name, "SUM" | "AVERAGE" | "COUNT" | "MIN" | "MAX" | "ABS") {
            return None;
        }
        function = Some(name.to_owned());
        signature.push('(');
        signature.push_str(name);
        body = rest.strip_suffix(')')?;
    }
    let point = |s: &str| {
        let (r, c) = coord(s)?;
        let ca = s.starts_with('$');
        let ra = s.trim_start_matches('$').contains('$');
        let val = |x: u32, base: u32, absolute| {
            if absolute {
                x as i64
            } else {
                x as i64 - base as i64
            }
        };
        let flag = |x| if x { "True" } else { "False" };
        Some((
            (r, c),
            format!(
                "({}, {}, {}, {})",
                val(r, row, ra),
                val(c, col, ca),
                flag(ra),
                flag(ca)
            ),
        ))
    };
    loop {
        let end = body
            .find(['+', '-', '*', '/', '&', ','])
            .unwrap_or(body.len());
        let tok = &body[..end];
        let (sheet, tok) = match tok.split_once('!') {
            Some((name, addr))
                if !name.is_empty()
                    && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') =>
            {
                (Some(name.to_owned()), addr)
            }
            _ => (None, tok),
        };
        let mut parts = tok.split(':');
        let (a, sa) = point(parts.next()?)?;
        let (b, sb) = match parts.next() {
            Some(s) => {
                let (p, v) = point(s)?;
                (Some(p), v)
            }
            None => (None, String::new()),
        };
        if parts.next().is_some() {
            return None;
        }
        let label = sheet
            .as_ref()
            .map_or_else(|| "None".to_owned(), |name| format!("'{name}'"));
        signature.push_str(&format!("({label}, '{sa}', '{sb}')"));
        refs.push((sheet, a, b));
        if end == body.len() {
            break;
        }
        let op = body.as_bytes()[end] as char;
        if function.is_none() && matches!(op, '-' | '/') {
            operator = Some(if op == '-' { "difference" } else { "division" }.to_owned());
        }
        signature.push(op);
        body = &body[end + 1..];
    }
    if function.is_some() {
        signature.push(')');
    }
    Some((signature, refs, function, operator))
}

type Regions = HashMap<String, Vec<(u32, u32, u32, u32, String)>>;
fn region(regions: &Regions, sheet: &str, (row, col): Point) -> String {
    let Some(boxes) = regions.get(sheet) else {
        return "Sheet".into();
    };
    boxes
        .iter()
        .find(|(t, l, b, r, _)| *t <= row && row <= *b && *l <= col && col <= *r)
        .map_or_else(|| format!("{sheet} (Unassigned)"), |item| item.4.clone())
}

// Join already resolved references to region bounds while building both reverse maps.
// Keep the original FormulaRecord objects for the inspector and preserve encounter order.
pub(super) fn aggregate(
    py: Python<'_>,
    session: &Session,
    request: &Bound<'_, PyAny>,
    memory: &mut Reservation,
) -> PyResult<PyObject> {
    use pyo3::types::PyList;
    let groups: Vec<PyObject> = field(request, "groups")?;
    let (cap, range_cap): (usize, usize) = field(request, "caps")?;
    let records = PyDict::new(py);
    let points = PyDict::new(py);
    let ranges = PyDict::new(py);
    let mut cut = false;
    let mut count = 0;
    let mut need = 1024 * 1024;
    memory.cover(py, need).map_err(|d| error(py, "read", d))?;
    let region_bytes: usize = field(request, "region_bytes")?;
    need = need.saturating_add(region_bytes);
    memory.cover(py, need).map_err(|d| error(py, "read", d))?;
    let regions: Regions = field(request, "regions")?;
    let mut edges = Vec::<(_, usize, Vec<String>)>::new();
    let mut ids = HashMap::new();
    let mut held = need;
    for group in groups {
        for item in group.bind(py).try_iter()? {
            if records.len() >= cap.min(200000) {
                cut = true;
                break;
            }
            if records.len() % 512 == 0 {
                py.allow_threads(std::thread::yield_now);
                if session.cancelled(py)? {
                    return Err(error(py, "read", "cancelled"));
                }
            }
            need += 320;
            if need >= held {
                held = need + 262144;
                memory.cover(py, held).map_err(|d| error(py, "read", d))?;
            }
            let rec = item?;
            let target: String = field(&rec, "sheet_name")?;
            let r: u32 = field(&rec, "row")?;
            let c: u32 = field(&rec, "col")?;
            let dest = region(&regions, &target, (r, c));
            let key = (&target, r, c).into_pyobject(py)?;
            records.set_item(&key, &rec)?;
            for item in rec.getattr("refs")?.try_iter()? {
                let link = item?;
                let Some(first): Option<Point> = field(&link, "first")? else {
                    continue;
                };
                if !link.getattr("resolution_status")?.eq("resolved")? {
                    continue;
                }
                need += 400;
                if need >= held {
                    held = need + 262144;
                    memory.cover(py, held).map_err(|d| error(py, "read", d))?;
                }
                let last: Option<Point> = field(&link, "last")?;
                let src: String = field(&link, "source_sheet")?;
                if let Some(end) = last.filter(|p| *p != first) {
                    if count < range_cap.min(200000) {
                        let list = match ranges.get_item(&src)? {
                            Some(v) => v.downcast_into::<PyList>()?,
                            None => {
                                let l = PyList::empty(py);
                                ranges.set_item(&src, &l)?;
                                l
                            }
                        };
                        list.append((first.0, first.1, end.0, end.1, &target, r, c))?;
                        count += 1;
                    } else {
                        cut = true;
                    }
                } else {
                    let point = (&src, first.0, first.1);
                    let list = match points.get_item(point)? {
                        Some(v) => v.downcast_into::<PyList>()?,
                        None => {
                            let l = PyList::empty(py);
                            points.set_item(point, &l)?;
                            l
                        }
                    };
                    list.append(&key)?;
                }
                let from = region(&regions, &src, first);
                if src == target && from == dest && regions.contains_key(&src) {
                    continue;
                }
                let kind: String = field(&link, "ref_kind")?;
                let edge = (src.clone(), from, target.clone(), dest.clone(), kind);
                let pos = *ids.entry(edge.clone()).or_insert_with(|| {
                    edges.push((edge, 0, Vec::new()));
                    edges.len() - 1
                });
                let (_, n, samples) = &mut edges[pos];
                *n += 1;
                if samples.len() < 4 {
                    let coord: String = field(&rec, "coord")?;
                    let label: String = field(&link, "target_ref")?;
                    need += 512 + 4 * (label.len() + coord.len() + src.len() + target.len());
                    samples.push(format!("{target}!{coord} <- {src}!{label}"));
                }
            }
        }
    }
    edges.sort_by_key(|e| std::cmp::Reverse(e.1));
    edges.truncate(120);
    object(py, (records, points, ranges, cut, edges))
}
