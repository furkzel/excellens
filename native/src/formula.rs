//! Port of the reference lexer in `src/formulas.py::shape`. Cell, range, full-column and
//! full-row references are extracted here. Names, structured, external and 3-D references
//! are only flagged, so the existing Python resolver keeps their semantics.

use crate::model::{coord, MAX_COL, MAX_ROW};

pub const AMBIGUOUS: u16 = 1;
pub const UNKNOWN_FUNCTION: u16 = 1 << 1;
pub const DYNAMIC_REF: u16 = 1 << 2;
pub const NAMED: u16 = 1 << 3;
pub const STRUCTURED: u16 = 1 << 4;
pub const EXTERNAL: u16 = 1 << 5;
pub const THREE_D: u16 = 1 << 6;
pub const SPILL: u16 = 1 << 7;
pub const UNSUPPORTED: u16 = 1 << 8;
pub const FORMULA_LIMIT: u16 = 1 << 9;
pub const ARRAY_OR_TABLE: u16 = 1 << 10;
pub const SHARED_ANCHOR: u16 = 1 << 11;

/// Reasons that can hide a dependent from the native reverse index.
pub const HIDES_DEPENDENTS: u16 =
    DYNAMIC_REF | NAMED | STRUCTURED | THREE_D | SPILL | SHARED_ANCHOR | FORMULA_LIMIT;

pub const REASONS: [(u16, &str); 12] = [
    (AMBIGUOUS, "ambiguous"),
    (UNKNOWN_FUNCTION, "unknown_function"),
    (DYNAMIC_REF, "dynamic"),
    (NAMED, "named"),
    (STRUCTURED, "structured"),
    (EXTERNAL, "external"),
    (THREE_D, "three_d"),
    (SPILL, "spill"),
    (UNSUPPORTED, "unsupported_syntax"),
    (FORMULA_LIMIT, "formula_limit"),
    (ARRAY_OR_TABLE, "array_or_table"),
    (SHARED_ANCHOR, "shared_anchor"),
];

const KNOWN: &str = "ABS ACOS AND AVERAGE AVERAGEIF AVERAGEIFS CEILING CHOOSE COLUMN COLUMNS CONCAT \
CONCATENATE COUNT COUNTA COUNTBLANK COUNTIF COUNTIFS DATE DATEDIF DATEVALUE DAY EDATE EOMONTH ERROR.TYPE \
EXACT FILTER FIND FLOOR FORMULATEXT HLOOKUP HYPERLINK IF IFERROR IFNA IFS INDEX INDIRECT INT ISBLANK \
ISERROR ISNA ISNUMBER ISTEXT LARGE LEFT LEN LET LOG LOOKUP LOWER MATCH MAX MEDIAN MID MIN MOD MONTH \
NETWORKDAYS NOT NOW NPV OFFSET OR PERCENTILE PIVOTBY POWER PRODUCT RAND RANDARRAY RANDBETWEEN REPLACE \
RIGHT ROUND ROUNDDOWN ROUNDUP ROW ROWS SEARCH SEQUENCE SIGN SMALL SORT SORTBY SQRT STDEV STDEV.P STDEV.S \
SUBTOTAL SUM SUMIF SUMIFS SUMPRODUCT SWITCH TEXT TEXTAFTER TEXTBEFORE TEXTJOIN TODAY TRANSPOSE TRIM \
UNIQUE UPPER VALUE VAR.P VAR.S VLOOKUP WEEKDAY WORKDAY XIRR XLOOKUP XMATCH YEAR GROUPBY TAKE DROP VSTACK \
HSTACK CELL INFO LAMBDA MAP REDUCE SCAN BYROW BYCOL ARRAYTOTEXT ISREF GETPIVOTDATA";

const DYNAMIC: &str =
    "INDIRECT OFFSET FILTER SORT SORTBY UNIQUE SEQUENCE RANDARRAY TRANSPOSE LAMBDA \
LET TAKE DROP VSTACK HSTACK MAP REDUCE SCAN BYROW BYCOL GROUPBY PIVOTBY";

/// A resolved-coordinate reference. `sheet` is the unquoted qualifier.
#[derive(Debug, PartialEq)]
pub struct Reference {
    pub sheet: Option<String>,
    pub bounds: (u32, u32, u32, u32),
}

