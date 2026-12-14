"""Unit and conformance-vector tests for UX T01 synthetic interface-v1 stub."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import unittest
import uuid

from tools.native_ux import v1_stub

CORE_VECTORS_PATH = Path(__file__).resolve().parents[1] / "native/vectors/v1.json"
CORE_SCHEMA_PATH = Path(__file__).resolve().parents[1] / "native/schema/vectors-v1.schema.json"
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


class _TestBudget:
    def __init__(self, fail_after: int | None = None) -> None:
        self.active: dict[int, tuple[str, int]] = {}
        self.released: list[int] = []
        self._seq = 0
        self._fail_after = fail_after

    def reserve(self, kind: str, amount: int) -> int:
        if self._fail_after is not None and amount > self._fail_after:
            raise RuntimeError("budget exceeded")
        self._seq += 1
        self.active[self._seq] = (kind, amount)
        return self._seq

    def release(self, token: object) -> None:
        if token in self.active:
            del self.active[token]
            self.released.append(int(token))


def _chunked(data: bytes, chunk_size: int = 17):
    for i in range(0, len(data), chunk_size):
        yield data[i : i + chunk_size]


def _wrap_worksheet(body_xml: str) -> bytes:
    return f'<worksheet xmlns="{_NS}">{body_xml}</worksheet>'.encode("utf-8")


def _wrap_workbook(extra_xml: str = "") -> bytes:
    return f'<workbook xmlns="{_NS}">{extra_xml}</workbook>'.encode("utf-8")


def _wrap_styles(inner_xml: str = "") -> bytes:
    return f'<styleSheet xmlns="{_NS}">{inner_xml}</styleSheet>'.encode("utf-8")


def _wrap_sst(inner_xml: str = "") -> bytes:
    return f'<sst xmlns="{_NS}">{inner_xml}</sst>'.encode("utf-8")


class StubContractTests(unittest.TestCase):
    def test_capabilities_skeleton_defaults(self) -> None:
        caps = v1_stub.capabilities()
        self.assertEqual(caps["api"], 1)
        self.assertEqual(caps["schema"], 1)
        self.assertEqual(caps["features"], ())
        self.assertIn("max_chunk_bytes", caps["limits"])

    def test_lifecycle_commit_read_lease_and_idempotent_close(self) -> None:
        parts = {
            "xl/workbook.xml": _wrap_workbook(),
            "xl/styles.xml": _wrap_styles(),
            "xl/sharedStrings.xml": _wrap_sst("<si><t>hello</t></si>"),
            "xl/worksheets/sheet1.xml": _wrap_worksheet(
                '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData>'
            ),
        }
        digest = hashlib.sha256(b"test-wb").digest()
        sid = str(uuid.uuid4())
        source = v1_stub.Source(
            session_id=sid,
            digest=digest,
            size=sum(len(v) for v in parts.values()),
            members={k: len(v) for k, v in parts.items()},
            provider=lambda p: _chunked(parts[p], 11),
        )
        policy = v1_stub.Policy(
            revision=1,
            permitted_sheets=("S1",),
            limits={},
            allow_visible_shared_strings=True,
        )
        budget = _TestBudget()
        cancel = threading.Event()
        sess = v1_stub.begin(source, policy, budget, cancel, features=("page",))

        req = v1_stub.Request(job_id="j1", generation=1, revision=0, batch_limit=100)
        cand = sess.scan("S1", _chunked(parts["xl/worksheets/sheet1.xml"], 13), req)
        self.assertEqual(cand.state, "permitted")
        self.assertEqual(cand.cells, 1)

        permit = v1_stub.Permit(
            candidate_id=cand.candidate_id,
            session_id=sid,
            digest=digest,
            policy_revision=1,
            scope=("S1",),
        )
        rev = sess.commit(cand, permit)
        self.assertEqual(rev, 1)

        # Single-use permit must reject reuse with STALE
        with self.assertRaises(v1_stub.NativeError) as ctx_stale:
            sess.commit(cand, permit)
        self.assertEqual(ctx_stale.exception.code, "STALE")

        lease = sess.read(1, "page", "S1", v1_stub.Request("j2", 1, 1, 10))
        self.assertEqual(lease.result.coverage, "exact")
        self.assertEqual(lease.result.data, ((1, 1, "text", "hello", None, None, "none"),))
        lease.release()
        lease.release()  # idempotent

        sess.close()
        sess.close()  # idempotent
        self.assertTrue(cancel.is_set())
        self.assertEqual(budget.active, {})

    def test_unsupported_operation_and_bad_revision_fail_closed(self) -> None:
        parts = {
            "xl/workbook.xml": _wrap_workbook(),
            "xl/worksheets/sheet1.xml": _wrap_worksheet("<sheetData/>"),
        }
        digest = hashlib.sha256(b"empty").digest()
        sid = str(uuid.uuid4())
        source = v1_stub.Source(sid, digest, 10, {k: len(v) for k, v in parts.items()}, lambda p: iter([parts[p]]))
        policy = v1_stub.Policy(1, ("S1",), {}, True)
        sess = v1_stub.begin(source, policy, _TestBudget(), threading.Event(), features=())
        cand = sess.scan("S1", iter([parts["xl/worksheets/sheet1.xml"]]), v1_stub.Request("j1", 1, 0, 10))
        rev = sess.commit(cand, v1_stub.Permit(cand.candidate_id, sid, digest, 1, ("S1",)))
        self.assertEqual(rev, 1)
        with self.assertRaises(v1_stub.NativeError) as ctx:
            sess.read(1, "page", "S1", v1_stub.Request("j2", 1, 1, 10))
        self.assertEqual(ctx.exception.code, "UNSUPPORTED")
        sess.close()

    def test_cancellation_mid_scan_and_chunk_limit(self) -> None:
        digest = hashlib.sha256(b"cancel").digest()
        sid = str(uuid.uuid4())
        source = v1_stub.Source(sid, digest, 10, {}, lambda p: iter([]))
        policy = v1_stub.Policy(1, ("S1",), {}, True)
        cancel = threading.Event()
        budget = _TestBudget()
        sess = v1_stub.begin(source, policy, budget, cancel, features=("page",))

        def _cancelling_chunks():
            yield b"<worksheet "
            cancel.set()
            yield b"/>"

        with self.assertRaises(v1_stub.NativeError) as ctx_cancel:
            sess.scan("S1", _cancelling_chunks(), v1_stub.Request("j1", 1, 0, 10))
        self.assertEqual(ctx_cancel.exception.code, "CANCELLED")

        cancel2 = threading.Event()
        sess2 = v1_stub.begin(source, policy, budget, cancel2, features=("page",))
        with self.assertRaises(v1_stub.NativeError) as ctx_limit:
            sess2.scan("S1", iter([b"x" * 65_537]), v1_stub.Request("j2", 1, 0, 10))
        self.assertEqual(ctx_limit.exception.code, "LIMIT")
        with self.assertRaises(v1_stub.NativeError) as ctx_pol:
            sess2.scan(
                "S1",
                iter([b'<!DOCTYPE foo><worksheet xmlns="' + _NS.encode() + b'"><sheetData/></worksheet>']),
                v1_stub.Request("j3", 1, 0, 10),
            )
        self.assertEqual(ctx_pol.exception.code, "POLICY")
        sess.close()
        sess2.close()

    def test_core_conformance_vectors_read_only(self) -> None:
        self.assertTrue(CORE_VECTORS_PATH.is_file(), f"Missing CORE vectors at {CORE_VECTORS_PATH}")
        self.assertTrue(CORE_SCHEMA_PATH.is_file(), f"Missing CORE schema at {CORE_SCHEMA_PATH}")
        schema = json.loads(CORE_SCHEMA_PATH.read_text(encoding="utf-8"))
        vectors = json.loads(CORE_VECTORS_PATH.read_text(encoding="utf-8"))
        # Minimal schema validation against schema/vectors-v1.schema.json
        for req_key in schema["required"]:
            self.assertIn(req_key, vectors)
        self.assertEqual(vectors["schema"], 1)
        self.assertIsInstance(vectors["cases"], list)

        for case in vectors["cases"]:
            with self.subTest(case=case["id"]):
                parts: dict[str, bytes] = {
                    "xl/workbook.xml": _wrap_workbook(case.get("workbook_extra", "")),
                    "xl/styles.xml": _wrap_styles(case.get("styles", "")),
                }
                if "shared_strings" in case:
                    parts["xl/sharedStrings.xml"] = _wrap_sst(case["shared_strings"])

                permitted = []
                for idx, sh in enumerate(case["sheets"], start=1):
                    part_name = f"xl/worksheets/sheet{idx}.xml"
                    parts[part_name] = _wrap_worksheet(sh["xml"])
                    if sh.get("state", "visible") == "visible":
                        permitted.append(sh["name"])

                digest = hashlib.sha256(case["id"].encode("utf-8")).digest()
                sid = str(uuid.uuid4())
                source = v1_stub.Source(
                    session_id=sid,
                    digest=digest,
                    size=sum(len(v) for v in parts.values()),
                    members={k: len(v) for k, v in parts.items()},
                    provider=lambda p, _parts=parts: _chunked(_parts[p], 19),
                )
                policy = v1_stub.Policy(
                    revision=1,
                    permitted_sheets=tuple(permitted),
                    limits=case.get("limits", {}),
                    allow_visible_shared_strings=True,
                )
                budget = _TestBudget()
                cancel = threading.Event()
                sess = v1_stub.begin(source, policy, budget, cancel, features=("page",))

                expect = case["expect"]
                if "error" in expect:
                    exp_code, exp_detail = expect["error"]
                    with self.assertRaises(v1_stub.NativeError) as ctx:
                        cands = []
                        for idx, sh in enumerate(case["sheets"], start=1):
                            part_name = f"xl/worksheets/sheet{idx}.xml"
                            cand = sess.scan(
                                sh["name"],
                                _chunked(parts[part_name], 19),
                                v1_stub.Request(f"scan-{sh['name']}", 1, 0, 100),
                            )
                            cands.append(cand)
                        all_scope = tuple(sh["name"] for sh in case["sheets"])
                        for cand in cands:
                            sess.commit(cand, v1_stub.Permit(cand.candidate_id, sid, digest, 1, all_scope))
                    self.assertEqual(ctx.exception.code, exp_code)
                    self.assertEqual(ctx.exception.detail, exp_detail)
                    sess.close()
                else:
                    all_scope = tuple(sh["name"] for sh in case["sheets"])
                    rev = None
                    for idx, sh in enumerate(case["sheets"], start=1):
                        part_name = f"xl/worksheets/sheet{idx}.xml"
                        cand = sess.scan(
                            sh["name"],
                            _chunked(parts[part_name], 19),
                            v1_stub.Request(f"scan-{sh['name']}", 1, 0, 100),
                        )
                        rev = sess.commit(cand, v1_stub.Permit(cand.candidate_id, sid, digest, 1, all_scope))
                    self.assertEqual(rev, 1)

                    for sname, s_exp in expect["sheets"].items():
                        if s_exp["state"] == "restricted":
                            with self.assertRaises(v1_stub.NativeError) as ctx_r:
                                sess.read(1, "page", sname, v1_stub.Request("r", 1, 1, 100))
                            self.assertEqual(ctx_r.exception.code, "POLICY")
                        else:
                            lease = sess.read(1, "page", sname, v1_stub.Request("r", 1, 1, 100))
                            try:
                                actual = [list(c) for c in lease.result.data]
                                self.assertEqual(actual, s_exp["cells"])
                            finally:
                                lease.release()
                    sess.close()


if __name__ == "__main__":
    unittest.main()
