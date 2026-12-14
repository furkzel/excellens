//! Streaming worksheet and shared-string scan with PA01 `XmlRecords` limits. Runs without the GIL.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::ffi::CStr;
use std::os::raw::{c_char, c_int, c_void};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
use std::sync::Arc;

use crate::expat::{Api, Handlers, Xml};
use crate::model::*;

const MAIN: [&str; 2] = [
    "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "http://purl.oclc.org/ooxml/spreadsheetml/main",
];

#[derive(Clone, Copy)]
pub struct Limits {
    pub xml_depth: u64,
    pub xml_nodes: u64,
    pub xml_names: u64,
    pub record_nodes: u64,
    pub record_chars: u64,
    pub cells: u64,
    pub strings_bytes: u64,
    pub regions: usize,
}

/// Totals shared by every scan of one session, including concurrent ones.
#[derive(Default)]
pub struct Totals {
    pub nodes: AtomicU64,
    pub cells: AtomicU64,
}

#[derive(Default)]
pub struct Sheet {
    pub store: Store,
    pub rows: u64,
    pub cells: u64,
    pub nodes: u64,
    pub restricted: bool,
    pub hidden_rows: bool,
    pub hidden_columns: Vec<(u32, u32)>,
    pub merges: Vec<(u32, u32, u32, u32)>,
    pub merge_limit: bool,
    pub dimension: Option<String>,
    pub widths: BTreeMap<u32, f64>,
    pub tables: Vec<String>,
    pub rules: Vec<(String, String, String)>,
    pub warnings: HashSet<String>,
}

impl Sheet {
    pub fn footprint(&self) -> usize {
        self.store.footprint()
            + self.widths.len() * 64
            + self.tables.len() * 560
            + self.rules.len() * 1200
            + self.merges.capacity() * 16
            + self.hidden_columns.capacity() * 8
            + self.dimension.as_ref().map_or(0, String::capacity)
    }
}

/// Shared strings: which indices permitted cells need, and the ones found.
pub struct Strings {
    wanted: Arc<HashSet<u64>>,
    /// PA01 charges every entry when the pool is unrestricted, only wanted ones otherwise.
    charge_all: bool,
    pub found: HashMap<u64, String>,
    index: u64,
    bytes: u64,
    taking: bool,
}

impl Strings {
    pub fn retained_bytes(&self) -> usize {
        self.found.capacity() * 48 + self.found.values().map(String::capacity).sum::<usize>()
    }

    pub fn new(wanted: Arc<HashSet<u64>>, charge_all: bool) -> Strings {
        Strings {
            wanted,
            charge_all,
            found: HashMap::new(),
            index: 0,
            bytes: 0,
            taking: false,
        }
    }
}

pub enum Kind {
    Sheet(Box<Sheet>),
    Strings(Strings),
}

#[derive(Clone, Copy, PartialEq)]
enum Tag {
    Other,
    SheetData,
    Row,
    Cell,
    Formula,
    Value,
    Inline,
    Text,
    Run,
    Cols,
    Col,
    MergeCells,
    Merge,
    Protection,
    Dimension,
    Tables,
    Table,
    Formatting,
    Validations,
    Validation,
    Si,
    Worksheet,
    Sst,
}

struct Frame {
    tag: Tag,
    space: u8,
    chars: u64,
}

#[derive(Default)]
struct CellBuild {
    reference: Option<(u32, u32)>,
    source: Option<Source>,
    style: u32,
    explicit_style: bool,
    value: String,
    has_value: bool,
    formula: String,
    has_formula: bool,
    formula_info: (Option<String>, Option<String>, Option<String>),
    has_inline: bool,
    /// First direct `<t>` wins over runs, as `rich_text` does.
    direct: Option<String>,
    runs: String,
}

struct State {
    limits: Limits,
    totals: Arc<Totals>,
    kind: Kind,
    stack: Vec<Frame>,
    names: HashSet<Box<[u8]>>,
    root_seen: bool,
    progress: u64,
    error: Option<&'static str>,
    // Current record.
    record_nodes: u64,
    record_chars: u64,
    in_record: bool,
    row: u32,
    row_hidden: bool,
    last_row: u32,
    last_col: u32,
    cell: CellBuild,
    in_cell: bool,
    run_has_text: bool,
    /// Text sink of the open leaf, if any.
    collecting: bool,
    text: String,
    late_columns: bool,
}

