"""Rendszer- és futási adatok: GPU, Mesa, a játék memóriája és pillanatnyi állapota."""

import os
import re
import subprocess
import time
from functools import lru_cache

import perf
from proc import read_text


@lru_cache(maxsize=1)
def gpu_names() -> list[str]:
    try:
        out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.split(": ", 1)[1] for line in out.splitlines()
            if re.search(r"VGA|3D controller|Display controller", line) and ": " in line]


@lru_cache(maxsize=1)
def mesa_version() -> str:
    try:
        out = subprocess.run(["pacman", "-Q", "mesa"], capture_output=True, text=True,
                             timeout=5, check=False).stdout.split()
        return out[1] if len(out) > 1 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def fmt_bytes(n: float) -> str:
    return f"{n / 2**30:.1f} GiB" if n >= 2**30 else f"{n / 2**20:.0f} MiB"


def process_vram(pid: int) -> int:
    clients = {}
    try:
        fds = os.listdir(f"/proc/{pid}/fdinfo")
    except OSError:
        return 0
    for fd in fds:
        try:                                      # csak a GPU-eszközök fdinfo-ja érdekes
            if not os.readlink(f"/proc/{pid}/fd/{fd}").startswith("/dev/dri/"):
                continue
        except OSError:
            continue
        text = read_text(f"/proc/{pid}/fdinfo/{fd}")
        client = re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
        mem = (re.search(r"^drm-resident-vram\d*:\s*(\d+)\s*(\w*)", text, re.M)
               or re.search(r"^drm-memory-vram\d*:\s*(\d+)\s*(\w*)", text, re.M))
        if client and mem:
            unit = {"KiB": 2**10, "MiB": 2**20}.get(mem.group(2), 1)
            clients[client.group(1)] = int(mem.group(1)) * unit
    return sum(clients.values())


def live_stats(pid: int) -> list[tuple[str, str]] | None:
    """Gyorsan változó adatok; None, ha a folyamat már nem fut."""
    status = read_text(f"/proc/{pid}/status")
    stat = read_text(f"/proc/{pid}/stat")
    if not status or not stat:
        return None
    rows = []
    started = int(stat.rsplit(")", 1)[1].split()[19]) / os.sysconf("SC_CLK_TCK")
    seconds = max(0, int(time.clock_gettime(time.CLOCK_BOOTTIME) - started))
    rows.append(("Futási idő", f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"))
    rss = re.search(r"VmRSS:\s*(\d+)", status)
    if rss:
        rows.append(("RAM", fmt_bytes(int(rss.group(1)) * 1024)))
    vram = process_vram(pid)
    if vram:
        rows.append(("VRAM (a játéké)", fmt_bytes(vram)))
    for dev in perf.card_devices():
        busy, total = read_text(dev / "gpu_busy_percent"), read_text(dev / "mem_info_vram_total")
        if busy and total:
            used = int(read_text(dev / "mem_info_vram_used") or 0)
            rows.append(("GPU terhelés", f"{busy}%  (VRAM összesen {fmt_bytes(used)}"
                                         f" / {fmt_bytes(int(total))})"))
    return rows
