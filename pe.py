"""PE (Windows) fájlok verzióadatai és bináris keresés (mmap, gyorsítótárazva)."""

import mmap
import os
import re
import struct
from functools import lru_cache


def pe_info(path: str) -> dict[str, str]:
    try:
        st = os.stat(path)
    except OSError:
        return {}
    return _pe_info(path, st.st_ino, st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=4096)
def _pe_info(path, _ino, _mtime, size):
    if size < 256:
        return {}
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            if m[:2] != b"MZ":
                return {}
            pe = struct.unpack_from("<I", m, 0x3C)[0]
            if m[pe:pe + 4] != b"PE\0\0":
                return {}
            nsect, opt_size = struct.unpack_from("<H12xH", m, pe + 6)
            table = pe + 24 + opt_size
            # Az erőforrások helyét a fejléc adja meg (védett exe-nél nem a .rsrc szekció).
            dirs = pe + 24 + (112 if m[pe + 24:pe + 26] == b"\x0b\x02" else 96)
            res_rva, res_size = struct.unpack_from("<II", m, dirs + 2 * 8)
            rsrc = b""
            for i in range(nsect):
                rva, raw_size, raw_off = struct.unpack_from("<III", m, table + 40 * i + 12)
                if res_rva and rva <= res_rva < rva + raw_size:
                    start = raw_off + res_rva - rva
                    rsrc = m[start:start + min(res_size, raw_off + raw_size - start)]
                    break
            return version_resource(rsrc)
    except (OSError, ValueError, struct.error):
        return {}


def version_resource(rsrc: bytes) -> dict[str, str]:
    start = rsrc.find("VS_VERSION_INFO".encode("utf-16le"))
    if start < 0:
        return {}
    data = rsrc[start:start + 16384]
    info = {}
    fixed = data.find(b"\xbd\x04\xef\xfe")
    if 0 <= fixed <= len(data) - 16:
        hi, lo = struct.unpack_from("<II", data, fixed + 8)
        info["version"] = f"{hi >> 16}.{hi & 0xFFFF}.{lo >> 16}.{lo & 0xFFFF}"
    for key in ("FileDescription", "ProductName", "ProductVersion", "OriginalFilename"):
        # A megelőző kulcsvég miatt a teljes, nullával zárt kulcsot keressük.
        needle = (key + "\0").encode("utf-16le")
        pos = data.find(needle)
        if pos >= 0:
            text = data[pos + len(needle):pos + len(needle) + 512].decode("utf-16le", "ignore")
            # legfeljebb egy kitöltő null van a kulcs és az érték között
            info[key] = text.removeprefix("\0").split("\0")[0].strip()
    return info


def scan_file(path: str, pattern: bytes) -> tuple[bytes, ...]:
    """Egyedi regex-találatok egy fájlban (mmap-pel, gyorsítótárazva)."""
    try:
        st = os.stat(path)
    except OSError:
        return ()
    return _scan_file(path, pattern, st.st_ino, st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=256)
def _scan_file(path, pattern, _ino, _mtime, size):
    if not size:
        return ()
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return tuple(sorted({x.group(0) for x in re.finditer(pattern, m)}))
    except (OSError, ValueError):
        return ()


def embedded_fsr(path: str, major: int) -> str:
    """A DLL-be fordított legmagasabb FSR verzió, pl. '4.1.1' (becslés)."""
    pattern = rb"(?<![\d.])" + str(major).encode() + rb"\.\d\.\d{1,2}(?![\d.])"
    found = [tuple(map(int, x.split(b"."))) for x in scan_file(path, pattern)]
    return ".".join(map(str, max(found))) if found else ""
