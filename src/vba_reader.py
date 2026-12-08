"""Pure-Python, bounded, fail-closed MS-CFB and MS-OVBA static VBA reader."""
import re
import struct

from .security import AuditError

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
MAXREGSECT = 0xFFFFFFFA
DIFSECT = 0xFFFFFFFC
FATSECT = 0xFFFFFFFD
ENDOFCHAIN = 0xFFFFFFFE
FREESECT = 0xFFFFFFFF
NOSTREAM = 0xFFFFFFFF

CODEPAGES = {
    1250: "cp1250",
    1251: "cp1251",
    1252: "cp1252",
    1253: "cp1253",
    1254: "cp1254",
    1255: "cp1255",
    1256: "cp1256",
    1257: "cp1257",
    1258: "cp1258",
    65001: "utf-8",
}


def _sector_slice(data, sid, sector_size):
    start = (sid + 1) * sector_size
    end = start + sector_size
    if start < 512 or end > len(data):
        raise AuditError("vba_unavailable", 3)
    return data[start:end]


def _read_fat_chain(fat, start_sid, data, sector_size, max_bytes):
    if start_sid == ENDOFCHAIN or start_sid == FREESECT:
        return b""
    out = bytearray()
    visited = set()
    sid = start_sid
    while sid != ENDOFCHAIN:
        if sid in visited or sid >= len(fat) or sid > MAXREGSECT:
            raise AuditError("vba_unavailable", 3)
        visited.add(sid)
        chunk = _sector_slice(data, sid, sector_size)
        if len(out) + len(chunk) > max_bytes:
            raise AuditError("optional_limit", 3)
        out.extend(chunk)
        sid = fat[sid]
    return bytes(out)


def _read_mini_chain(mini_fat, mini_stream, start_sid, mini_size, size, max_bytes):
    if size > max_bytes:
        raise AuditError("optional_limit", 3)
    out = bytearray()
    visited = set()
    sid = start_sid
    while sid != ENDOFCHAIN and len(out) < size:
        if sid in visited or sid >= len(mini_fat) or sid > MAXREGSECT:
            raise AuditError("vba_unavailable", 3)
        visited.add(sid)
        start = sid * mini_size
        end = start + mini_size
        if end > len(mini_stream):
            raise AuditError("vba_unavailable", 3)
        out.extend(mini_stream[start:end])
        sid = mini_fat[sid]
    if len(out) < size:
        raise AuditError("vba_unavailable", 3)
    return bytes(out[:size])


