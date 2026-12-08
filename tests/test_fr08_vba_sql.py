"""FR08 optional SQLGlot parsing and pure-Python MS-CFB/MS-OVBA VBA tests."""
import struct
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch

from check_environment import installed
from examples.generate_samples import SQL_SECRET, VBA_SECRET, write_sample
from src.analyzer import analyze, vba_static_targets
from src.models import Limits, Policy
from src.security import AuditError
from src.vba_reader import ENDOFCHAIN, FREESECT, NOSTREAM, OLE_MAGIC, decompress_vba, extract_vba_modules


def compress_vba_rle(raw):
    """Genuine MS-OVBA Section 2.4.1.3 RLE compressor for deterministic binary fixtures."""
    out = bytearray(b"\x01")
    pos = 0
    while pos < len(raw):
        chunk = raw[pos:pos + 4096]
        pos += len(chunk)
        cbuf = bytearray()
        cpos = 0
        while cpos < len(chunk):
            flag_pos = len(cbuf)
            cbuf.append(0)
            flags = 0
            for bit in range(8):
                if cpos >= len(chunk):
                    break
                best_len = 0
                best_off = 0
                if cpos > 0:
                    bit_count = max(4, (cpos - 1).bit_length())
                    max_len = min((0xFFFF >> bit_count) + 3, len(chunk) - cpos)
                    max_off = min(1 << bit_count, cpos)
                    for off in range(1, max_off + 1):
                        matched = 0
                        while matched < max_len and chunk[cpos + matched] == chunk[cpos - off + (matched % off)]:
                            matched += 1
                        if matched >= 3 and matched > best_len:
                            best_len = matched
                            best_off = off
                if best_len >= 3:
                    bit_count = max(4, (cpos - 1).bit_length())
                    token = ((best_off - 1) << (16 - bit_count)) | (best_len - 3)
                    cbuf.extend(token.to_bytes(2, "little"))
                    flags |= 1 << bit
                    cpos += best_len
                else:
                    cbuf.append(chunk[cpos])
                    cpos += 1
            cbuf[flag_pos] = flags
        if len(cbuf) < 4096:
            header = 0xB000 | (len(cbuf) - 1)
            out.extend(header.to_bytes(2, "little"))
            out.extend(cbuf)
        else:
            padded = chunk.ljust(4096, b"\x00")
            header = 0x3000 | 4095
            out.extend(header.to_bytes(2, "little"))
            out.extend(padded)
    return bytes(out)