#[derive(Default)]
pub struct Parsed {
    pub references: Vec<Reference>,
    pub functions: Vec<String>,
    pub reasons: u16,
}

fn word_char(c: char) -> bool {
    c.is_alphanumeric() || c == '_'
}

fn name_char(c: char) -> bool {
    word_char(c) || c == '.' || c == '\\'
}

fn at(f: &[char], i: usize) -> Option<char> {
    f.get(i).copied()
}

/// The `(?![\w.$])` lookahead.
fn closed(f: &[char], i: usize) -> bool {
    !at(f, i).is_some_and(|c| word_char(c) || c == '.' || c == '$')
}

fn letters(f: &[char], mut i: usize) -> Option<usize> {
    i += usize::from(at(f, i) == Some('$'));
    let start = i;
    while i - start < 3 && at(f, i).is_some_and(|c| c.is_ascii_alphabetic()) {
        i += 1;
    }
    (i > start).then_some(i)
}

fn row_digits(f: &[char], mut i: usize) -> Option<usize> {
    i += usize::from(at(f, i) == Some('$'));
    if !at(f, i).is_some_and(|c| ('1'..='9').contains(&c)) {
        return None;
    }
    let start = i;
    while i - start < 7 && at(f, i).is_some_and(|c| c.is_ascii_digit()) {
        i += 1;
    }
    Some(i)
}

fn a1(f: &[char], i: usize) -> Option<usize> {
    row_digits(f, letters(f, i)?)
}

/// `left:right` built from one part matcher, followed by the lookahead.
fn pair(f: &[char], i: usize, part: fn(&[char], usize) -> Option<usize>) -> Option<(usize, usize)> {
    let colon = part(f, i)?;
    if at(f, colon) != Some(':') {
        return None;
    }
    let end = part(f, colon + 1)?;
    closed(f, end).then_some((colon, end))
}

fn text(f: &[char], from: usize, to: usize) -> String {
    f[from..to].iter().collect()
}

/// `QUAL`: a quoted or bare sheet qualifier ending in `!`. Returns (name, end).
fn qualifier(f: &[char], start: usize) -> Option<(String, usize)> {
    if at(f, start) == Some('\'') {
        let mut i = start + 1;
        loop {
            match at(f, i)? {
                '\'' if at(f, i + 1) == Some('\'') => i += 2,
                '\'' => break,
                _ => i += 1,
            }
        }
        if i == start + 1 || at(f, i + 1) != Some('!') {
            return None;
        }
        return Some((text(f, start + 1, i).replace("''", "'"), i + 2));
    }
    let mut i = start;
    if at(f, i) == Some('[') {
        let close = (i + 1..f.len()).find(|&j| f[j] == ']')?;
        if close == i + 1 {
            return None;
        }
        i = close + 1;
    }
    let word = |mut j: usize| {
        let begin = j;
        while at(f, j).is_some_and(name_char) {
            j += 1;
        }
        (j > begin).then_some(j)
    };
    i = word(i)?;
    if at(f, i) == Some(':') {
        i = word(i + 1)?;
    }
    (at(f, i) == Some('!')).then(|| (text(f, start, i), i + 1))
}

/// `STRING`, including its backtracking onto an earlier `""`.
fn string_end(f: &[char], start: usize) -> Option<usize> {
    let mut i = start + 1;
    let mut fallback = None;
    while i < f.len() {
        if f[i] != '"' {
            i += 1;
        } else if at(f, i + 1) == Some('"') {
            fallback = Some(i + 1);
            i += 2;
        } else {
            return Some(i + 1);
        }
    }
    fallback
}

fn error_end(f: &[char], start: usize) -> Option<usize> {
    const ERRORS: [&str; 9] = [
        "#REF!", "#N/A", "#VALUE!", "#DIV/0!", "#NAME?", "#NUM!", "#NULL!", "#SPILL!", "#CALC!",
    ];
    ERRORS.iter().find_map(|e| {
        let end = start + e.len();
        let same = end <= f.len()
            && f[start..end]
                .iter()
                .zip(e.chars())
                .all(|(a, b)| a.to_ascii_uppercase() == b);
        same.then_some(end)
    })
}