def parse_cfb(data, max_streams=128, max_stream_bytes=1_048_576, max_total_bytes=8 * 1024 * 1024):
    """Parse an OLE2 Compound File Binary stream safely into {lowercase_path_tuple: bytes}."""
    if len(data) < 512 or not data.startswith(OLE_MAGIC):
        raise AuditError("vba_unavailable", 3)
    major, byte_order, sec_shift, mini_shift = struct.unpack_from("<4H", data, 26)
    if byte_order != 0xFFFE or major not in (3, 4) or mini_shift != 6:
        raise AuditError("vba_unavailable", 3)
    if (major == 3 and sec_shift != 9) or (major == 4 and sec_shift != 12):
        raise AuditError("vba_unavailable", 3)
    sector_size = 1 << sec_shift
    mini_size = 1 << mini_shift
    (
        num_fat,
        first_dir,
        _,
        mini_cutoff,
        first_mini_fat,
        num_mini_fat,
        first_difat,
        num_difat,
    ) = struct.unpack_from("<8I", data, 44)
    total_sectors = (len(data) - 512) // sector_size if major == 3 else max(0, (len(data) - sector_size) // sector_size)
    if num_fat == 0 or num_fat > max(total_sectors, 1) or num_difat > max(total_sectors, 1):
        raise AuditError("vba_unavailable", 3)

    fat_sids = [sid for sid in struct.unpack_from("<109I", data, 76) if sid <= MAXREGSECT]
    difat_sid = first_difat
    difat_seen = set()
    entries_per_sec = sector_size // 4
    while len(fat_sids) < num_fat and difat_sid not in (ENDOFCHAIN, FREESECT):
        if difat_sid in difat_seen or len(difat_seen) >= num_difat or difat_sid > MAXREGSECT:
            raise AuditError("vba_unavailable", 3)
        difat_seen.add(difat_sid)
        raw_difat = _sector_slice(data, difat_sid, sector_size)
        vals = struct.unpack_from(f"<{entries_per_sec}I", raw_difat)
        for sid in vals[:-1]:
            if sid <= MAXREGSECT:
                fat_sids.append(sid)
        difat_sid = vals[-1]
    if len(fat_sids) < num_fat:
        raise AuditError("vba_unavailable", 3)

    fat = []
    for sid in fat_sids[:num_fat]:
        raw_fat = _sector_slice(data, sid, sector_size)
        fat.extend(struct.unpack_from(f"<{entries_per_sec}I", raw_fat))

    dir_bytes = _read_fat_chain(fat, first_dir, data, sector_size, min(max_total_bytes, 128 * 1024))
    if len(dir_bytes) < 128 or len(dir_bytes) % 128 != 0:
        raise AuditError("vba_unavailable", 3)
    entries = []
    for off in range(0, len(dir_bytes), 128):
        raw_name = dir_bytes[off:off + 64]
        name_len, obj_type = struct.unpack_from("<HB", dir_bytes, off + 64)
        left_id, right_id, child_id = struct.unpack_from("<3I", dir_bytes, off + 68)
        start_sec, = struct.unpack_from("<I", dir_bytes, off + 116)
        stream_size, = struct.unpack_from("<Q", dir_bytes, off + 120)
        if major == 3:
            stream_size &= 0xFFFFFFFF
        name = ""
        if obj_type != 0:
            if name_len < 2 or name_len > 64 or name_len % 2 != 0:
                raise AuditError("vba_unavailable", 3)
            name = raw_name[:name_len - 2].decode("utf-16-le", errors="replace")
        entries.append((name, obj_type, left_id, right_id, child_id, start_sec, stream_size))

    root_name, root_type, _, _, root_child, root_start, root_size = entries[0]
    if root_type != 5:
        raise AuditError("vba_unavailable", 3)

    mini_stream = b""
    if root_size > 0 and root_start not in (ENDOFCHAIN, FREESECT):
        mini_stream = _read_fat_chain(fat, root_start, data, sector_size, max_total_bytes)[:root_size]
    mini_fat = []
    if num_mini_fat > 0 and first_mini_fat not in (ENDOFCHAIN, FREESECT):
        mf_bytes = _read_fat_chain(fat, first_mini_fat, data, sector_size, min(max_total_bytes, 256 * 1024))
        mini_fat = list(struct.unpack_from(f"<{len(mf_bytes) // 4}I", mf_bytes))

    streams = {}
    total_read = 0
    if root_child != NOSTREAM:
        stack = [(root_child, ())]
        visited = set()
        while stack:
            did, prefix = stack.pop()
            if did == NOSTREAM:
                continue
            if did >= len(entries) or did in visited:
                raise AuditError("vba_unavailable", 3)
            visited.add(did)
            name, obj_type, left_id, right_id, child_id, start_sec, size = entries[did]
            if right_id != NOSTREAM:
                stack.append((right_id, prefix))
            if left_id != NOSTREAM:
                stack.append((left_id, prefix))
            if obj_type == 1:
                if child_id != NOSTREAM:
                    stack.append((child_id, (*prefix, name.casefold())))
            elif obj_type == 2:
                if len(streams) >= max_streams:
                    raise AuditError("optional_limit", 3)
                if size > max_stream_bytes or total_read + size > max_total_bytes:
                    raise AuditError("optional_limit", 3)
                if size == 0:
                    payload = b""
                elif size < mini_cutoff:
                    payload = _read_mini_chain(mini_fat, mini_stream, start_sec, mini_size, size, max_stream_bytes)
                else:
                    payload = _read_fat_chain(fat, start_sec, data, sector_size, max_stream_bytes + sector_size)[:size]
                    if len(payload) < size:
                        raise AuditError("vba_unavailable", 3)
                total_read += len(payload)
                streams[(*prefix, name.casefold())] = payload
    return streams


def decompress_vba(data, max_output=1_048_576):
    """Decompress MS-OVBA section 2.4.1 RLE compressed container safely."""
    if not data or data[0] != 0x01:
        raise AuditError("vba_parse_failed", 3)
    out = bytearray()
    pos = 1
    n = len(data)
    while pos < n:
        if pos + 2 > n:
            raise AuditError("vba_parse_failed", 3)
        header = int.from_bytes(data[pos:pos + 2], "little")
        pos += 2
        if ((header >> 12) & 0x07) != 0b011:
            raise AuditError("vba_parse_failed", 3)
        compressed = bool((header >> 15) & 1)
        chunk_end = pos + (header & 0x0FFF) + 1
        if chunk_end > n:
            raise AuditError("vba_parse_failed", 3)
        if not compressed:
            chunk_len = chunk_end - pos
            if len(out) + chunk_len > max_output:
                raise AuditError("optional_limit", 3)
            out.extend(data[pos:chunk_end])
            pos = chunk_end
            continue
        chunk_start = len(out)
        while pos < chunk_end:
            flag_byte = data[pos]
            pos += 1
            for bit in range(8):
                if pos >= chunk_end:
                    break
                if not ((flag_byte >> bit) & 1):
                    if len(out) >= max_output:
                        raise AuditError("optional_limit", 3)
                    out.append(data[pos])
                    pos += 1
                else:
                    if pos + 2 > chunk_end:
                        raise AuditError("vba_parse_failed", 3)
                    token = int.from_bytes(data[pos:pos + 2], "little")
                    pos += 2
                    diff = len(out) - chunk_start
                    if diff <= 0:
                        raise AuditError("vba_parse_failed", 3)
                    bit_count = max(4, (diff - 1).bit_length())
                    length_mask = 0xFFFF >> bit_count
                    offset_mask = (~length_mask) & 0xFFFF
                    length = (token & length_mask) + 3
                    offset = ((token & offset_mask) >> (16 - bit_count)) + 1
                    if offset > diff:
                        raise AuditError("vba_parse_failed", 3)
                    if len(out) + length > max_output:
                        raise AuditError("optional_limit", 3)
                    for _ in range(length):
                        out.append(out[-offset])
    return bytes(out)