def build_cfb(streams):
    """Build a valid OLE2 v3 Compound File Binary from {name: bytes} under Root and optional VBA storage."""
    sector_size = 512
    mini_size = 64
    mini_cutoff = 4096
    mini_stream = bytearray()
    mini_fat = []

    def alloc_mini(payload):
        if not payload:
            return ENDOFCHAIN
        start = len(mini_stream) // mini_size
        n_mini = (len(payload) + mini_size - 1) // mini_size
        mini_stream.extend(payload.ljust(n_mini * mini_size, b"\x00"))
        for idx in range(n_mini):
            mini_fat.append(start + idx + 1 if idx + 1 < n_mini else ENDOFCHAIN)
        return start

    regular_blobs = []
    entries_meta = []
    vba_items = [(k[1], v) for k, v in streams.items() if len(k) == 2 and k[0] == "VBA"]
    root_items = [(k[0], v) for k, v in streams.items() if len(k) == 1]

    # Allocate mini-stream entries first; large (>= 4096) go to regular FAT
    for name, payload in [*root_items, *vba_items]:
        if 0 < len(payload) < mini_cutoff:
            start = alloc_mini(payload)
            entries_meta.append((name, start, len(payload), True))
        else:
            entries_meta.append((name, None, len(payload), False))

    # Layout sectors: [FAT sector 0] [DIR sectors...] [MiniFAT] [MiniStream] [Large streams]
    fat = []

    def alloc_fat_chain(payload):
        if not payload:
            return ENDOFCHAIN
        n_sec = (len(payload) + sector_size - 1) // sector_size
        start = len(fat)
        for i in range(n_sec):
            fat.append(start + i + 1 if i + 1 < n_sec else ENDOFCHAIN)
        regular_blobs.append(payload.ljust(n_sec * sector_size, b"\x00"))
        return start

    fat.append(0xFFFFFFFD)  # sector 0 = FAT
    regular_blobs.append(b"\x00" * sector_size)  # placeholder for FAT

    # Reserve 2 sectors for directory (up to 8 entries)
    dir_start = len(fat)
    fat.extend([dir_start + 1, ENDOFCHAIN])
    regular_blobs.extend([b"\x00" * sector_size, b"\x00" * sector_size])

    mf_bytes = b"".join(struct.pack("<I", x) for x in mini_fat)
    mf_start = alloc_fat_chain(mf_bytes)
    num_mf = (len(mf_bytes) + sector_size - 1) // sector_size
    ms_start = alloc_fat_chain(bytes(mini_stream))

    resolved = {}
    for name, start, size, is_mini in entries_meta:
        if is_mini:
            resolved[name] = (start, size)
        else:
            src = streams.get((name,)) if name in dict(root_items) else streams[("VBA", name)]
            resolved[name] = (alloc_fat_chain(src), size)

    def dir_entry(name, obj_type, left=NOSTREAM, right=NOSTREAM, child=NOSTREAM, start=ENDOFCHAIN, size=0):
        buf = bytearray(128)
        if obj_type != 0:
            enc = (name + "\x00").encode("utf-16-le")
            buf[:len(enc)] = enc
            struct.pack_into("<HB", buf, 64, len(enc), obj_type)
        struct.pack_into("<3I", buf, 68, left, right, child)
        struct.pack_into("<I", buf, 116, start)
        struct.pack_into("<Q", buf, 120, size)
        return bytes(buf)

    dir_entries = [dir_entry("Root Entry", 5, child=1, start=ms_start, size=len(mini_stream))]
    # Entry 1: PROJECT, Entry 2: VBA storage
    proj_start, proj_size = resolved["PROJECT"]
    dir_entries.append(dir_entry("PROJECT", 2, right=2, start=proj_start, size=proj_size))
    vba_first_child = 3 if vba_items else NOSTREAM
    dir_entries.append(dir_entry("VBA", 1, child=vba_first_child))
    for idx, (name, _) in enumerate(vba_items):
        did = 3 + idx
        right = did + 1 if idx + 1 < len(vba_items) else NOSTREAM
        st, sz = resolved[name]
        dir_entries.append(dir_entry(name, 2, right=right, start=st, size=sz))
    while len(dir_entries) < 8:
        dir_entries.append(dir_entry("", 0))
    dir_bytes = b"".join(dir_entries)
    regular_blobs[dir_start] = dir_bytes[:sector_size]
    regular_blobs[dir_start + 1] = dir_bytes[sector_size:2 * sector_size]

    while len(fat) < 128:
        fat.append(FREESECT)
    regular_blobs[0] = struct.pack("<128I", *fat[:128])

    header = bytearray(512)
    header[:8] = OLE_MAGIC
    struct.pack_into("<4H", header, 24, 0x003E, 0x0003, 0xFFFE, 0x0009)
    struct.pack_into("<H", header, 32, 6)
    struct.pack_into("<8I", header, 44, 1, dir_start, 0, mini_cutoff, mf_start, num_mf, ENDOFCHAIN, 0)
    difat = [0] + [FREESECT] * 108
    struct.pack_into("<109I", header, 76, *difat)
    return bytes(header) + b"".join(regular_blobs)


def build_vba_project_bin(modules, protected=False):
    """Build an authentic MS-OVBA vbaProject.bin CFB with compressed VBA/dir and module streams."""
    def tlv(rec_id, payload):
        return struct.pack("<HI", rec_id, len(payload)) + payload

    dir_raw = bytearray()
    dir_raw.extend(tlv(0x0001, struct.pack("<I", 1)))
    dir_raw.extend(tlv(0x0003, struct.pack("<H", 1252)))
    dir_raw.extend(tlv(0x0004, b"VBAProject"))
    dir_raw.extend(struct.pack("<HIIH", 0x0009, 0, 1, 0))
    dir_raw.extend(tlv(0x000F, struct.pack("<H", len(modules))))
    dir_raw.extend(tlv(0x0013, struct.pack("<H", 0xFFFF)))

    streams = {}
    project_lines = ["ID=\"{00000000-0000-0000-0000-000000000000}\""]
    for name, source_code in modules:
        project_lines.append(f"Module={name}")
        prefix = b"Attribute VB_Name = \"" + name.encode("cp1252") + b"\"\r\n"
        compressed_src = compress_vba_rle(source_code.encode("cp1252"))
        streams[("VBA", name)] = prefix + compressed_src
        dir_raw.extend(tlv(0x0019, name.encode("cp1252")))
        dir_raw.extend(tlv(0x001A, name.encode("cp1252")))
        dir_raw.extend(tlv(0x0032, name.encode("utf-16-le")))
        dir_raw.extend(tlv(0x0031, struct.pack("<I", len(prefix))))
        dir_raw.extend(tlv(0x0021, b""))
        dir_raw.extend(tlv(0x002B, b""))
    if protected:
        project_lines.append('DPB="0000"')
    streams[("PROJECT",)] = ("\r\n".join(project_lines) + "\r\n").encode("cp1252")
    streams[("VBA", "dir")] = compress_vba_rle(bytes(dir_raw))
    return build_cfb(streams)