fn number_end(f: &[char], start: usize) -> Option<usize> {
    let digits = |mut i: usize| {
        while at(f, i).is_some_and(|c| c.is_ascii_digit()) {
            i += 1;
        }
        i
    };
    let mut i = digits(start);
    if i > start {
        if at(f, i) == Some('.') {
            i = digits(i + 1);
        }
    } else if at(f, start) == Some('.') && digits(start + 1) > start + 1 {
        i = digits(start + 1);
    } else {
        return None;
    }
    if matches!(at(f, i), Some('e' | 'E')) {
        let sign = i + 1 + usize::from(matches!(at(f, i + 1), Some('+' | '-')));
        if digits(sign) > sign {
            i = digits(sign);
        }
    }
    (!at(f, i).is_some_and(|c| word_char(c) || c == '.')).then_some(i)
}

fn space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// One endpoint after applying a shared-formula shift; `$` pins a coordinate.
fn shifted(raw: &str, shift: (i64, i64)) -> Option<(u32, u32)> {
    let (row, col) = coord(raw)?;
    let column_absolute = raw.starts_with('$');
    let row_absolute = raw.trim_start_matches('$').contains('$');
    let row = i64::from(row) + if row_absolute { 0 } else { shift.0 };
    let col = i64::from(col) + if column_absolute { 0 } else { shift.1 };
    ((1..=i64::from(MAX_ROW)).contains(&row) && (1..=i64::from(MAX_COL)).contains(&col))
        .then_some((row as u32, col as u32))
}

#[derive(Clone, Copy)]
enum Shape {
    FullColumn,
    FullRow,
    Cell,
}

