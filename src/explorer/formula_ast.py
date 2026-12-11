"""Bounded Formula AST parser, expression classification, and deterministic EN/TR explainer."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from src.formulas import DYNAMIC, VOLATILE

_MAX_AST_TOKENS = 512
_MAX_AST_DEPTH = 32

_TOKEN_RE = re.compile(
    r"""
    (?P<SPACE>\s+)
    | (?P<STRING>"(?:[^"]|"")*")
    | (?P<ERROR>\#(?:REF!|N/A|VALUE!|DIV/0!|NAME\?|NUM!|NULL!|SPILL!|CALC!))
    | (?P<NUMBER>(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)
    | (?P<QREF>'(?:[^']|'')+'!(?:\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?|\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3}|\$?[1-9]\d{0,6}:\$?[1-9]\d{0,6}|[\w.]+))
    | (?P<EXTREF>(?:\[[^\]]+\])?(?:[\w.\\]+!)?\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?)
    | (?P<FULLCOL>(?:\[[^\]]+\])?(?:[\w.\\]+!)?\$?[A-Za-z]{1,3}:\$?[A-Za-z]{1,3})
    | (?P<FULLROW>(?:\[[^\]]+\])?(?:[\w.\\]+!)?\$?[1-9]\d{0,6}:\$?[1-9]\d{0,6})
    | (?P<STRUCT>[\w.]*\[(?:[^\[\]]|\[[^\]]*\])*\])
    | (?P<IDENT>(?:[\w.\\]+!)?[A-Za-z_\\][\w.]*)
    | (?P<OP><=|>=|<>|[+\-*/^&=<>%])
    | (?P<LPAREN>\()
    | (?P<RPAREN>\))
    | (?P<LBRACE>\{)
    | (?P<RBRACE>\})
    | (?P<SEP>[,;])
    | (?P<POST>[\#@])
    | (?P<UNKNOWN>.)
    """,
    re.VERBOSE,
)

_FN_CATEGORY_MAP = {
    "SUM": "aggregation", "AVERAGE": "aggregation", "COUNT": "aggregation", "COUNTA": "aggregation",
    "COUNTBLANK": "aggregation", "MIN": "aggregation", "MAX": "aggregation", "SUBTOTAL": "aggregation",
    "SUMIF": "conditional_agg", "SUMIFS": "conditional_agg", "COUNTIF": "conditional_agg",
    "COUNTIFS": "conditional_agg", "AVERAGEIF": "conditional_agg", "AVERAGEIFS": "conditional_agg",
    "SUMPRODUCT": "aggregation", "PRODUCT": "aggregation", "MEDIAN": "aggregation",
    "IF": "logical", "IFS": "logical", "AND": "logical", "OR": "logical", "NOT": "logical", "SWITCH": "logical",
    "IFERROR": "error_handling", "IFNA": "error_handling", "ISERROR": "error_handling", "ISNA": "error_handling",
    "VLOOKUP": "lookup", "HLOOKUP": "lookup", "XLOOKUP": "lookup", "INDEX": "lookup",
    "MATCH": "lookup", "XMATCH": "lookup", "LOOKUP": "lookup", "OFFSET": "lookup", "INDIRECT": "lookup",
    "GETPIVOTDATA": "lookup", "FILTER": "dynamic_array", "SORT": "dynamic_array", "UNIQUE": "dynamic_array",
    "LEFT": "text", "RIGHT": "text", "MID": "text", "LEN": "text", "TRIM": "text", "CONCAT": "text",
    "CONCATENATE": "text", "TEXTJOIN": "text", "TEXT": "text", "FIND": "text", "SEARCH": "text",
    "DATE": "date", "TODAY": "date", "NOW": "date", "YEAR": "date", "MONTH": "date", "DAY": "date",
    "EDATE": "date", "EOMONTH": "date", "DATEDIF": "date", "NETWORKDAYS": "date",
    "ROUND": "math", "ROUNDUP": "math", "ROUNDDOWN": "math", "ABS": "math", "INT": "math", "MOD": "math",
    "POWER": "math", "SQRT": "math", "SIGN": "math",
}


@dataclass(frozen=True, slots=True)
class ASTNode:
    """Immutable expression AST node for parsed Excel formulas."""

    kind: str  # call | binop | unary | ref | number | string | boolean | error | array | unknown
    value: str
    children: tuple[ASTNode, ...] = ()


@dataclass(frozen=True, slots=True)
class FormulaASTResult:
    """Structured parse output with complexity, anchor profile, and error/wide-range flags."""

    formula: str
    root: ASTNode | None
    parse_status: str  # complete | partial | unresolved
    depth: int
    node_count: int
    ref_anchor_profile: str  # none | all_relative | all_absolute | mixed_anchor
    function_categories: tuple[str, ...]
    has_error_handling: bool
    has_wide_range: bool
    has_volatile: bool
    has_dynamic: bool
    redundant_subexpr_count: int
    status_note: str = ""


@dataclass(frozen=True, slots=True)
class FormulaExplanation:
    """Concise deterministic syntactic explanation without business-meaning fabrication."""

    summary: str
    disclaimer: str
    is_partial: bool = False


def _classify_anchor(ref_tok: str) -> tuple[bool, bool]:
    """Return (has_relative_coord, has_absolute_coord)."""
    body = ref_tok.split("!", 1)[-1]
    has_abs = "$" in body
    parts = body.split(":")
    has_rel = any(not p.startswith("$") or not re.search(r"\$\d+", p) for p in parts if re.search(r"[A-Za-z]+\d+", p))
    return has_rel, has_abs


def _is_wide_range(ref_tok: str) -> bool:
    body = ref_tok.split("!", 1)[-1].replace("$", "")
    if ":" not in body:
        return False
    left, right = body.split(":", 1)
    if left.isalpha() and right.isalpha():
        return True
    if left.isdigit() and right.isdigit():
        return True
    m1 = re.fullmatch(r"[A-Za-z]{1,3}(\d+)", left)
    m2 = re.fullmatch(r"[A-Za-z]{1,3}(\d+)", right)
    if m1 and m2 and abs(int(m2.group(1)) - int(m1.group(1))) >= 50_000:
        return True
    return False


def parse_formula_ast(formula: str) -> FormulaASTResult:
    """Parse a static Excel formula into a bounded AST without executing it."""
    raw = (formula or "").strip()
    if not raw:
        return FormulaASTResult(
            formula="",
            root=None,
            parse_status="unresolved",
            depth=0,
            node_count=0,
            ref_anchor_profile="none",
            function_categories=(),
            has_error_handling=False,
            has_wide_range=False,
            has_volatile=False,
            has_dynamic=False,
            redundant_subexpr_count=0,
            status_note="Empty formula.",
        )
    expr = raw[1:] if raw.startswith("=") else raw
    if len(expr) > 4096:
        return FormulaASTResult(
            formula=raw,
            root=None,
            parse_status="unresolved",
            depth=0,
            node_count=0,
            ref_anchor_profile="none",
            function_categories=(),
            has_error_handling=False,
            has_wide_range=False,
            has_volatile=False,
            has_dynamic=False,
            redundant_subexpr_count=0,
            status_note="Formula exceeds AST length cap (4096 chars).",
        )

    tokens: list[tuple[str, str]] = []
    for m in _TOKEN_RE.finditer(expr):
        kind = m.lastgroup or "UNKNOWN"
        if kind == "SPACE":
            continue
        tokens.append((kind, m.group()))
        if len(tokens) > _MAX_AST_TOKENS:
            return FormulaASTResult(
                formula=raw,
                root=None,
                parse_status="partial",
                depth=0,
                node_count=0,
                ref_anchor_profile="none",
                function_categories=(),
                has_error_handling=False,
                has_wide_range=False,
                has_volatile=False,
                has_dynamic=False,
                redundant_subexpr_count=0,
                status_note="Formula exceeds token budget; partial static view only.",
            )

    if any(k == "UNKNOWN" for k, _ in tokens):
        return FormulaASTResult(
            formula=raw,
            root=None,
            parse_status="partial",
            depth=0,
            node_count=0,
            ref_anchor_profile="none",
            function_categories=(),
            has_error_handling=False,
            has_wide_range=False,
            has_volatile=False,
            has_dynamic=False,
            redundant_subexpr_count=0,
            status_note="Contains unsupported tokens; AST incomplete.",
        )

    pos = 0
    n = len(tokens)
    partial_flag = False
    node_count = 0
    max_depth_seen = 0
    has_rel = False
    has_abs = False
    has_wide = False
    fn_cats: set[str] = set()
    has_err_handle = False
    has_vol = False
    has_dyn = False
    call_sigs: dict[str, int] = {}

    def peek(offset: int = 0) -> tuple[str, str] | None:
        i = pos + offset
        return tokens[i] if 0 <= i < n else None

    def consume() -> tuple[str, str]:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        return tok

    def make_node(kind: str, val: str, children: tuple[ASTNode, ...] = ()) -> ASTNode:
        nonlocal node_count
        node_count += 1
        return ASTNode(kind=kind, value=val, children=children)

    def parse_cmp(depth: int) -> ASTNode:
        node = parse_concat(depth)
        while (t := peek()) is not None and t[0] == "OP" and t[1] in ("=", "<>", "<", "<=", ">", ">="):
            op = consume()[1]
            rhs = parse_concat(depth)
            node = make_node("binop", op, (node, rhs))
        return node

    def parse_concat(depth: int) -> ASTNode:
        node = parse_add(depth)
        while (t := peek()) is not None and t[0] == "OP" and t[1] == "&":
            op = consume()[1]
            rhs = parse_add(depth)
            node = make_node("binop", op, (node, rhs))
        return node

    def parse_add(depth: int) -> ASTNode:
        node = parse_mul(depth)
        while (t := peek()) is not None and t[0] == "OP" and t[1] in ("+", "-"):
            op = consume()[1]
            rhs = parse_mul(depth)
            node = make_node("binop", op, (node, rhs))
        return node

    def parse_mul(depth: int) -> ASTNode:
        node = parse_pow(depth)
        while (t := peek()) is not None and t[0] == "OP" and t[1] in ("*", "/"):
            op = consume()[1]
            rhs = parse_pow(depth)
            node = make_node("binop", op, (node, rhs))
        return node

    def parse_pow(depth: int) -> ASTNode:
        node = parse_unary(depth)
        while (t := peek()) is not None and t[0] == "OP" and t[1] == "^":
            op = consume()[1]
            rhs = parse_unary(depth)
            node = make_node("binop", op, (node, rhs))
        return node

    def parse_unary(depth: int) -> ASTNode:
        t = peek()
        if t is not None and t[0] == "OP" and t[1] in ("+", "-"):
            op = consume()[1]
            return make_node("unary", op, (parse_unary(depth),))
        node = parse_primary(depth)
        while (pt := peek()) is not None and (
            (pt[0] == "OP" and pt[1] == "%") or pt[0] == "POST"
        ):
            sym = consume()[1]
            node = make_node("unary", f"post:{sym}", (node,))
        return node

    def parse_primary(depth: int) -> ASTNode:
        nonlocal partial_flag, max_depth_seen, has_rel, has_abs, has_wide, has_err_handle, has_vol, has_dyn
        max_depth_seen = max(max_depth_seen, depth)
        if depth > _MAX_AST_DEPTH:
            partial_flag = True
            return make_node("unknown", "...")

        t = peek()
        if t is None:
            partial_flag = True
            return make_node("unknown", "<eof>")

        kind, val = t
        if kind == "LPAREN":
            consume()
            inner = parse_cmp(depth + 1)
            if peek() and peek()[0] == "RPAREN":
                consume()
            else:
                partial_flag = True
            return inner

        if kind == "LBRACE":
            consume()
            items: list[ASTNode] = []
            while (nt := peek()) is not None and nt[0] != "RBRACE":
                if nt[0] == "SEP":
                    consume()
                    continue
                items.append(parse_cmp(depth + 1))
                if len(items) >= 64:
                    break
            if peek() and peek()[0] == "RBRACE":
                consume()
            else:
                partial_flag = True
            return make_node("array", "{}", tuple(items))

        if kind == "IDENT" and peek(1) is not None and peek(1)[0] == "LPAREN":
            fn_raw = consume()[1]
            fn_name = fn_raw.upper().removeprefix("_XLFN.").removeprefix("_XLWS.")
            consume()  # (
            args: list[ASTNode] = []
            while (nt := peek()) is not None and nt[0] != "RPAREN":
                args.append(parse_cmp(depth + 1))
                if peek() and peek()[0] == "SEP":
                    consume()
                else:
                    break
            if peek() and peek()[0] == "RPAREN":
                consume()
            else:
                partial_flag = True
            cat = _FN_CATEGORY_MAP.get(fn_name, "other")
            fn_cats.add(cat)
            if cat == "error_handling":
                has_err_handle = True
            if fn_name in VOLATILE:
                has_vol = True
            if fn_name in DYNAMIC:
                has_dyn = True
            node = make_node("call", fn_name, tuple(args))
            sig = f"{fn_name}({','.join(c.value for c in node.children)})"
            call_sigs[sig] = call_sigs.get(sig, 0) + 1
            return node

        consume()
        if kind == "NUMBER":
            return make_node("number", val)
        if kind == "STRING":
            return make_node("string", val)
        if kind == "ERROR":
            return make_node("error", val)
        if kind == "IDENT" and val.upper() in ("TRUE", "FALSE"):
            return make_node("boolean", val.upper())
        if kind in ("QREF", "EXTREF", "FULLCOL", "FULLROW", "STRUCT", "IDENT"):
            r_rel, r_abs = _classify_anchor(val)
            has_rel = has_rel or r_rel
            has_abs = has_abs or r_abs
            if kind in ("FULLCOL", "FULLROW", "EXTREF", "QREF") and _is_wide_range(val):
                has_wide = True
            return make_node("ref", val)

        partial_flag = True
        return make_node("unknown", val)

    root = parse_cmp(1)
    if pos < n:
        partial_flag = True

    anchor_profile = (
        "mixed_anchor" if (has_rel and has_abs)
        else "all_absolute" if has_abs
        else "all_relative" if has_rel
        else "none"
    )
    redundant_cnt = sum(cnt - 1 for cnt in call_sigs.values() if cnt > 1)
    status = "partial" if partial_flag else "complete"
    note = "Incomplete or complex syntax; AST is partial." if partial_flag else ""
    return FormulaASTResult(
        formula=raw,
        root=root,
        parse_status=status,
        depth=max_depth_seen,
        node_count=node_count,
        ref_anchor_profile=anchor_profile,
        function_categories=tuple(sorted(fn_cats)),
        has_error_handling=has_err_handle,
        has_wide_range=has_wide,
        has_volatile=has_vol,
        has_dynamic=has_dyn,
        redundant_subexpr_count=redundant_cnt,
        status_note=note,
    )


def format_ast_tree(node: ASTNode | None, indent: int = 0, max_lines: int = 80) -> list[str]:
    """Render an ASTNode into readable indented text lines for the contextual Inspector."""
    if node is None:
        return ["(AST unavailable)"]
    lines: list[str] = []

    def _walk(cur: ASTNode, lvl: int) -> None:
        if len(lines) >= max_lines:
            return
        pad = "  " * lvl
        lines.append(f"{pad}- [{cur.kind}] {cur.value}")
        for ch in cur.children:
            _walk(ch, lvl + 1)

    _walk(node, indent)
    return lines


def _describe_node(node: ASTNode, lang: str) -> str:
    tr_mode = lang == "tr"
    k = node.kind
    v = node.value
    ch = node.children

    if k in ("number", "ref", "boolean", "error"):
        if k == "number" and v == "0":
            return "0"
        return v
    if k == "string":
        return v
    if k == "unary":
        if v.startswith("post:") and ch:
            sym = v[5:]
            return f"{_describe_node(ch[0], lang)}{sym}"
        if ch:
            return f"{v}{_describe_node(ch[0], lang)}"
        return v

    if k == "binop" and len(ch) == 2:
        lhs = _describe_node(ch[0], lang)
        rhs = _describe_node(ch[1], lang)
        if v == ">" and rhs == "0":
            return f"{lhs} pozitifse" if tr_mode else f"{lhs} is positive"
        if v == "<" and rhs == "0":
            return f"{lhs} negatifse" if tr_mode else f"{lhs} is negative"
        if v == "=":
            return f"{lhs}, {rhs} değerine eşitse" if tr_mode else f"{lhs} equals {rhs}"
        if v == "<>":
            return f"{lhs}, {rhs} değerinden farklıysa" if tr_mode else f"{lhs} is not equal to {rhs}"
        if v == ">":
            return f"{lhs} > {rhs}"
        if v == "<":
            return f"{lhs} < {rhs}"
        if v == ">=":
            return f"{lhs} >= {rhs}"
        if v == "<=":
            return f"{lhs} <= {rhs}"
        op_words = {
            "+": ("+" if tr_mode else "plus"),
            "-": ("-" if tr_mode else "minus"),
            "*": ("×" if tr_mode else "multiplied by"),
            "/": ("÷" if tr_mode else "divided by"),
            "&": ("ile birleştirilmiş" if tr_mode else "concatenated with"),
            "^": ("üssü" if tr_mode else "to the power of"),
        }
        return f"{lhs} {op_words.get(v, v)} {rhs}"

    if k == "call":
        args = [_describe_node(c, lang) for c in ch]
        if v == "IF" and len(args) >= 2:
            cond = args[0]
            yes = args[1]
            no = args[2] if len(args) >= 3 else ("FALSE" if not tr_mode else "YANLIŞ")
            if tr_mode:
                return f"{cond} koşulu sağlanırsa {yes}; aksi halde {no} sonucunu döndürür"
            return f"If {cond}, return {yes}; otherwise return {no}"
        if v in ("IFERROR", "IFNA") and len(args) >= 2:
            if tr_mode:
                return f"{args[0]} değerini hesaplar; hata varsa {args[1]} döndürür"
            return f"Evaluate {args[0]}; if an error occurs, return {args[1]}"
        if v == "SUM" and args:
            rng = ", ".join(args)
            return f"{rng} toplamı" if tr_mode else f"the sum of {rng}"
        if v == "AVERAGE" and args:
            rng = ", ".join(args)
            return f"{rng} ortalaması" if tr_mode else f"the average of {rng}"
        if v in ("COUNT", "COUNTA") and args:
            rng = ", ".join(args)
            return f"{rng} içindeki dolu/sayısal hücre sayısı" if tr_mode else f"the count of entries in {rng}"
        if v == "COUNTBLANK" and args:
            return f"{args[0]} içindeki boş hücre sayısı" if tr_mode else f"the count of blank cells in {args[0]}"
        if v == "MIN" and args:
            return f"{', '.join(args)} en küçük değeri" if tr_mode else f"the minimum of {', '.join(args)}"
        if v == "MAX" and args:
            return f"{', '.join(args)} en büyük değeri" if tr_mode else f"the maximum of {', '.join(args)}"
        if v in ("SUMIF", "COUNTIF", "AVERAGEIF") and len(args) >= 2:
            verb = {"SUMIF": ("toplar", "sum"), "COUNTIF": ("sayar", "count"), "AVERAGEIF": ("ortalamasını alır", "average")}[v]
            if tr_mode:
                return f"{args[0]} aralığında {args[1]} koşuluna uyanları {verb[0]}"
            return f"{verb[1]} values in {args[0]} matching {args[1]}"
        if v in ("SUMIFS", "COUNTIFS", "AVERAGEIFS") and args:
            return (
                f"çoklu koşula göre {v} hesaplaması ({', '.join(args[:3])})"
                if tr_mode
                else f"multi-criteria {v} over {', '.join(args[:3])}"
            )
        if v in ("VLOOKUP", "HLOOKUP") and len(args) >= 3:
            if tr_mode:
                return f"{args[1]} içinde {args[0]} değerini arayıp {args[2]}. sütunu/satırı getirir"
            return f"look up {args[0]} in {args[1]} and return index {args[2]}"
        if v == "XLOOKUP" and len(args) >= 3:
            if tr_mode:
                return f"{args[1]} içinde {args[0]} değerini arayıp {args[2]} sonucunu getirir"
            return f"look up {args[0]} in {args[1]} and return from {args[2]}"
        if v == "INDEX" and len(args) >= 2:
            if tr_mode:
                return f"{args[0]} aralığından {args[1]} konumundaki değeri alır"
            return f"retrieve value from {args[0]} at position {', '.join(args[1:])}"
        if v == "MATCH" and len(args) >= 2:
            if tr_mode:
                return f"{args[1]} içinde {args[0]} konumunu bulur"
            return f"find position of {args[0]} in {args[1]}"
        if v == "AND" and args:
            return (" ve ".join(args) + " tümü doğruysa") if tr_mode else ("all of (" + ", ".join(args) + ") are true")
        if v == "OR" and args:
            return (" veya ".join(args) + " en az biri doğruysa") if tr_mode else ("any of (" + ", ".join(args) + ") is true")
        if v == "NOT" and args:
            return f"{args[0]} doğru değilse" if tr_mode else f"not ({args[0]})"
        if v == "ROUND" and len(args) >= 2:
            return f"{args[0]} değerini {args[1]} basamağa yuvarlar" if tr_mode else f"round {args[0]} to {args[1]} decimal(s)"
        if v == "SUBTOTAL" and len(args) >= 2:
            return f"{', '.join(args[1:])} alt toplamı (kod {args[0]})" if tr_mode else f"subtotal (code {args[0]}) of {', '.join(args[1:])}"
        if v == "SUMPRODUCT" and args:
            return f"{', '.join(args)} çarpım toplamı" if tr_mode else f"sum of products of {', '.join(args)}"
        if v == "GETPIVOTDATA" and args:
            return f"Pivot tablodan statik veri okuma ({args[0]})" if tr_mode else f"read static value from PivotTable ({args[0]})"
        return f"{v}({', '.join(args)})"

    return v


def explain_formula(ast_res: FormulaASTResult, lang: str = "en") -> FormulaExplanation:
    """Generate a deterministic, localized syntactic explanation from a parsed FormulaASTResult."""
    tr_mode = lang == "tr"
    disclaimer = (
        "Statik sözdizimsel açıklama (yalnızca formül yapısından türetilmiştir; formül yeniden hesaplanmaz ve iş anlamı varsayılmaz)."
        if tr_mode
        else "Deterministic syntactic explanation derived solely from formula syntax (never recalculated; does not infer business meaning)."
    )
    if ast_res.root is None or ast_res.parse_status == "unresolved":
        msg = (
            "Formül tam ayrıştırılamadı; desteklenmeyen veya sınır dışı ifade içeriyor."
            if tr_mode
            else "Formula could not be completely parsed; syntax is unsupported or exceeds parse limits."
        )
        return FormulaExplanation(summary=msg, disclaimer=disclaimer, is_partial=True)

    desc = _describe_node(ast_res.root, lang)
    if desc and not desc.endswith("."):
        desc = desc[0].upper() + desc[1:] + "."
    if ast_res.parse_status == "partial":
        prefix = "[Kısmi ayrıştırma] " if tr_mode else "[Partial parse] "
        return FormulaExplanation(summary=prefix + desc, disclaimer=disclaimer, is_partial=True)
    return FormulaExplanation(summary=desc, disclaimer=disclaimer, is_partial=False)
