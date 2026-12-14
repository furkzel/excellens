//! Sparse typed staging blocks and the PA01 lexical rules. No Python here.

pub const MAX_ROW: u32 = 1_048_576;
pub const MAX_COL: u32 = 16_384;
const BLOCK_CELLS: usize = 8192;
const BLOCK_TEXT: usize = 64 * 1024;
pub const NONE: u32 = u32::MAX;

/// Source `t` attribute.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Source {
    Number,
    Shared,
    Inline,
    Str,
    Bool,
    Error,
    IsoDate,
    Other,
}

impl Source {
    pub fn parse(t: &str) -> Source {
        match t {
            "n" => Source::Number,
            "s" => Source::Shared,
            "inlineStr" => Source::Inline,
            "str" => Source::Str,
            "b" => Source::Bool,
            "e" => Source::Error,
            "d" => Source::IsoDate,
            _ => Source::Other,
        }
    }
}

#[derive(Clone, Copy)]
pub struct Span {
    block: u32,
    start: u32,
    len: u32,
}

pub const ABSENT: Span = Span {
    block: NONE,
    start: 0,
    len: 0,
};

#[derive(Clone, Copy)]
pub struct Cell {
    pub row: u32,
    pub col: u16,
    pub source: Source,
    pub has_value: bool,
    /// Index into the style kind table; `NONE` for an unparsable `s`.
    pub style: u32,
    pub explicit_style: bool,
    /// `<v>` text, or inline string text for `inlineStr`. Absent when empty.
    pub value: Span,
    pub formula: Span,
    /// Index into `Store::formulas`, or `NONE`.
    pub info: u32,
}

// XML cannot contain NUL. Ordinary values use an offset into terminated UTF-8
// blocks. Formula records, long values and uncommon styles use the full layout.
#[derive(Clone, Copy)]
struct Packed {
    row: u32,
    col: u16,
    style: u16,
    payload: u32,
}

#[derive(Default)]
pub struct Store {
    blocks: Vec<Vec<Packed>>,
    extra: Vec<Cell>,
    text: Vec<String>,
    /// `(t, si, ref)` of formulas that carry any of them.
    pub formulas: Vec<(Option<Span>, Option<Span>, Option<Span>)>,
    text_bytes: usize,
    len: usize,
}

impl Store {
    pub fn len(&self) -> usize {
        self.len
    }

    pub fn intern(&mut self, value: &str) -> Span {
        let fits = self
            .text
            .last()
            .is_some_and(|b| b.capacity() - b.len() > value.len());
        if !fits {
            let capacity = BLOCK_TEXT.max(value.len() + 1);
            self.text_bytes += capacity;
            self.text.push(String::with_capacity(capacity));
        }
        let block = self.text.len() - 1;
        let start = self.text[block].len();
        self.text[block].push_str(value);
        self.text[block].push('\0');
        Span {
            block: block as u32,
            start: start as u32,
            len: value.len() as u32,
        }
    }

    pub fn get(&self, span: Span) -> Option<&str> {
        if span.block == NONE {
            return None;
        }
        let start = span.start as usize;
        Some(&self.text[span.block as usize][start..start + span.len as usize])
    }

    pub fn push(&mut self, cell: Cell) {
        if self.blocks.last().is_none_or(|b| b.len() == BLOCK_CELLS) {
            self.blocks.push(Vec::with_capacity(BLOCK_CELLS));
        }
        let plain = cell.formula.block == NONE
            && cell.style <= u16::MAX as u32
            && (cell.value.block == NONE || cell.value.block < 65535);
        let packed = if plain {
            Packed {
                row: cell.row
                    | ((cell.source as u32) << 21)
                    | ((cell.has_value as u32) << 24)
                    | ((cell.explicit_style as u32) << 25),
                col: cell.col,
                style: cell.style as u16,
                payload: if cell.value.block == NONE {
                    NONE
                } else {
                    (cell.value.block << 16) | cell.value.start
                },
            }
        } else {
            let payload = self.extra.len() as u32;
            self.extra.push(cell);
            Packed {
                row: 0,
                col: 0,
                style: 0,
                payload,
            }
        };
        self.blocks.last_mut().unwrap().push(packed);
        self.len += 1;
    }

