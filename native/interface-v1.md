# excellens_native interface v1

Revision 4 for local development engine 4.0.0.dev4. API and schema remain 1.
The UX adapter requires the matching build ID and all required features before selecting native ingestion.

## Identity

Distribution `excellens-native`, import `excellens_native`, CPython 3.13 (not free-threaded), Windows x64.
`capabilities()` returns `api=1`, `schema=1`, `engine_version`, `build_id` (hash of the build inputs),
`xml_engine`, `features`, `limits`.

`features`: `scan commit page observations formulas lineage dependencies structure regions styled_page fused_metadata discovery projection formula_page aggregate`.
`order`, `relations` and `objects` are **not** implemented; they raise `UNSUPPORTED`. Use PA01 for them,
feeding it from `page` or `observations` so no worksheet is parsed again.

## Records

Every record may be an attribute object (dataclass, NamedTuple) or a mapping.

| Record | Fields |
| --- | --- |
| `source` | `session_id: str`, `digest: bytes(32)`, `provider(part) -> Iterator[bytes]` (`size`, `members` are unused) |
| `policy` | `revision`, `permitted_sheets`, `limits`, `allow_visible_shared_strings`, **`sheet_names`**, **`styles`**, **`shared_strings_part`** |
| `request` | `job_id`, `generation`, `revision`, `batch_limit` (1 to 10000), `cursor: bytes \| None` |
| `permit` | `candidate_id`, `session_id`, `digest`, `policy_revision`, `scope` (must contain the sheet id) |

New since revision 1, all required:

- `sheet_names`: `{sheet_id: name}` for the **whole inventory**. Ids not in `permitted_sheets` are restricted.
- `styles`: `tuple(reader.styles)`, the number kind per `cellXfs` index. Empty if the workbook has none.
- `shared_strings_part`: the part name from the workbook relationships, or `None`. Also `None` when the
  workbook is protected.

`limits` needs `xml_depth xml_nodes xml_names record_nodes record_chars cells strings_bytes`, so
`dataclasses.asdict(Limits)` works. The adapter supplies `regions` for the worksheet table limit. Optional `max_scans` (default `min(8, processors)`).

**Node budget:** the engine counts only the parts it parses. Pass `xml_nodes` reduced by what Python already
consumed (`package.nodes`), otherwise the combined budget is larger than PA01's. `read_bytes` stays
enforced by the provider's `BoundedReader`. After publication add `Session.nodes()` to the
package counter once. This includes the complete shared-string stream.

## Ownership and budget

Chunks are `bytes`, 1 to 65536 each, copied before the next is pulled; EOF is iterator exhaustion.
`budget.reserve("memory", 256 KiB) -> token` is called before staging grows, `reserve("workers", n)` around
scans and index sorting; `release(token)` once per token. A refused reservation is `LIMIT`. Expat's internal
buffers are not reserved. Nothing spills to disk.

## Lifecycle

1. `begin(source, policy, budget, cancel) -> Session`.
2. For each permitted sheet: `scan(sheet_id, chunks, request) -> Candidate`, then
   `commit(candidate, permit) -> int | None`.
3. The `commit` that completes the inventory pulls shared strings through `provider`, builds the indexes,
   publishes atomically and returns the revision. Earlier commits return `None`. With no permitted sheet, call
   `publish()`.
4. `read(revision, operation, scope, request) -> Lease`; `lease.result`, `lease.release()`.
5. `close()` never sets the caller cancellation event. Use `invalidate()` on source mutation; `close()` always. The adapter re-verifies the digest before using the
   revision and before export.

`Candidate`: `candidate_id sheet_id state rows cells nodes hidden_rows hidden_columns merges shared_refs
warnings dimension widths tables rules max_row max_col populated`. The counts and bounds reflect the visible
store after late restrictions. Tables are relationship IDs. Rule items hold the local tag, sqref and type.
Widths are layout metadata. Hidden cells are excluded. The caller defers loading scoped defined names until
all sheet protection decisions are final. Mixed strict and transitional spreadsheet namespaces in one part
are rejected to prevent ambiguous scope. `state` is `permitted` or `restricted` (protection found anywhere in the part).

**Concurrency:** `scan` may run for different sheets from different threads, up to `max_scans`; more is
`LIMIT` (`scan_limit`, which does not poison the session). Parsing and indexing release the GIL, so this is the parallelism. The provider must be thread-safe
across sheets: one `Package` per worker, or a lock around it, and its counters are not atomic.

**Failure:** any error inside `scan`, or while the final commit builds, drops all data and poisons the session
(fail closed). `STALE` from a bad permit or request does not. `cancel.is_set()` is polled before every chunk,
every 4096 analyzed or returned cells, and between sheets while indexing.

## Cells

`(row, col, kind, value, lexeme, formula, cache, shared)`, 1-based physical coordinates, row-major.

| `kind` | `value` | Adapter action |
| --- | --- | --- |
| `number percent currency identifier_format unknown` | source lexeme | `Decimal(value)` |
| `date_serial` (date style) | source lexeme | `decode_date_serial(date1904, Decimal(value))`, giving `date`, `date_serial` or `date_fictitious` |
| `iso_date` (`t="d"`) | source text | `datetime.fromisoformat`, else `unsupported` |
| `boolean` | bool | |
| `text`, `error` | str | |
| `blank`, `unavailable`, `unsupported` | None | |

