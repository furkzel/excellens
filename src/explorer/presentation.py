"""Centralized, cached cell presentation for UI surfaces (Explorer, Inspector, Studio preview).

Presentation only: raw values, sorting keys, exports and stored data never pass through this module.
- ``general_number`` renders Excel "General": at most 15 significant digits, so stored binary residue such as
  ``9.7200000000000006`` reads ``9.72``.
- ``present`` applies a cell's workbook number format (decimals, grouping, percent, scientific, literal and
  currency text, sections for negatives/zero, date and time tokens). Unsupported constructs (fractions,
  conditional sections, elapsed time, text sections) fall back to General, never to a wrong rendering.
"""
from __future__ import annotations

from dataclasses import dataclass
import datetime as _dt
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import lru_cache
import re
from typing import Any

_SIG = 15
_BUILTIN = {
    1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00",
    15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss",
    37: "#,##0 ;(#,##0)", 38: "#,##0 ;(#,##0)", 39: "#,##0.00;(#,##0.00)", 40: "#,##0.00;(#,##0.00)",
    45: "mm:ss", 48: "##0.0E+0",
}
# Locale-dependent built-ins (short date, short date-time) keep the ISO rendering already used app-wide.
_ISO_BUILTINS = {14, 22}
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _to_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return Decimal(repr(value))
    return None


def general_number(value: Any, raw: str | None = None) -> str | None:
    """Excel-General rendering with 15 significant digits; None if not a finite number."""
    d = _to_decimal(value)
    if d is None:
        return None
    if raw is not None and "." not in raw and "e" not in raw.lower() and raw.lstrip("-").isdigit():
        return raw  # integral source text (incl. >15-digit identifiers) is shown verbatim
    if d == 0:
        return "0"
    if d == d.to_integral_value() and abs(d) < Decimal(10) ** _SIG:
        return str(int(d))
    text = format(d, f".{_SIG}g")
    if "e" in text.lower():
        mant, exp = re.split("[eE]", text)
        if "." in mant:
            mant = mant.rstrip("0").rstrip(".")
        sign = "-" if int(exp) < 0 else "+"
        return f"{mant}E{sign}{abs(int(exp)):02d}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


# ---------------------------------------------------------------- format compilation

@dataclass(frozen=True, slots=True)
class _Numeric:
    prefix: str
    suffix: str
    min_int: int
    group: bool
    min_dec: int
    max_dec: int
    percent: int
    scale: int
    sci: bool
    sci_plus: bool
    exp_digits: int


@dataclass(frozen=True, slots=True)
class _Literal:
    text: str


@dataclass(frozen=True, slots=True)
class _Date:
    tokens: tuple[tuple[str, str], ...]  # (kind, text)
    ampm: bool


def _split_sections(code: str) -> list[str]:
    out, cur, quoted, bracket = [], [], False, False
    i = 0
    while i < len(code):
        ch = code[i]
        if ch == "\\" and i + 1 < len(code):
            cur.append(code[i:i + 2]); i += 2; continue
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch == "[":
            bracket = True
        elif not quoted and ch == "]":
            bracket = False
        if ch == ";" and not quoted and not bracket:
            out.append("".join(cur)); cur = []
        else:
            cur.append(ch)
        i += 1
    out.append("".join(cur))
    return out


