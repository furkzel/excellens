"""Type stub for interface v1 revision 4. See interface-v1.md. Records may be objects or mappings."""
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Literal, NamedTuple, Protocol

ErrorCode = Literal["UNSUPPORTED", "POLICY", "INVALID", "LIMIT", "CHANGED", "CANCELLED", "STALE", "INTERNAL"]
Operation = Literal["aggregate", "formula_page", "projection", "discovery", "styled_page", "page", "observations", "formulas", "lineage", "dependencies", "structure", "regions"]

class NativeError(Exception):
    code: ErrorCode
    stage: str
    detail: str

class Cancel(Protocol):
    def is_set(self) -> bool: ...
    def set(self) -> None: ...

class Budget(Protocol):
    def reserve(self, kind: Literal["memory", "workers"], amount: int) -> object: ...
    def release(self, token: object) -> None: ...

class Source(NamedTuple):
    session_id: str
    digest: bytes
    size: int
    members: Mapping[str, int]
    provider: Callable[[str], Iterator[bytes]]

class Policy(NamedTuple):
    revision: int
    permitted_sheets: tuple[str, ...]
    limits: Mapping[str, int]
    allow_visible_shared_strings: bool
    sheet_names: Mapping[str, str]
    styles: tuple[str, ...]
    shared_strings_part: str | None

class Request(NamedTuple):
    job_id: str
    generation: int
    revision: int
    batch_limit: int
    cursor: bytes | None

class Candidate:
    candidate_id: str
    sheet_id: str
    state: Literal["permitted", "restricted"]
    rows: int
    cells: int
    nodes: int
    hidden_rows: bool
    hidden_columns: tuple[tuple[int, int], ...]
    merges: tuple[tuple[int, int, int, int], ...]
    dimension: str | None
    tables: list[str]
    widths: dict[int, float]
    rules: list[tuple[str,str,str]]
    max_row: int
    max_col: int
    populated: int
    shared_refs: int
    warnings: tuple[str, ...]

class Permit(NamedTuple):
    candidate_id: str
    session_id: str
    digest: bytes
    policy_revision: int
    scope: tuple[str, ...]

class Result:
    job_id: str
    generation: int
    revision: int
    scope: str
    coverage: Literal["none", "partial", "exact"]
    inspected: int
    eligible: int | None
    truncation: str | None
    warnings: tuple[str, ...]
    data: Any
    next_cursor: bytes | None

class Lease:
    result: Result
    def release(self) -> None: ...

class Session:
    def scan(self, sheet_id: str, chunks: Iterator[bytes], request: Request | Mapping[str, Any]) -> Candidate:
        """Parse one permitted sheet privately. Safe to call for different sheets from different threads."""
    def commit(self, candidate: Candidate, permit: Permit) -> int | None:
        """Return the published revision once the whole inventory is committed, else None."""
    def publish(self) -> int | None:
        """Only for an inventory with no permitted sheet."""
    def read(self, revision: int, operation: Operation, scope: str, request: Request | Mapping[str, Any]) -> Lease: ...
    def nodes(self) -> int: ...
    def invalidate(self) -> None: ...
    def close(self) -> None: ...

def capabilities() -> Mapping[str, Any]: ...
def begin(source: Source, policy: Policy, budget: Budget, cancel: Cancel) -> Session: ...