class FR08SqlAndVbaTests(TestCase):
    @skipUnless(installed("sqlglot"), "requires sqlglot")
    def test_sqlglot_cte_multi_join_and_mutation_rejection(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            root = Path(d)
            # Valid CTE + multi-join query with literal secret that must NEVER leak
            src = root / "cte.xlsx"
            cte_sql = (
                "WITH base AS (SELECT k, amt FROM dbo.A WHERE secret = '" + SQL_SECRET + "') "
                "SELECT b.k, COUNT(*), SUM(b.amt) FROM base b "
                "JOIN dbo.B b2 ON b.k = b2.k "
                "JOIN dbo.C c3 ON b2.k = c3.k "
                "GROUP BY b.k"
            )
            write_sample(src, extras=True, edits={
                "book/links.xml": lambda xml: xml.replace(
                    "SELECT SUM(Amount) FROM T JOIN U ON T.K=U.K WHERE T.X='ELCANARY_DB_PASSWORD' GROUP BY T.K",
                    cte_sql,
                )
            })
            with (patch("socket.socket", side_effect=AssertionError("net")),
                  patch("subprocess.Popen", side_effect=AssertionError("proc"))):
                with src.open("rb") as s:
                    res = analyze(s, Policy("structure"), Limits())
            conns = {(m.scope, m.label): m.value for m in res.rows["Connections"]}
            self.assertEqual(conns[("L001", "sql_joins")], 2)
            self.assertEqual(conns[("L001", "sql_group_by")], 1)
            self.assertEqual(conns[("L001", "sql_aggregates")], 2)
            self.assertEqual(conns[("L001", "sql_tables")], 4)
            self.assertEqual(conns[("L001", "sql_statement")], "static_query")
            self.assertNotIn(SQL_SECRET, repr(res.rows["Connections"]))

            # DML/DDL or multi-statement commands must be rejected as sql_unsupported
            for idx, unsafe_sql in enumerate(("DELETE FROM dbo.A; SELECT 1", "DROP TABLE dbo.A", "EXEC sp_who")):
                bad_src = root / f"unsafe_sql_{idx}.xlsx"
                write_sample(bad_src, extras=True, edits={
                    "book/links.xml": lambda xml, q=unsafe_sql: xml.replace(
                        "SELECT SUM(Amount) FROM T JOIN U ON T.K=U.K WHERE T.X='ELCANARY_DB_PASSWORD' GROUP BY T.K",
                        q,
                    )
                })
                with bad_src.open("rb") as s:
                    bad_res = analyze(s, Policy("structure"), Limits())
                self.assertIn("sql_unsupported", bad_res.partial)

    def test_fake_non_ole_vba_falls_back_to_inventory_safely(self):
        with TemporaryDirectory(dir=Path.cwd()) as d:
            src = Path(d) / "macro_pq.xlsm"
            write_sample(src, extras=True)
            with patch.dict(sys.modules, {"olefile": None, "oletools": None}):
                with src.open("rb") as s:
                    res = analyze(s, Policy("structure"), Limits())
            macros = {m.label: (m.value, m.state, m.note) for m in res.rows["Macros"]}
            self.assertEqual(macros["vba"], (1, "detected_not_parsed", "vba_unavailable"))
            self.assertIn("vba_unavailable", res.partial)
            self.assertIn("binary_components", res.partial)
            struct_rows = {m.label: (m.value, m.state) for m in res.rows["Structure"]}
            self.assertEqual(struct_rows["power_query"], (2, "detected_not_parsed"))
            self.assertEqual(struct_rows["data_model"], (1, "detected_not_parsed"))
            self.assertNotIn(VBA_SECRET, repr(res.rows))

    def test_genuine_binary_vba_rle_and_protection_and_malformed(self):
        mod1 = (
            'Public Sub RunReport()\n'
            '  \' ' + VBA_SECRET + '\n'
            '  Call RefreshHelper\n'
            '  ActiveWorkbook.RefreshAll\n'
            '  Worksheets("Örnek Plan").ExportAsFixedFormat 0, "C:\\out\\x.pdf"\n'
            'End Sub\n'
            'Private Sub RefreshHelper()\n'
            '  Range("A1").Value = "' + VBA_SECRET + '"\n'
            'End Sub\n'
        )
        # Pad mod2 past 4096 bytes to exercise multi-chunk RLE + regular FAT sectors
        mod2 = (
            'Public Function ComputeTotal() As Double\n'
            '  \' ' + ("Repeated padding line for multi-chunk RLE and FAT coverage.\n  \' " * 90) + '\n'
            '  ComputeTotal = 42\n'
            'End Function\n'
        )
        vba_bin = build_vba_project_bin([("Module1", mod1), ("Module2", mod2)])
        extracted = extract_vba_modules(vba_bin)
        self.assertEqual([name for name, _ in extracted], ["Module1", "Module2"])
        self.assertEqual(extracted[0][1], mod1)
        self.assertEqual(extracted[1][1], mod2)

        with TemporaryDirectory(dir=Path.cwd()) as d:
            src = Path(d) / "real_vba.xlsm"
            write_sample(src, extras=True, edits={"book/macros.bin": vba_bin})
            with src.open("rb") as s:
                res = analyze(s, Policy("structure"), Limits())
            macros = {(m.scope, m.label): (m.value, m.state) for m in res.rows["Macros"]}
            self.assertEqual(macros[("Workbook", "vba_modules")], (2, "inferred"))
            self.assertEqual(macros[("Workbook", "vba_procedures")], (3, "inferred"))
            self.assertEqual(macros[("Workbook", "vba_static_calls")], (1, "inferred"))
            self.assertEqual(macros[("Workbook", "vba_refresh")], (1, "inferred"))
            self.assertEqual(macros[("Workbook", "vba_export")], (1, "inferred"))
            self.assertEqual(macros[("Workbook", "vba_write")], (1, "inferred"))
            self.assertEqual(macros[("Workbook", "vba_call")], (1, "inferred"))
            self.assertIn(("S001", "vba_target_sheet"), macros)
            self.assertNotIn(VBA_SECRET, repr(res.rows))

            # Protected VBA project (DPB=) must fail closed with vba_protection_unknown
            prot_bin = build_vba_project_bin([("Module1", mod1)], protected=True)
            prot_src = Path(d) / "prot_vba.xlsm"
            write_sample(prot_src, extras=True, edits={"book/macros.bin": prot_bin})
            with prot_src.open("rb") as s:
                prot_res = analyze(s, Policy("structure"), Limits())
            self.assertIn("vba_protection_unknown", prot_res.partial)
            self.assertNotIn(VBA_SECRET, repr(prot_res.rows))

        # Malformed RLE and decompression bomb must fail closed
        with self.assertRaisesRegex(AuditError, "vba_parse_failed"):
            decompress_vba(b"\x00\x00")
        with self.assertRaisesRegex(AuditError, "optional_limit"):
            decompress_vba(compress_vba_rle(b"A" * 1024), max_output=64)

    def test_vba_static_tokenizer_ignores_comments_and_strings(self):
        code = (
            'Public Sub RefreshData()\n'
            '  Call HelperProc\n'
            '  Worksheets("Orders").Activate\n'
            '  \' Call FakeProc : Sheets("SecretSheet")\n'
            '  Rem Worksheets("SecretSheet")\n'
            'End Sub\n'
            'Private Function HelperProc() As Long\n'
            '  HelperProc = 1\n'
            'End Function\n'
        )
        procs, calls, sheets, clean = vba_static_targets(code, {"orders": "S001", "secretsheet": "S002"})
        self.assertEqual((procs, calls, sheets), (2, 1, {"S001"}))
        self.assertNotIn("SecretSheet", clean)