    pub fn cell(&self, index: usize) -> Cell {
        let p = self.blocks[index / BLOCK_CELLS][index % BLOCK_CELLS];
        if p.row == 0 {
            return self.extra[p.payload as usize];
        }
        let value = if p.payload == NONE {
            ABSENT
        } else {
            let block = p.payload >> 16;
            let start = p.payload & 65535;
            let len = self.text[block as usize][start as usize..]
                .find('\0')
                .unwrap() as u32;
            Span { block, start, len }
        };
        let source = [
            Source::Number,
            Source::Shared,
            Source::Inline,
            Source::Str,
            Source::Bool,
            Source::Error,
            Source::IsoDate,
            Source::Other,
        ][((p.row >> 21) & 7) as usize];
        Cell {
            row: p.row & 0x1fffff,
            col: p.col,
            style: p.style.into(),
            explicit_style: p.row & (1 << 25) != 0,
            source,
            has_value: p.row & (1 << 24) != 0,
            value,
            formula: ABSENT,
            info: NONE,
        }
    }

    pub fn cells(&self) -> impl Iterator<Item = Cell> + '_ {
        (0..self.len).map(|i| self.cell(i))
    }

    /// Bytes held, by capacity.
    pub fn footprint(&self) -> usize {
        self.blocks.len() * BLOCK_CELLS * std::mem::size_of::<Packed>()
            + self.extra.capacity() * std::mem::size_of::<Cell>()
            + self.blocks.capacity() * std::mem::size_of::<Vec<Packed>>()
            + self.text.capacity() * std::mem::size_of::<String>()
            + self.text_bytes
            + self.formulas.capacity()
                * std::mem::size_of::<(Option<Span>, Option<Span>, Option<Span>)>()
    }

    /// Rebuild without the given columns, so their text does not survive in memory.
    pub fn without_columns(&self, hidden: &[(u32, u32)]) -> Store {
        let mut kept = Store::default();
        for cell in self.cells() {
            if is_hidden(hidden, cell.col as u32) {
                continue;
            }
            let mut copy = cell;
            copy.value = self.get(cell.value).map_or(ABSENT, |t| kept.intern(t));
            copy.formula = self.get(cell.formula).map_or(ABSENT, |t| kept.intern(t));
            if cell.info != NONE {
                let (t, si, reference) = self.formulas[cell.info as usize];
                let mut move_to =
                    |s: Option<Span>| s.and_then(|s| self.get(s)).map(|v| kept.intern(v));
                let info = (move_to(t), move_to(si), move_to(reference));
                copy.info = kept.formulas.len() as u32;
                kept.formulas.push(info);
            }
            kept.push(copy);
        }
        kept
    }
}

pub fn is_hidden(ranges: &[(u32, u32)], col: u32) -> bool {
    ranges.iter().any(|&(lo, hi)| lo <= col && col <= hi)
}

/// PA01 `integer()`: at most ten ASCII digits within `lower..=upper`.
pub fn integer(value: &str, lower: u64, upper: u64) -> Option<u64> {
    if value.is_empty() || value.len() > 10 || !value.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let number: u64 = value.parse().ok()?;
    (lower..=upper).contains(&number).then_some(number)
}

/// PA01 `coord()`.
pub fn coord(text: &str) -> Option<(u32, u32)> {
    let bytes = text.as_bytes();
    let mut i = usize::from(bytes.first() == Some(&b'$'));
    let (mut col, mut letters) = (0u32, 0);
    while i < bytes.len() && bytes[i].is_ascii_alphabetic() {
        col = col * 26 + u32::from(bytes[i].to_ascii_uppercase() - b'A') + 1;
        letters += 1;
        if letters > 3 {
            return None;
        }
        i += 1;
    }
    if letters == 0 || col > MAX_COL || i >= bytes.len() {
        return None;
    }
    if bytes[i] == b'$' {
        i += 1;
    }
    let digits = bytes.get(i..)?;
    if digits.is_empty() || digits.len() > 7 || !(b'1'..=b'9').contains(&digits[0]) {
        return None;
    }
    if !digits.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let row: u32 = text[i..].parse().ok()?;
    (row <= MAX_ROW).then_some((row, col))
}