def _lex(section: str) -> list[tuple[str, str]] | None:
    """Split into ('lit', text) and ('code', text) runs. None for unsupported constructs."""
    tokens: list[tuple[str, str]] = []
    i = 0
    while i < len(section):
        ch = section[i]
        for marker in ("am/pm", "a/p"):
            if section[i:i + len(marker)].lower() == marker:
                tokens.append(("code", marker)); i += len(marker)
                break
        else:
            marker = None
        if marker:
            continue
        if ch == '"':
            j = section.find('"', i + 1)
            if j < 0:
                return None
            tokens.append(("lit", section[i + 1:j])); i = j + 1; continue
        if ch == "\\" and i + 1 < len(section):
            tokens.append(("lit", section[i + 1])); i += 2; continue
        if ch == "_" and i + 1 < len(section):
            tokens.append(("lit", " ")); i += 2; continue
        if ch == "*" and i + 1 < len(section):
            i += 2; continue
        if ch == "[":
            j = section.find("]", i)
            if j < 0:
                return None
            inner = section[i + 1:j]
            if inner.startswith("$"):
                tokens.append(("lit", inner[1:].split("-", 1)[0]))
            elif re.fullmatch(r"(?i)red|black|blue|green|white|yellow|magenta|cyan|color\s*\d+", inner):
                pass  # colour: presentation colour is not reproduced
            else:
                return None  # conditions, elapsed time, locale/calendar codes
            i = j + 1; continue
        if ch == "@":
            return None  # text sections
        if ch in " -+()$€£¥₺₽:,!^&'~{}<>=":
            if ch == "," or ch == ":":
                tokens.append(("code", ch))
            else:
                tokens.append(("lit", ch))
            i += 1; continue
        tokens.append(("code", ch)); i += 1
    return tokens


def _compile_numeric(tokens: list[tuple[str, str]]) -> _Numeric | None:
    codes = [(k, t) for k, t in tokens]
    first = next((i for i, (k, t) in enumerate(codes) if k == "code" and t in "0#?.,"), None)
    if first is None:
        return None
    last = max(i for i, (k, t) in enumerate(codes) if k == "code" and t in "0#?.,Ee+-" or (k == "lit" and t in "+-" and i > first and codes[i - 1][1] in "Ee"))
    prefix = "".join(t for k, t in codes[:first] if k == "lit" or t == "%")
    suffix = "".join(t for k, t in codes[last + 1:] if k == "lit" or t == "%")
    core = "".join(t for k, t in codes[first:last + 1])
    if any(t not in "0#?.,%Ee+- " for k, t in codes if k == "code"):
        return None  # fractions ("/") and unknown placeholders
    percent = sum(t.count("%") for k, t in codes if k == "code")
    sci = bool(re.search(r"[Ee][+-]", core))
    exp_part = ""
    if sci:
        core, sign, exp_part = re.split(r"[Ee]([+-])", core, maxsplit=1)
    scale = 0
    while core.endswith(","):
        scale += 1; core = core[:-1]
    int_part, _, dec_part = core.partition(".")
    return _Numeric(
        prefix=prefix, suffix=suffix,
        min_int=int_part.count("0"), group="," in int_part,
        min_dec=dec_part.count("0"), max_dec=sum(dec_part.count(c) for c in "0#?"),
        percent=percent, scale=scale, sci=sci, sci_plus=sci and sign == "+", exp_digits=max(1, exp_part.count("0")),
    )


_DATE_RE = re.compile(r"(?i)yyyy|yy|mmmm|mmm|mm|m|dddd|ddd|dd|d|hh|h|ss|s|am/pm|a/p|\.0+")


def _compile_date(tokens: list[tuple[str, str]]) -> _Date | None:
    out: list[tuple[str, str]] = []
    for kind, text in tokens:
        if kind == "lit" or text in ",:/":
            out.append(("lit", text)); continue
        if text == "." and not (out and out[-1][0] == "raw" and out[-1][1].lower().endswith("s")):
            out.append(("lit", text)); continue
        out.append(("raw", text))
    joined: list[tuple[str, str]] = []
    buf = ""
    for kind, text in out:
        if kind == "raw":
            buf += text
        else:
            if buf:
                joined.append(("raw", buf)); buf = ""
            joined.append((kind, text))
    if buf:
        joined.append(("raw", buf))
    toks: list[tuple[str, str]] = []
    for kind, text in joined:
        if kind == "lit":
            toks.append(("lit", text)); continue
        pos = 0
        for m in _DATE_RE.finditer(text):
            if m.start() > pos:
                if text[pos:m.start()].strip(" "):
                    return None
                toks.append(("lit", text[pos:m.start()]))
            toks.append(("tok", m.group(0).lower())); pos = m.end()
        if pos < len(text):
            if text[pos:].strip(" "):
                return None
            toks.append(("lit", text[pos:]))
    # "m"/"mm" directly after an hour or before seconds means minutes.
    resolved: list[tuple[str, str]] = []
    tok_idx = [i for i, (k, _) in enumerate(toks) if k == "tok"]
    for n, i in enumerate(tok_idx):
        k, t = toks[i]
        if t in ("m", "mm"):
            prev_t = toks[tok_idx[n - 1]][1] if n else ""
            next_t = toks[tok_idx[n + 1]][1] if n + 1 < len(tok_idx) else ""
            if prev_t in ("h", "hh") or next_t in ("s", "ss"):
                toks[i] = ("tok", "min" if t == "m" else "mmin")
    ampm = any(k == "tok" and t in ("am/pm", "a/p") for k, t in toks)
    if not any(k == "tok" for k, _ in toks):
        return None
    return _Date(tuple(toks), ampm)