pub struct Scanner {
    xml: Xml,
    state: Box<State>,
    fed_without_progress: u64,
    in_prolog: bool,
}

fn chars(text: &str) -> u64 {
    text.chars().count() as u64
}

unsafe fn str_of<'a>(pointer: *const c_char) -> &'a str {
    if pointer.is_null() {
        ""
    } else {
        // Expat always reports UTF-8.
        unsafe { std::str::from_utf8_unchecked(CStr::from_ptr(pointer).to_bytes()) }
    }
}

/// Run a handler body once no earlier failure exists. A panic must not cross into C.
unsafe fn with_state(user: *mut c_void, body: impl FnOnce(&mut State) -> Result<(), &'static str>) {
    let state = unsafe { &mut *(user as *mut State) };
    if state.error.is_some() {
        return;
    }
    match catch_unwind(AssertUnwindSafe(|| body(state))) {
        Ok(Ok(())) => {}
        Ok(Err(code)) => state.error = Some(code),
        Err(_) => state.error = Some("internal"),
    }
}

unsafe extern "C" fn on_start(
    user: *mut c_void,
    name: *const c_char,
    attributes: *const *const c_char,
) {
    unsafe {
        with_state(user, |state| {
            let name = str_of(name);
            let mut pairs: Vec<(&str, &str)> = Vec::new();
            let mut i = 0;
            while !(*attributes.add(i)).is_null() {
                pairs.push((str_of(*attributes.add(i)), str_of(*attributes.add(i + 1))));
                i += 2;
            }
            state.start(name, &pairs)
        })
    }
}

unsafe extern "C" fn on_end(user: *mut c_void, _name: *const c_char) {
    unsafe { with_state(user, State::end) }
}

unsafe extern "C" fn on_data(user: *mut c_void, data: *const c_char, len: c_int) {
    unsafe {
        with_state(user, |state| {
            let bytes = std::slice::from_raw_parts(data as *const u8, len as usize);
            state.data(std::str::from_utf8(bytes).map_err(|_| "xml_invalid")?)
        })
    }
}

unsafe extern "C" fn on_namespace(user: *mut c_void, prefix: *const c_char, uri: *const c_char) {
    unsafe {
        with_state(user, |state| {
            state.note_name(str_of(prefix), false)?;
            state.note_name(str_of(uri), false)
        })
    }
}

unsafe extern "C" fn on_doctype(
    user: *mut c_void,
    _name: *const c_char,
    _system: *const c_char,
    _public: *const c_char,
    _internal: c_int,
) {
    unsafe { with_state(user, |_| Err("xml_forbidden")) }
}