/// PA01 `rectangle()`.
pub fn rectangle(text: &str) -> Option<(u32, u32, u32, u32)> {
    let (first, last) = text.split_once(':').unwrap_or((text, ""));
    let a = coord(first)?;
    let b = coord(if last.is_empty() { first } else { last })?;
    (a.0 <= b.0 && a.1 <= b.1).then_some((a.0, a.1, b.0, b.1))
}

/// PA01 numeric acceptance: `NUMERIC`, 128 characters, adjusted exponent within 308.
pub fn numeric(raw: &str) -> bool {
    if raw.len() > 128 {
        return false;
    }
    let bytes = raw.as_bytes();
    let mut i = usize::from(matches!(bytes.first(), Some(b'+' | b'-')));
    let digits = |i: &mut usize| {
        let start = *i;
        while bytes.get(*i).is_some_and(u8::is_ascii_digit) {
            *i += 1;
        }
        start..*i
    };
    let whole = digits(&mut i);
    let mut fraction = 0..0;
    if bytes.get(i) == Some(&b'.') {
        i += 1;
        fraction = digits(&mut i);
    }
    if whole.is_empty() && fraction.is_empty() {
        return false;
    }
    let mut exponent: i64 = 0;
    if matches!(bytes.get(i), Some(b'e' | b'E')) {
        i += 1;
        let negative = bytes.get(i) == Some(&b'-');
        i += usize::from(matches!(bytes.get(i), Some(b'+' | b'-')));
        let power = digits(&mut i);
        if power.is_empty() || power.len() > 4 {
            return false;
        }
        exponent = raw[power].parse().unwrap_or(0);
        if negative {
            exponent = -exponent;
        }
    }
    if i != bytes.len() {
        return false;
    }
    let fraction_len = fraction.len() as i64;
    let significant = bytes[whole]
        .iter()
        .chain(&bytes[fraction])
        .skip_while(|&&d| d == b'0')
        .count()
        .max(1) as i64;
    (exponent - fraction_len + significant - 1).abs() <= 308
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coordinates() {
        assert_eq!(coord("A1"), Some((1, 1)));
        assert_eq!(coord("$xfd$1048576"), Some((MAX_ROW, MAX_COL)));
        for bad in [
            "", "A0", "A01", "XFE1", "A1048577", "1A", "AAAA1", "A1 ", "Ä1", "A$",
        ] {
            assert_eq!(coord(bad), None, "{bad}");
        }
        assert_eq!(rectangle("A1:B2"), Some((1, 1, 2, 2)));
        assert_eq!(rectangle("B2:A1"), None);
        assert_eq!(rectangle("C3:"), Some((3, 3, 3, 3)));
    }

    #[test]
    fn numbers() {
        for good in [
            "0", "-0.00", "1.50", ".5", "5.", "+2E-3", "1e308", "0.1e-307",
        ] {
            assert!(numeric(good), "{good}");
        }
        for bad in [
            "", ".", "1e", "1e00001", "1_000", "NaN", "inf", " 1", "1e309", "0e999",
        ] {
            assert!(!numeric(bad), "{bad}");
        }
        assert_eq!(integer("007", 0, 10), Some(7));
        assert_eq!(integer("-1", 0, 10), None);
        assert_eq!(integer("12345678901", 0, u64::MAX), None);
    }

    #[test]
    fn hidden_columns_leave_no_text() {
        let mut store = Store::default();
        for (col, text) in [(1u16, "keep"), (2, "secret")] {
            let value = store.intern(text);
            store.push(Cell {
                row: 1,
                col,
                source: Source::Str,
                has_value: true,
                style: 0,
                explicit_style: false,
                value,
                formula: ABSENT,
                info: NONE,
            });
        }
        let kept = store.without_columns(&[(2, 2)]);
        assert_eq!(kept.len(), 1);
        assert!(!kept.text.iter().any(|b| b.contains("secret")));
    }
}