`lexeme`: `<v>` text of numeric cells. `formula`: None, or the text (empty for a shared child). `cache`:
`none`, `cached`, `missing`. `shared`: None, or `(t, si, ref, anchor)` with `anchor` None or
`(text, row, col, covered_by_ref)`.

## Operations

| `operation` | `scope` | `data` |
| --- | --- | --- |
| `observations` | `S001` | cells |
| `styled_page` | `S001!501:1000` | same as page with a ninth field, explicit style ID or None |
| `page` | `S001!501:1000` (rows, inclusive) | cells of those rows, found by binary search |
| `structure` | `S001` | dict: counts, observed bounds, hidden, merges, per-column type histogram, function counts, unresolved reason counts, restricted and missing-sheet reference counts |
| `regions` | `S001` | `{"pa01_window": blocks, "all": blocks}`, block = `(first_row, first_col, last_row, last_col, rows)` |
| `formulas` | `S001` or `S001?unresolved` | `(row, col, text, (shift_r, shift_c), (origin_row, origin_col), reasons)` |
| `lineage` | `S001!B7` | `{"precedents": refs, "dependents": [(sheet_id, row, col)]}`; precedents on the first page only |
| `dependencies` | `*` | `(precedent_sheet_id, formula_sheet_id, reference_count)` |

Precedent ref: `(status, sheet_id, first_row, first_col, last_row, last_col, qualifier)` with status
`resolved`, `restricted` (sheet id only) or `missing_sheet`.

A result has `job_id generation revision scope coverage inspected eligible truncation warnings data
next_cursor`. Follow `next_cursor` until None; `truncation="batch_limit"` means more remains, never that data
was dropped. A restricted sheet gives `coverage="none"`.

## Dependency semantics

Cell, range, full-column and full-row references are resolved natively, including shared-formula shifting,
with the lexical rules of `src/formulas.py::shape` and `str.casefold` sheet matching. Full-span references are
not shifted, as in PA01. There is no 40,000-entry index cap and no 4096 shared-anchor cap.

**Not resolved natively:** defined names, structured references, `INDIRECT`/`OFFSET` and other dynamic
functions, spills, 3-D and external references. Each such formula is flagged. While any formula could hide a
dependent, `lineage` and `dependencies` report `coverage="partial"` with `unresolved_formulas`. UX must run
`analyze_formula_cell` over `formulas` `?unresolved` and merge before calling reverse lineage complete.

## Regions

The grouping rule of `_detect_contiguous_blocks`. `pa01_window` uses the first 5000 populated rows as PA01
does; `all` has no window. The adapter still drops blocks covered by Excel tables, applies PA01's 12-block
cap, and derives header names.

## Errors

`NativeError(code, stage, detail)`; `detail` is a fixed identifier.

| code | details |
| --- | --- |
| `POLICY` | `xml_forbidden` |
| `INVALID` | `xml_invalid xml_root row_order cell_order` |
| `LIMIT` | `xml_limit xml_record_limit cell_budget shared_string_budget chunk_limit batch_limit memory_reservation worker_reservation scan_limit` |
| `CHANGED` | `source_changed` |
| `CANCELLED` | `cancelled` |
| `STALE` | `stale` |
| `UNSUPPORTED` | `operation scope` |
| `INTERNAL` | anything else, including a caught panic |

Exceptions raised by the provider propagate unchanged. Unlike PA01, encodings Expat does not handle natively
(anything beyond UTF-8, UTF-16, ISO-8859-1, ASCII) are `xml_invalid`.

## Conformance vectors

`vectors/v1.json` states adapter-level values: apply the conversions above before comparing. The full vector campaign remains pending.

## Integrated access

The adapter submits up to two concurrent scans. It locks ZIP access, keeps XML parsing outside that lock
and commits in inventory order after the workers finish. Only publication may pull the shared string table.
Staging reservations shrink to the retained footprint after indexing. Native rows use at most 1024 cells
per batch, with an additional text budget that can end a batch earlier. A single larger value requires
a reservation. Consume the cursor until None and release each lease, including on early exit.
The native store remains open until workbook disposal. It contains no Python row dictionary.
No spill is enabled. Accounting estimates tracked data and does not cap process RSS.

## Revision 4 reads

Discovery takes a sheet alias and a mapping with tile steps, style IDs, an exact conversion callback and
progress callback. The leased result contains sheet and column summaries, row spans, region counts, value
states and sparse tile aggregates. Projection takes alias!row:row!col:col. Consume the entire cursor chain
even if an interval yields zero cells. Formula pages take the alias and return styled rows with one-based
populated ordinals and an optional direct shape. For reverse candidates add ?target_alias!A1:populated_limit.
Only proven local point misses are excluded. The caller resolves remaining candidates.
Aggregate takes an accessible alias, resolved record groups, region bounds, their byte estimate and index
caps. It returns the inspector, point and range indexes, truncation flag and region edges. Exact delivery
of a batch does not certify complete semantic lineage.

## Fallback

Only a missing, disabled, incompatible or unsupported native path may select PA01, before work begins and
under the same checks. Any error raised after work begins fails closed.