@lru_cache(maxsize=1024)
def compile_format(code: str) -> tuple[Any, ...] | None:
    """Compile an Excel number format (custom text or ``builtin:N``). None means General/unsupported."""
    if not code or code.lower() == "general":
        return None
    if code.startswith("builtin:"):
        try:
            num = int(code.split(":", 1)[1])
        except ValueError:
            return None
        if num in _ISO_BUILTINS:
            return ("iso",)
        code = _BUILTIN.get(num, "")
        if not code:
            return None
    sections = _split_sections(code)
    compiled: list[Any] = []
    for section in sections[:3]:
        if section.strip().lower() == "general":
            compiled.append(None); continue
        tokens = _lex(section)
        if tokens is None:
            return None
        letters = "".join(t for k, t in tokens if k == "code").lower()
        if re.search(r"[ydhs]", letters.replace("e", "")) or (re.search(r"m", letters) and not re.search(r"[0#?]", letters)):
            spec = _compile_date(tokens)
        else:
            spec = _compile_numeric(tokens)
        if spec is None and tokens and all(k == "lit" for k, _ in tokens):
            spec = _Literal("".join(t for _, t in tokens))
        if spec is None and section.strip():
            return None
        compiled.append(spec)
    return tuple(compiled) if compiled else None


# ---------------------------------------------------------------- rendering

def _group(digits: str) -> str:
    out = []
    while len(digits) > 3:
        out.append(digits[-3:]); digits = digits[:-3]
    out.append(digits)
    return ",".join(reversed(out))


def _render_numeric(spec: _Numeric, d: Decimal) -> str:
    d = d * (Decimal(100) ** spec.percent) / (Decimal(1000) ** spec.scale)
    if spec.sci:
        if d == 0:
            exp = 0
        else:
            exp = d.adjusted()
            if spec.min_int > 1:
                exp -= spec.min_int - 1
        mant = d.scaleb(-exp)
        q = Decimal(1).scaleb(-spec.max_dec)
        mant = mant.quantize(q, rounding=ROUND_HALF_UP)
        if abs(mant) >= Decimal(10) ** max(1, spec.min_int):
            exp += 1
            mant = (d.scaleb(-exp)).quantize(q, rounding=ROUND_HALF_UP)
        m_txt = _fixed(mant, spec)
        sign = "-" if exp < 0 else ("+" if spec.sci_plus else "")
        return f"{spec.prefix}{m_txt}E{sign}{abs(exp):0{spec.exp_digits}d}{spec.suffix}"
    return f"{spec.prefix}{_fixed(d, spec)}{spec.suffix}"


def _fixed(d: Decimal, spec: _Numeric) -> str:
    q = Decimal(1).scaleb(-spec.max_dec)
    d = d.quantize(q, rounding=ROUND_HALF_UP)
    txt = f"{abs(d):f}"
    int_txt, _, dec_txt = txt.partition(".")
    if spec.max_dec > spec.min_dec and dec_txt:
        keep = len(dec_txt.rstrip("0"))
        dec_txt = dec_txt[:max(spec.min_dec, keep)]
    int_txt = int_txt.lstrip("0")
    if len(int_txt) < spec.min_int:
        int_txt = "0" * (spec.min_int - len(int_txt)) + int_txt
    if spec.group and int_txt:
        int_txt = _group(int_txt)
    body = int_txt + ("." + dec_txt if dec_txt else "")
    return ("-" if d < 0 else "") + body


