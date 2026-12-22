"""Bounded admission queue for desktop jobs. Call only from the GUI thread."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Group = Literal["interactive", "primary", "heavy"]

_PRIORITY: tuple[Group, ...] = ("interactive", "primary", "heavy")


@dataclass(frozen=True)
class _Job:
    jid: int
    lane: str
    group: Group


class Admission:
    """Holds at most one pending job per lane and one running job per group.

    A lane is occupied while its job is running, even across groups.
    """

    def __init__(self, lanes: Iterable[str]) -> None:
        self._lanes = frozenset(lanes)
        self._pending: dict[str, _Job] = {}  # by lane, in submission order
        self._running: dict[Group, _Job] = {}

    def submit(self, jid: int, lane: str, op: str) -> int | None:
        """Queue a job and return the pending id it replaces, if any.

        The new job joins the back of the queue. Unknown lanes and ids that
        are already pending or running raise ValueError.
        """
        if lane not in self._lanes:
            raise ValueError(f"unknown lane: {lane!r}")
        if any(
            job.jid == jid
            for jobs in (self._pending, self._running)
            for job in jobs.values()
        ):
            raise ValueError(f"job id already active: {jid}")

        displaced = self._pending.pop(lane, None)
        self._pending[lane] = _Job(jid, lane, self._group_for(lane, op))
        return None if displaced is None else displaced.jid

    def discard(self, jid: int) -> None:
        """Remove a cancelled or finished job. Unknown ids are ignored.

        Discarding a running job frees its lane and group immediately, so
        call this only after its work has actually stopped.
        """
        for lane, job in self._pending.items():
            if job.jid == jid:
                del self._pending[lane]
                return
        for group, job in self._running.items():
            if job.jid == jid:
                del self._running[group]
                return

    def admit(self) -> list[int]:
        """Start all eligible jobs and return their ids in priority order."""
        admitted: list[int] = []
        busy_lanes = {job.lane for job in self._running.values()}

        for group in _PRIORITY:
            if group in self._running:
                continue
            for lane, job in self._pending.items():
                if job.group == group and lane not in busy_lanes:
                    del self._pending[lane]
                    self._running[group] = job
                    busy_lanes.add(lane)
                    admitted.append(job.jid)
                    break

        return admitted

    @staticmethod
    def _group_for(lane: str, op: str) -> Group:
        if lane == "primary" or op == "resolve_input":
            return "primary"
        if op == "load_sheet_page":
            return "interactive"
        return "heavy"