impl State {
    /// `qualified` names are reported by Expat as `uri}local`; PA01 counts `{uri}local`.
    fn note_name(&mut self, name: &str, qualified: bool) -> Result<(), &'static str> {
        let braced = qualified && name.contains('}');
        // Attribute, element, prefix and URI names share one set in PA01.
        let mut key = Vec::with_capacity(name.len() + 1);
        if braced {
            key.push(b'{');
        }
        key.extend_from_slice(name.as_bytes());
        if self.names.contains(key.as_slice()) {
            return Ok(());
        }
        if chars(name) + u64::from(braced) > 512 || self.names.len() as u64 >= self.limits.xml_names
        {
            return Err("xml_limit");
        }
        self.names.insert(key.into_boxed_slice());
        Ok(())
    }

    fn start(&mut self, name: &str, attributes: &[(&str, &str)]) -> Result<(), &'static str> {
        self.progress += 1;
        self.note_name(name, true)?;
        let (space, local) = match name.split_once('}') {
            Some((uri, local)) => (
                MAIN.iter()
                    .position(|&m| m == uri)
                    .map_or(0, |i| i as u8 + 1),
                local,
            ),
            None => (0, name),
        };
        let depth = self.stack.len() as u64 + 1;
        if !self.root_seen {
            self.root_seen = true;
            let root = match self.kind {
                Kind::Sheet(_) => "worksheet",
                Kind::Strings(_) => "sst",
            };
            if space == 0 || local != root {
                return Err("xml_root");
            }
        }
        if let Kind::Sheet(sheet) = &mut self.kind {
            sheet.nodes += 1;
        }
        let nodes = self.totals.nodes.fetch_add(1, Relaxed) + 1;
        if depth > self.limits.xml_depth || nodes > self.limits.xml_nodes {
            return Err("xml_limit");
        }
        let mut size = 0;
        for (key, value) in attributes {
            self.note_name(key, true)?;
            size += chars(key) + u64::from(key.contains('}')) + chars(value);
        }
        if size > self.limits.record_chars {
            return Err("xml_record_limit");
        }

        // Structural tags count only when their whole path stays in the root's namespace.
        let parent = self.stack.last().map(|f| (f.tag, f.space));
        // Never ignore protection or hidden ranges in a second spreadsheet namespace.
        if space != 0 && self.stack.first().is_some_and(|root| root.space != space) {
            return Err("xml_invalid");
        }
        let same = parent.is_some_and(|(_, s)| s == space && space != 0);
        let tag = match (parent.map(|p| p.0), local) {
            (None, "worksheet") => Tag::Worksheet,
            (None, "sst") => Tag::Sst,
            _ if !same => Tag::Other,
            (Some(Tag::Worksheet), "dimension") => Tag::Dimension,
            (Some(Tag::Worksheet), "tableParts") => Tag::Tables,
            (Some(Tag::Tables), "tablePart") => Tag::Table,
            (Some(Tag::Worksheet), "conditionalFormatting") => Tag::Formatting,
            (Some(Tag::Worksheet), "dataValidations") => Tag::Validations,
            (Some(Tag::Validations), "dataValidation") => Tag::Validation,
            (Some(Tag::Worksheet), "sheetData") => Tag::SheetData,
            (Some(Tag::Worksheet), "cols") => Tag::Cols,
            (Some(Tag::Worksheet), "mergeCells") => Tag::MergeCells,
            (Some(Tag::Worksheet), "sheetProtection") => Tag::Protection,
            (Some(Tag::SheetData), "row") => Tag::Row,
            (Some(Tag::Cols), "col") => Tag::Col,
            (Some(Tag::MergeCells), "mergeCell") => Tag::Merge,
            (Some(Tag::Row), "c") => Tag::Cell,
            (Some(Tag::Cell), "f") => Tag::Formula,
            (Some(Tag::Cell), "v") => Tag::Value,
            (Some(Tag::Cell), "is") => Tag::Inline,
            (Some(Tag::Sst), "si") => Tag::Si,
            (Some(Tag::Inline | Tag::Si), "r") => Tag::Run,
            (Some(Tag::Inline | Tag::Si | Tag::Run), "t") => Tag::Text,
            _ => Tag::Other,
        };
        // Only the first `<is>` of a cell is read, as `element.find` does.
        let tag = if tag == Tag::Inline && self.cell.has_inline {
            Tag::Other
        } else {
            tag
        };

        if self.in_record {
            self.record_nodes += 1;
            self.record_chars += size;
        }
        let attribute = |wanted: &str| {
            attributes
                .iter()
                .find(|(k, _)| *k == wanted)
                .map(|(_, v)| *v)
        };
        let is_hidden_attribute = || !matches!(attribute("hidden").unwrap_or("0"), "0" | "false");

        match tag {
            Tag::Dimension => {
                if let Kind::Sheet(sheet) = &mut self.kind {
                    sheet.dimension = attribute("ref").map(str::to_owned);
                }
            }
            Tag::Table => {
                if let Kind::Sheet(sheet) = &mut self.kind {
                    let id = attribute(
                        "http://schemas.openxmlformats.org/officeDocument/2006/relationships}id",
                    )
                    .or_else(|| {
                        attribute("http://purl.oclc.org/ooxml/officeDocument/relationships}id")
                    });
                    if sheet.tables.len() >= self.limits.regions {
                        sheet.warnings.insert("region_budget".into());
                    } else if let Some(id) = id.filter(|id| {
                        !id.is_empty() && chars(id) <= 128 && !sheet.tables.iter().any(|t| t == id)
                    }) {
                        sheet.tables.push(id.to_owned());
                    } else {
                        sheet.warnings.insert("table_unavailable".into());
                    }
                }
            }
            Tag::Formatting | Tag::Validation => {
                if let Kind::Sheet(sheet) = &mut self.kind {
                    if sheet.rules.len() < 256 {
                        let field = |key| {
                            attribute(key)
                                .unwrap_or("")
                                .chars()
                                .take(128)
                                .collect::<String>()
                        };
                        sheet
                            .rules
                            .push((local.to_owned(), field("sqref"), field("type")));
                    } else {
                        sheet.warnings.insert("rule_budget".into());
                    }
                }
            }
            Tag::Protection => {
                let flags = ["sheet", "objects", "scenarios"];
                if attributes
                    .iter()
                    .any(|(k, v)| !flags.contains(k) || !matches!(*v, "0" | "false"))
                {
                    if let Kind::Sheet(sheet) = &mut self.kind {
                        sheet.restricted = true;
                        // Drop staged values at once; nothing later may add to them.
                        sheet.store = Store::default();
                    }
                }
            }
            Tag::Col => {
                if let Kind::Sheet(sheet) = &mut self.kind {
                    let bound = |key| attribute(key).and_then(|v| integer(v, 1, MAX_COL.into()));
                    if let (Some(lo), Some(hi), Some(width)) = (
                        bound("min"),
                        bound("max"),
                        attribute("width").and_then(|v| v.trim().parse::<f64>().ok()),
                    ) {
                        for i in lo..=hi.min(lo + 64) {
                            sheet.widths.insert(i as u32, width.min(60.0).max(2.0));
                        }
                    }
                }
                if is_hidden_attribute() {
                    if let Kind::Sheet(sheet) = &mut self.kind {
                        let bound =
                            |key| attribute(key).and_then(|v| integer(v, 1, MAX_COL.into()));
                        match (bound("min"), bound("max")) {
                            (Some(lo), Some(hi))
                                if lo <= hi && sheet.hidden_columns.len() < 2048 =>
                            {
                                sheet.hidden_columns.push((lo as u32, hi as u32));
                                self.late_columns |= sheet.store.len() > 0;
                            }
                            _ => {
                                sheet.warnings.insert("hidden_scope".into());
                                sheet.restricted = true;
                                sheet.store = Store::default();
                            }
                        }
                    }
                }
            }
            Tag::Merge => {
                if let Kind::Sheet(sheet) = &mut self.kind {
                    match attribute("ref").and_then(rectangle) {
                        Some(bounds) if sheet.merges.len() < 2048 => sheet.merges.push(bounds),
                        _ => sheet.merge_limit = true,
                    }
                }
            }
            Tag::Row => {
                let row = match attribute("r") {
                    Some(r) => integer(r, 1, MAX_ROW.into()).map(|v| v as u32),
                    None => Some(self.last_row + 1),
                };
                let row = row
                    .filter(|&r| self.last_row < r && r <= MAX_ROW)
                    .ok_or("row_order")?;
                (self.row, self.last_row, self.last_col) = (row, row, 0);
                self.row_hidden = is_hidden_attribute();
                if self.row_hidden {
                    if let Kind::Sheet(sheet) = &mut self.kind {
                        sheet.hidden_rows = true;
                    }
                } else {
                    self.open_record(size);
                }
            }
            Tag::Cell if !self.row_hidden && self.in_record => {
                let location = match attribute("r") {
                    Some(r) => coord(r),
                    None => Some((self.row, self.last_col + 1)),
                };
                let (_, col) = location
                    .filter(|&(row, col)| row == self.row && self.last_col < col && col <= MAX_COL)
                    .ok_or("cell_order")?;
                self.last_col = col;
                if self.totals.cells.fetch_add(1, Relaxed) + 1 > self.limits.cells {
                    return Err("cell_budget");
                }
                let style = match attribute("s") {
                    None | Some("0") => 0,
                    Some(s) => integer(s, 0, i32::MAX as u64).map_or(NONE, |v| v as u32),
                };
                self.cell = CellBuild {
                    reference: Some((self.row, col)),
                    source: Some(Source::parse(attribute("t").unwrap_or("n"))),
                    style,
                    explicit_style: attribute("s").is_some(),
                    ..CellBuild::default()
                };
                self.in_cell = true;
            }
            Tag::Formula if self.in_cell && !self.cell.has_formula => {
                self.cell.has_formula = true;
                let own = |key| attribute(key).map(str::to_owned);
                self.cell.formula_info = (own("t"), own("si"), own("ref"));
                self.begin_text();
            }
            Tag::Value if self.in_cell && !self.cell.has_value => {
                self.cell.has_value = true;
                self.begin_text();
            }
            Tag::Inline if self.in_cell && !self.cell.has_inline => self.cell.has_inline = true,
            Tag::Si => {
                if let Kind::Strings(strings) = &mut self.kind {
                    strings.taking = strings.wanted.contains(&strings.index);
                    if strings.charge_all || strings.taking {
                        self.cell = CellBuild::default();
                        self.open_record(size);
                    }
                }
            }
            Tag::Run => self.run_has_text = false,
            Tag::Text if self.in_record => {
                let wanted = match parent.map(|p| p.0) {
                    Some(Tag::Run) => !self.run_has_text,
                    _ => self.cell.direct.is_none(),
                };
                if wanted {
                    self.begin_text();
                }
            }
            _ => {}
        }
        if self.in_record
            && (self.record_nodes > self.limits.record_nodes
                || self.record_chars > self.limits.record_chars)
        {
            return Err("xml_record_limit");
        }
        self.stack.push(Frame {
            tag,
            space,
            chars: 0,
        });
        Ok(())
    }

    fn open_record(&mut self, size: u64) {
        self.in_record = true;
        self.record_nodes = 1;
        self.record_chars = size;
    }

    fn begin_text(&mut self) {
        self.collecting = true;
        self.text.clear();
    }

    fn data(&mut self, text: &str) -> Result<(), &'static str> {
        self.progress += 1;
        let count = chars(text);
        let Some(top) = self.stack.last_mut() else {
            return Ok(());
        };
        top.chars += count;
        let own = top.chars;
        let tag = top.tag;
        if self.in_record {
            self.record_chars += count;
            if self.record_chars > self.limits.record_chars {
                return Err("xml_record_limit");
            }
        }
        if own > self.limits.record_chars {
            return Err("xml_record_limit");
        }
        // Only text directly inside the collected leaf belongs to it.
        if self.collecting && matches!(tag, Tag::Formula | Tag::Value | Tag::Text) {
            self.text.push_str(text);
        }
        Ok(())
    }

    fn end(&mut self) -> Result<(), &'static str> {
        self.progress += 1;
        let frame = self.stack.pop().ok_or("xml_invalid")?;
        match frame.tag {
            Tag::Formula if self.collecting => {
                self.cell.formula = std::mem::take(&mut self.text);
                self.collecting = false;
            }
            Tag::Value if self.collecting => {
                self.cell.value = std::mem::take(&mut self.text);
                self.collecting = false;
            }
            Tag::Text if self.collecting => {
                let text = std::mem::take(&mut self.text);
                if self.stack.last().is_some_and(|f| f.tag == Tag::Run) {
                    self.cell.runs.push_str(&text);
                    self.run_has_text = true;
                } else {
                    self.cell.direct = Some(text);
                }
                self.collecting = false;
            }
            Tag::Cell if self.in_cell => {
                self.in_cell = false;
                self.stage_cell();
            }
            Tag::Row if self.in_record => {
                self.in_record = false;
                if let Kind::Sheet(sheet) = &mut self.kind {
                    sheet.rows += 1;
                }
            }
            Tag::Si => {
                if let Kind::Strings(strings) = &mut self.kind {
                    if self.in_record {
                        let text = self
                            .cell
                            .direct
                            .take()
                            .unwrap_or_else(|| std::mem::take(&mut self.cell.runs));
                        strings.bytes += 80 + 4 * chars(&text);
                        if strings.bytes > self.limits.strings_bytes {
                            return Err("shared_string_budget");
                        }
                        if strings.taking {
                            strings.found.insert(strings.index, text);
                        }
                    }
                    strings.index += 1;
                    self.in_record = false;
                }
            }
            _ => {}
        }
        Ok(())
    }

    fn stage_cell(&mut self) {
        let Kind::Sheet(sheet) = &mut self.kind else {
            return;
        };
        let build = std::mem::take(&mut self.cell);
        let (Some((row, col)), Some(source)) = (build.reference, build.source) else {
            return;
        };
        if sheet.restricted || is_hidden(&sheet.hidden_columns, col) {
            return;
        }
        let store = &mut sheet.store;
        let value = match source {
            Source::Inline if build.has_inline => {
                store.intern(build.direct.as_deref().unwrap_or(&build.runs))
            }
            Source::Inline => ABSENT,
            _ if !build.value.is_empty() => store.intern(&build.value),
            _ => ABSENT,
        };
        let mut info = NONE;
        let formula = if build.has_formula {
            let (t, si, reference) = build.formula_info;
            if t.is_some() || si.is_some() || reference.is_some() {
                let mut keep = |v: Option<String>| v.map(|v| store.intern(&v));
                let entry = (keep(t), keep(si), keep(reference));
                info = store.formulas.len() as u32;
                store.formulas.push(entry);
            }
            store.intern(&build.formula)
        } else {
            ABSENT
        };
        store.push(Cell {
            row,
            col: col as u16,
            source,
            has_value: build.has_value,
            style: build.style,
            explicit_style: build.explicit_style,
            value,
            formula,
            info,
        });
    }
}