def _excel_serial_to_datetime(d: Decimal) -> _dt.datetime | None:
    try:
        serial = float(d)
    except (InvalidOperation, ValueError):
        return None
    if not 0 <= serial < 2958466:
        return None
    if serial < 60:
        serial += 1  # Excel's fictitious 1900-02-29
    return _dt.datetime(1899, 12, 30) + _dt.timedelta(days=serial)


def _render_date(spec: _Date, value: Any) -> str:
    if isinstance(value, _dt.datetime):
        v = value
    elif isinstance(value, _dt.date):
        v = _dt.datetime(value.year, value.month, value.day)
    elif isinstance(value, _dt.time):
        v = _dt.datetime(1899, 12, 31, value.hour, value.minute, value.second, value.microsecond)
    else:
        return ""
    out = []
    for kind, t in spec.tokens:
        if kind == "lit":
            out.append(t); continue
        hour = v.hour % 12 or 12 if spec.ampm else v.hour
        out.append({
            "yyyy": f"{v.year:04d}", "yy": f"{v.year % 100:02d}",
            "mmmm": _MONTHS[v.month - 1], "mmm": _MONTHS[v.month - 1][:3], "mm": f"{v.month:02d}", "m": str(v.month),
            "dddd": _DAYS[v.weekday()], "ddd": _DAYS[v.weekday()][:3], "dd": f"{v.day:02d}", "d": str(v.day),
            "hh": f"{hour:02d}", "h": str(hour), "mmin": f"{v.minute:02d}", "min": str(v.minute),
            "ss": f"{v.second:02d}", "s": str(v.second),
            "am/pm": "AM" if v.hour < 12 else "PM", "a/p": "A" if v.hour < 12 else "P",
        }.get(t, f".{v.microsecond // 10 ** (6 - min(6, len(t) - 1)):0{len(t) - 1}d}" if t.startswith(".") else t))
    return "".join(out)


@lru_cache(maxsize=65536)
def _format_cached(code: str, value: Any) -> str | None:
    spec = compile_format(code)
    if spec is None:
        return None
    if spec == ("iso",):
        return None
    if isinstance(value, (_dt.date, _dt.time)):
        date_spec = next((s for s in spec if isinstance(s, _Date)), None)
        return _render_date(date_spec, value) if date_spec else None
    d = _to_decimal(value)
    if d is None:
        return None
    section = spec[0]
    negative_section = len(spec) >= 2 and spec[1] is not None
    if d < 0 and negative_section:
        section, d = spec[1], -d
    elif d == 0 and len(spec) >= 3 and spec[2] is not None:
        section = spec[2]
    if section is None:
        return general_number(d)
    if isinstance(section, _Literal):
        return section.text
    if isinstance(section, _Date):
        dtv = _excel_serial_to_datetime(d)
        return _render_date(section, dtv) if dtv is not None else None
    return _render_numeric(section, d)


def format_value(value: Any, code: str) -> str | None:
    """Formatted text for a typed value under a workbook number format, or None to keep the default text."""
    try:
        return _format_cached(code or "", value)
    except (TypeError, InvalidOperation, ValueError, OverflowError, IndexError):
        return None


def present(cell: Any) -> str:
    """Display text for a cell on presentation surfaces. Raw/typed values are never modified."""
    display = cell.display
    if cell.value_state not in ("value", "numeric_zero") or cell.kind == "error":
        return display
    value = cell.value
    if value is None or isinstance(value, (bool, str)):
        return display
    if cell.number_format:
        text = format_value(value, cell.number_format)
        if text is not None:
            return text
    if isinstance(value, (int, float, Decimal)):
        general = general_number(value, cell.raw_value)
        if general is not None:
            return general
    return display
