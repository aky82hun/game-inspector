"""/proc segédek: a saját folyamataink bejárása és olvasása (csak olvas)."""

import os
from collections.abc import Iterator
from pathlib import Path


def iter_processes() -> Iterator[tuple[int, str, list[bytes]]]:
    """(pid, comm, argumentumok bájtokban) a saját folyamatainkra."""
    uid = os.getuid()
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            comm = Path(entry.path, "comm").read_text().strip()
            args = Path(entry.path, "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        yield int(entry.name), comm, args


def read_bytes(path: str | Path) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def read_text(path: str | Path) -> str:
    return read_bytes(path).decode("utf-8", "replace").strip()


def cmdline(pid: int) -> list[str]:
    raw = read_bytes(f"/proc/{pid}/cmdline").decode("utf-8", "replace")
    return [a for a in raw.split("\0") if a]


def environ(pid: int) -> dict[str, str]:
    out = {}
    for item in read_bytes(f"/proc/{pid}/environ").decode("utf-8", "replace").split("\0"):
        key, sep, value = item.partition("=")
        if sep:
            out[key] = value
    return out


def mapped_files(pid: int) -> list[str]:
    """A folyamatba leképezett fájlok, betöltési cím szerinti sorrendben."""
    seen: dict[str, None] = {}
    for line in read_bytes(f"/proc/{pid}/maps").decode("utf-8", "replace").splitlines():
        parts = line.split(None, 5)
        if len(parts) == 6 and parts[5].startswith("/"):
            seen.setdefault(parts[5].removesuffix(" (deleted)"))
    return list(seen)


def local_path(pid: int, path: str) -> str:
    """Konténerben futó folyamat fájlja -> innen is olvasható útvonal."""
    for candidate in (f"/proc/{pid}/root{path}", path, path.removeprefix("/run/host")):
        if os.path.isfile(candidate):
            return candidate
    return ""