impl Scanner {
    pub fn new(api: Api, limits: Limits, totals: Arc<Totals>, kind: Kind) -> Option<Scanner> {
        let mut state = Box::new(State {
            limits,
            totals,
            kind,
            stack: Vec::new(),
            names: HashSet::new(),
            root_seen: false,
            progress: 0,
            error: None,
            record_nodes: 0,
            record_chars: 0,
            in_record: false,
            row: 0,
            row_hidden: false,
            last_row: 0,
            last_col: 0,
            cell: CellBuild::default(),
            in_cell: false,
            run_has_text: false,
            collecting: false,
            text: String::new(),
            late_columns: false,
        });
        let handlers = Handlers {
            start: on_start,
            end: on_end,
            data: on_data,
            namespace: on_namespace,
            doctype: on_doctype,
        };
        let user = &mut *state as *mut State as *mut c_void;
        let xml = Xml::new(api, user, &handlers)?;
        Some(Scanner {
            xml,
            state,
            fed_without_progress: 0,
            in_prolog: true,
        })
    }

    fn step(&mut self, bytes: &[u8], last: bool) -> Result<(), &'static str> {
        let ok = self.xml.parse(bytes, last);
        match self.state.error {
            Some(code) => Err(code),
            None if !ok => Err("xml_invalid"),
            None => Ok(()),
        }
    }

    /// Consume one decoded chunk.
    pub fn feed(&mut self, chunk: &[u8]) -> Result<(), &'static str> {
        let before = self.state.progress;
        let mut rest = chunk;
        // One byte at a time until the root element, so a DOCTYPE stops input at once.
        while self.in_prolog && !rest.is_empty() {
            self.step(&rest[..1], false)?;
            rest = &rest[1..];
            self.in_prolog = !self.state.root_seen;
        }
        if !rest.is_empty() {
            self.step(rest, false)?;
        }
        if self.state.progress != before {
            self.fed_without_progress = 0;
        } else {
            self.fed_without_progress += chunk.len() as u64;
            if self.fed_without_progress > self.state.limits.record_chars {
                return Err("xml_record_limit");
            }
        }
        Ok(())
    }

    /// Bytes currently staged, for the caller's memory reservation.
    pub fn footprint(&self) -> usize {
        let staged = match &self.state.kind {
            Kind::Sheet(sheet) => sheet.footprint() * if self.state.late_columns { 2 } else { 1 },
            Kind::Strings(strings) => strings.bytes as usize,
        };
        let cell = &self.state.cell;
        staged
            + self.state.text.capacity()
            + cell.runs.capacity()
            + cell.formula.capacity()
            + cell.value.capacity()
            + cell.direct.as_ref().map_or(0, String::capacity)
    }

    /// Require a well-formed end, then release the parser.
    pub fn finish(mut self) -> Result<Kind, &'static str> {
        self.step(&[], true)?;
        let State {
            mut kind,
            late_columns,
            ..
        } = *self.state;
        if let Kind::Sheet(sheet) = &mut kind {
            if sheet.restricted {
                sheet.store = Store::default();
                sheet.dimension = None;
                sheet.tables.clear();
                sheet.widths.clear();
                sheet.rules.clear();
                sheet.hidden_columns.clear();
                sheet.hidden_rows = false;
                sheet.merges.clear();
                sheet.rows = 0;
            } else if late_columns {
                sheet.store = sheet.store.without_columns(&sheet.hidden_columns);
            }
            sheet.cells = sheet.store.len() as u64;
        }
        Ok(kind)
    }
}