def _parse_dir_stream(raw_dir):
    """Parse decompressed VBA/dir TLV records into (codepage, [(stream_name, text_offset), ...])."""
    pos = 0
    n = len(raw_dir)
    codepage = 1252
    modules = []
    cur_stream = None
    cur_stream_u = None
    cur_offset = None

    def read_u16():
        nonlocal pos
        if pos + 2 > n:
            raise AuditError("vba_parse_failed", 3)
        val = int.from_bytes(raw_dir[pos:pos + 2], "little")
        pos += 2
        return val

    def read_u32():
        nonlocal pos
        if pos + 4 > n:
            raise AuditError("vba_parse_failed", 3)
        val = int.from_bytes(raw_dir[pos:pos + 4], "little")
        pos += 4
        return val

    def read_bytes(count):
        nonlocal pos
        if count < 0 or pos + count > n:
            raise AuditError("vba_parse_failed", 3)
        chunk = raw_dir[pos:pos + count]
        pos += count
        return chunk

    while pos < n:
        rec_id = read_u16()
        if rec_id == 0x0009:
            # PROJECTVERSION: Reserved (4 bytes) + VersionMajor (4) + VersionMinor (2)
            read_bytes(10)
            continue
        if rec_id == 0x002F:
            # REFERENCECONTROL: SizeTwiddled (4) + payload + optional NameRecord + 0x0030 + SizeExtended (4) + payload
            tw_size = read_u32()
            read_bytes(tw_size)
            if pos + 2 <= n and int.from_bytes(raw_dir[pos:pos + 2], "little") == 0x0016:
                read_u16()
                read_bytes(read_u32())
                if pos + 2 <= n and int.from_bytes(raw_dir[pos:pos + 2], "little") == 0x003E:
                    read_u16()
                    read_bytes(read_u32())
            if pos + 2 <= n and int.from_bytes(raw_dir[pos:pos + 2], "little") == 0x0030:
                read_u16()
                ext_size = read_u32()
                read_bytes(ext_size)
            continue
        size = read_u32()
        payload = read_bytes(size)
        if rec_id == 0x0003 and size == 2:
            codepage = int.from_bytes(payload, "little")
        elif rec_id == 0x001A:
            cur_stream = payload
        elif rec_id == 0x0032:
            cur_stream_u = payload.decode("utf-16-le", errors="replace")
        elif rec_id == 0x0031 and size == 4:
            cur_offset = int.from_bytes(payload, "little")
        elif rec_id == 0x002B:
            if cur_stream_u is not None or cur_stream is not None:
                encoding = CODEPAGES.get(codepage, "cp1252")
                name = cur_stream_u if cur_stream_u is not None else cur_stream.decode(encoding, errors="replace")
                modules.append((name, cur_offset or 0))
            cur_stream = cur_stream_u = cur_offset = None
    return codepage, modules


def extract_vba_modules(binary, max_bytes=8 * 1024 * 1024):
    """Extract (module_name, source_text) pairs from an unprotected vbaProject.bin safely."""
    if not binary.startswith(OLE_MAGIC):
        raise AuditError("vba_unavailable", 3)
    streams = parse_cfb(binary, max_streams=128, max_stream_bytes=min(max_bytes, 1_048_576), max_total_bytes=max_bytes)
    project = streams.get(("project",))
    if project is None or len(project) > 65536:
        raise AuditError("vba_unavailable", 3)
    if (b"\x00" in project or not re.search(rb"(?mi)^\s*(?:Module|Class|Document)=", project)
            or re.search(rb"(?mi)^\s*(?:DPB|CMG|GC)\s*=", project)):
        raise AuditError("vba_protection_unknown", 3)
    dir_compressed = streams.get(("vba", "dir"))
    if dir_compressed is None:
        raise AuditError("vba_unavailable", 3)
    raw_dir = decompress_vba(dir_compressed, max_output=min(max_bytes, 1_048_576))
    codepage, modules = _parse_dir_stream(raw_dir)
    encoding = CODEPAGES.get(codepage, "cp1252")
    remaining = max_bytes
    extracted = []
    for name, offset in modules:
        if len(extracted) >= 512:
            raise AuditError("optional_limit", 3)
        raw_mod = streams.get(("vba", name.casefold()))
        if raw_mod is None or not 0 <= offset < len(raw_mod):
            raise AuditError("vba_unavailable", 3)
        source_bytes = decompress_vba(raw_mod[offset:], max_output=remaining)
        remaining -= len(source_bytes)
        if remaining < 0:
            raise AuditError("optional_limit", 3)
        extracted.append((name, source_bytes.decode(encoding, errors="replace")))
    return extracted