pub fn parse(formula: &str, shift: (i64, i64)) -> Parsed {
    let mut out = Parsed::default();
    let f: Vec<char> = formula.chars().collect();
    if formula.trim().is_empty() || f.len() > 8192 {
        out.reasons |= if f.len() > 8192 {
            FORMULA_LIMIT
        } else {
            UNSUPPORTED
        };
        return out;
    }
    // Cell and range references are discarded on unsupported syntax; full-span ones are kept.
    let mut full: Vec<Reference> = Vec::new();
    let mut parens: Vec<bool> = Vec::new();
    let mut i = usize::from(f[0] == '=');
    'scan: while i < f.len() {
        let ch = f[i];
        if space(ch) {
            let mut end = i;
            while at(&f, end).is_some_and(space) {
                end += 1;
            }
            if i > 0
                && !"( ,;+-*/^&=<>".contains(f[i - 1])
                && at(&f, end).is_some_and(|c| !"),;+-*/^&=<>%".contains(c))
            {
                out.reasons |= AMBIGUOUS;
            }
            i = end;
            continue;
        }
        if ch == '"' {
            if let Some(end) = string_end(&f, i) {
                i = end;
                continue;
            }
        }
        if ch == '#' {
            if let Some(end) = error_end(&f, i) {
                out.reasons |= AMBIGUOUS;
                i = end;
                continue;
            }
        }
        let mut word_end = i;
        while at(&f, word_end).is_some_and(name_char) {
            word_end += 1;
        }
        let word = word_end > i;
        if word && !f[i].is_numeric() {
            let mut open = word_end;
            while at(&f, open).is_some_and(space) {
                open += 1;
            }
            if at(&f, open) == Some('(') {
                let upper = text(&f, i, word_end).to_uppercase();
                let name = upper.strip_prefix("_XLFN.").unwrap_or(&upper);
                let name = name.strip_prefix("_XLWS.").unwrap_or(name);
                if KNOWN.split_whitespace().any(|k| k == name) {
                    out.functions.push(name.to_owned());
                } else {
                    out.functions.push("other".to_owned());
                    out.reasons |= UNKNOWN_FUNCTION;
                }
                if DYNAMIC.split_whitespace().any(|k| k == name) {
                    out.reasons |= DYNAMIC_REF;
                }
                parens.push(true);
                i = open + 1;
                continue;
            }
        }
        let found = qualifier(&f, i);
        let cursor = found.as_ref().map_or(i, |(_, end)| *end);
        let sheet = found.map(|(name, _)| name);
        let odd_sheet = sheet.as_ref().is_some_and(|s| s.contains(['[', ':', ']']));
        let external = sheet.as_ref().is_some_and(|s| s.contains('['));

        let matched = pair(&f, cursor, letters)
            .map(|(c, e)| (Shape::FullColumn, Some(c), e))
            .or_else(|| pair(&f, cursor, row_digits).map(|(c, e)| (Shape::FullRow, Some(c), e)))
            .or_else(|| match pair(&f, cursor, a1) {
                Some((c, e)) => Some((Shape::Cell, Some(c), e)),
                None => a1(&f, cursor)
                    .filter(|&e| closed(&f, e))
                    .map(|e| (Shape::Cell, None, e)),
            });
        if let Some((shape, colon, end)) = matched {
            i = end;
            if odd_sheet {
                out.reasons |= if external { EXTERNAL } else { THREE_D };
                continue;
            }
            let left = text(&f, cursor, colon.unwrap_or(end));
            let right = colon.map(|c| text(&f, c + 1, end));
            match shape {
                Shape::Cell => {
                    let a = shifted(&left, shift);
                    let b = match &right {
                        Some(r) => shifted(r, shift),
                        None => a,
                    };
                    match (a, b) {
                        (Some(a), Some(b)) => out.references.push(Reference {
                            sheet,
                            bounds: (a.0, a.1, b.0, b.1),
                        }),
                        _ => out.reasons |= AMBIGUOUS,
                    }
                }
                _ => {
                    // Full spans are never shifted, matching the Python resolver.
                    let right = right.unwrap_or_default();
                    let (l, r) = (left.replace('$', ""), right.replace('$', ""));
                    let bounds = match shape {
                        Shape::FullColumn => coord(&format!("{l}1"))
                            .zip(coord(&format!("{r}1")))
                            .map(|(a, b)| (1, a.1.min(b.1), MAX_ROW, a.1.max(b.1))),
                        _ => coord(&format!("A{l}"))
                            .zip(coord(&format!("A{r}")))
                            .map(|(a, b)| (a.0.min(b.0), 1, a.0.max(b.0), MAX_COL)),
                    };
                    match bounds {
                        Some(bounds) => full.push(Reference { sheet, bounds }),
                        None => out.reasons |= AMBIGUOUS,
                    }
                }
            }
            continue 'scan;
        }

        if sheet.is_some() {
            let mut end = cursor;
            while at(&f, end).is_some_and(name_char) {
                end += 1;
            }
            if sheet.as_ref().is_some_and(|s| s.contains(['[', ':'])) {
                out.reasons |= if external { EXTERNAL } else { THREE_D };
                i = cursor;
            } else if end > cursor {
                out.reasons |= NAMED;
                i = end;
            } else {
                out.reasons |= AMBIGUOUS;
                i = cursor;
            }
        } else if ch == '[' || (word && at(&f, word_end) == Some('[')) {
            if word && ch != '[' {
                i = word_end;
            }
            let mut depth = 0i64;
            let mut closed_at = None;
            for end in i..f.len() {
                let escaped = end > 0 && f[end - 1] == '\'';
                if f[end] == '[' && !escaped {
                    depth += 1;
                } else if f[end] == ']' && !escaped {
                    depth -= 1;
                    if depth == 0 {
                        closed_at = Some(end + 1);
                        break;
                    }
                }
            }
            i = closed_at.unwrap_or_else(|| {
                out.reasons |= UNSUPPORTED;
                f.len()
            });
            out.reasons |= STRUCTURED;
        } else if let Some(end) = number_end(&f, i) {
            i = end;
        } else if word {
            let name = text(&f, i, word_end).to_uppercase();
            if name != "TRUE" && name != "FALSE" {
                out.reasons |= NAMED;
            }
            i = word_end;
        } else {
            match ch {
                '(' => parens.push(false),
                ')' => {
                    if parens.pop().is_none() {
                        out.reasons |= UNSUPPORTED;
                    }
                }
                '#' => out.reasons |= SPILL,
                '@' => out.reasons |= DYNAMIC_REF,
                '+' | '-' | '*' | '/' | '^' | '&' | '=' | '<' | '>' | ',' | ';' | '%' => {}
                _ => out.reasons |= UNSUPPORTED,
            }
            i += 1;
        }
    }
    if !parens.is_empty() {
        out.reasons |= UNSUPPORTED;
    }
    if out.reasons & UNSUPPORTED != 0 {
        out.references.clear();
    }
    out.references.append(&mut full);
    out
}
