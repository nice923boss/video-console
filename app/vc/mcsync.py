"""對齊機位 (local job "mcsync", localjobs.py): put every camera file on one clock by its sound, so multicam.py
can show and switch the angles that recorded the same moment.

Each camera has its own microphone, so the waveforms hardly match; their loudness does. Per file: the loudness
envelope (log RMS at RATE Hz, cached in media/cache/mcsync), its frame-to-frame change z-normalised. Per pair of
files of different cameras: the lag of the strongest correlation over every overlap of at least MIN_OVERLAP
seconds, then WIN-second windows every HOP seconds searched SEARCH around it and a robust line through their
best matches (camera clocks drift about 1e-4). A pair counts when enough windows agree or the peak stands far
above the rest. The best pairs (a maximum spanning tree) give each file t0 and rate: second s of it happened at
t0 + rate * s. Groups that share no sound sit COMPONENT_GAP apart; a file a group already knew keeps its clock.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Callable

from .media import NO_WINDOW
from .multicam import COMPONENT_GAP, cam_label
from .util import AppError

RATE, WIN, HOP, SEARCH = 100, 1500, 500, 200  # envelope Hz, window 15 s, hop 5 s, search +-2 s
MIN_OVERLAP = 10.0  # seconds two files must share to be compared
MIN_R = 0.3  # a window's correlation that counts as a match
CHUNK = 160 * 4096  # samples (16 kHz) read from ffmpeg at a time
LEVEL_PCT = 70  # the louder 30% of the 10 ms blocks stand for a file's speech level


def _np() -> Any:
    try:
        import numpy as np
    except ImportError:
        raise AppError("對齊機位需要 numpy：請執行「安裝相依套件.bat」或 python -m pip install numpy", 503) from None
    return np


def envelope(ffmpeg: str, src: Path, cancelled: Callable[[], bool]) -> Any:
    """Loudness of src's first audio stream: dB of the RMS of each 10 ms (160 samples at 16 kHz), mono. Sample 0
    is media time 0 (first_pts=0, as audioproxy.py), so a sound that starts after the picture lines up."""
    np = _np()
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(src), "-map", "0:a:0", "-ac", "1",
           "-af", "aresample=16000:first_pts=0", "-f", "s16le", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            creationflags=NO_WINDOW)
    out, rest = [], b""
    try:
        while True:
            if cancelled():
                proc.kill()
                raise AppError("已取消", 499)
            buf = proc.stdout.read(CHUNK * 2)
            if not buf:
                break
            buf = rest + buf
            n = len(buf) // 320
            rest = buf[n * 320:]
            x = np.frombuffer(buf[:n * 320], np.int16).astype(np.float32) / 32768
            out.append(20 * np.log10(np.sqrt((x.reshape(n, 160) ** 2).mean(1)) + 1e-4))
        err = proc.stderr.read().decode("utf-8", "replace").strip()
    finally:
        proc.wait()
    if proc.returncode != 0 and not out:
        raise AppError(f"讀不到 {src.name} 的聲音：{err[-200:]}")
    return np.concatenate(out) if out else np.zeros(0, np.float32)


def level(e: Any) -> float:
    """A file's speech level in dBFS from its envelope: the power mean of its louder 30% of 10 ms blocks. On the
    老K馴鷹 footage it came within 2 dB of the integrated loudness (LUFS) of 10 of 12 files, 8 dB at worst."""
    np = _np()
    if not len(e):
        return -120.0
    act = e[e >= np.percentile(e, LEVEL_PCT)].astype(np.float64)
    return round(max(-120.0, min(0.0, float(10 * np.log10(np.mean(10 ** (act / 10)))))), 1)


def feature(e: Any) -> Any:
    np = _np()
    d = np.diff(e, prepend=e[:1]).astype(np.float64)
    sd = d.std()
    d = np.clip(d, -3 * sd, 3 * sd)
    return (d - d.mean()) / (d.std() + 1e-9)


def global_lag(fo: Any, fm: Any) -> tuple[float, float]:
    """Lag L (s) with t_m = t_o + L over every overlap of MIN_OVERLAP or more; and how far the peak stands
    above the rest (z-score)."""
    np = _np()
    no, nm = len(fo), len(fm)
    size = 1 << int(no + nm - 1).bit_length()
    r = np.fft.irfft(np.fft.rfft(fm, size) * np.conj(np.fft.rfft(fo, size)), size)
    lags = np.arange(-(no - 1), nm)
    c = r[lags % size]
    overlap = np.minimum(no, nm - lags) - np.maximum(0, -lags)
    keep = overlap >= MIN_OVERLAP * RATE
    if not keep.any():
        return 0.0, 0.0
    cc, ll = c[keep], lags[keep]
    k = int(np.argmax(cc))
    return float(ll[k]) / RATE, float((cc[k] - cc.mean()) / (cc.std() + 1e-9))


def windows(fo: Any, fm: Any, lag: float) -> list[tuple[float, float, float]]:
    """(t_o centre, t_m centre, peak Pearson r) of each WIN window of fo found within SEARCH of lag in fm."""
    np = _np()
    from numpy.lib.stride_tricks import sliding_window_view
    out = []
    if len(fo) < WIN:
        return out
    for s in range(0, len(fo) - WIN + 1, HOP):
        seg = fo[s:s + WIN]
        if seg.std() < 1e-6:
            continue
        a = s + int(round(lag * RATE)) - SEARCH
        b = a + WIN + 2 * SEARCH
        if a < 0 or b > len(fm):
            continue
        view = sliding_window_view(fm[a:b], WIN)
        segz = (seg - seg.mean()) / seg.std()
        vz = (view - view.mean(1, keepdims=True)) / (view.std(1, keepdims=True) + 1e-9)
        r = vz @ segz / WIN
        k = int(np.argmax(r))
        out.append(((s + WIN / 2) / RATE, (a + k + WIN / 2) / RATE, float(r[k])))
    return out


def fit(ws: list[tuple[float, float, float]], lag: float) -> tuple[float, float, int]:
    """t_m = a + b * t_o through the windows that agree; (a, b, how many agree)."""
    np = _np()
    good = [w for w in ws if w[2] >= MIN_R]
    if len(good) < 2:
        return lag, 1.0, len(good)
    x = np.array([w[0] for w in good])
    y = np.array([w[1] for w in good])
    ok = np.ones(len(x), bool)

    def line(mask: Any) -> tuple[float, float]:
        if mask.sum() >= 3:
            b, a = np.polyfit(x[mask], y[mask], 1)
            return float(a), float(b)
        return float(np.median(y[mask] - x[mask])), 1.0

    for _ in range(4):
        if ok.sum() < 2:
            break
        a, b = line(ok)
        res = np.abs(y - (a + b * x))
        ok = res < max(0.05, float(np.median(res)) * 3)
    if ok.sum() < 2:
        return lag, 1.0, int(ok.sum())
    a, b = line(ok)
    if abs(b - 1) > 0.001:  # more drift than a camera clock has: a bad fit
        a, b = float(np.median(y[ok] - x[ok])), 1.0
    return a, b, int(ok.sum())


def match(fo: Any, fm: Any) -> dict | None:
    """How file o sits in file m (t_m = a + b * t_o) when their sound agrees, else None."""
    lag, z = global_lag(fo, fm)
    ws = windows(fo, fm, lag)
    a, b, n = fit(ws, lag)
    if n < 2:
        a, b = lag, 1.0
    if not (n >= 3 and n >= 0.3 * len(ws)) and z < 8:
        return None
    lo, hi = max(0.0, -a / b), min(len(fo) / RATE, (len(fm) / RATE - a) / b)
    if hi - lo < MIN_OVERLAP:
        return None
    return {"a": a, "b": b, "n": n, "windows": len(ws), "z": z, "quality": n + z / 2}


def solve(files: list[dict], pairs: list[dict], main_cam: str, base: float) -> dict[str, dict]:
    """{media id: {cam, t0, rate}} from the accepted pairs ({o, m, a, b, quality}: t_m = a + b * t_o).

    files: {id, cam, sync (the clock it had, or None)}. Each group of files linked by pairs is anchored on a
    file that had a clock (kept as it was), else on a file of main_cam, and placed from base on, COMPONENT_GAP
    after the last; files in no pair are left out."""
    parent = {f["id"]: f["id"] for f in files}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    tree: dict[str, list[tuple[str, float, float, bool]]] = {f["id"]: [] for f in files}
    for p in sorted(pairs, key=lambda p: -p["quality"]):
        ro, rm = find(p["o"]), find(p["m"])
        if ro == rm:
            continue
        parent[ro] = rm
        tree[p["m"]].append((p["o"], p["a"], p["b"], True))  # m known -> o
        tree[p["o"]].append((p["m"], p["a"], p["b"], False))  # o known -> m
    by_id = {f["id"]: f for f in files}
    groups: dict[str, list[str]] = {}
    for f in files:
        groups.setdefault(find(f["id"]), []).append(f["id"])
    out: dict[str, dict] = {}
    for ids in sorted(groups.values(), key=lambda g: min(g)):
        if len(ids) < 2:
            continue
        anchor = next((i for i in ids if by_id[i].get("sync")), None) or \
            next((i for i in ids if by_id[i]["cam"] == main_cam), ids[0])
        old = by_id[anchor].get("sync")
        clock = {anchor: (old["t0"], old["rate"]) if old else (base, 1.0)}
        todo = [anchor]
        while todo:
            cur = todo.pop()
            t0, rate = clock[cur]
            for nxt, a, b, cur_is_m in tree[cur]:
                if nxt in clock:
                    continue
                clock[nxt] = (t0 + rate * a, rate * b) if cur_is_m else (t0 - rate * a / b, rate / b)
                todo.append(nxt)
        for i, (t0, rate) in clock.items():
            out[i] = {"cam": by_id[i]["cam"], "t0": round(t0, 4), "rate": round(rate, 7)}
        if not old:
            ends = [t0 + rate * by_id[i]["duration"] for i, (t0, rate) in clock.items()]
            base = max(ends) + COMPONENT_GAP
    return out


def candidates(project: dict) -> list[dict]:
    """The files the job aligns: library videos with sound, at least MIN_OVERLAP long, not stabilized copies."""
    out = []
    for m in project["media"].values():
        if m.get("kind") != "video" or not m.get("hasAudio") or m.get("trashed"):
            continue
        if (m.get("source") or {}).get("tool") == "stabilize" or float(m.get("duration") or 0) < MIN_OVERLAP:
            continue
        cam = (m.get("sync") or {}).get("cam") or cam_label(m.get("name") or "")
        out.append({"id": m["id"], "cam": cam, "duration": float(m["duration"]), "sync": m.get("sync")})
    return out


def sound_source(project: dict, item: dict) -> dict:
    """What to read item's sound from: its preview sound (a small WAV, audioproxy.py) or one of a version with the
    same file, else the file itself."""
    for other in (item, *project["media"].values(), *project["takes"].values()):
        if other.get("file") == item.get("file") and other.get("previewAudio"):
            return {"file": other["previewAudio"]}
    return item


def main_cam(project: dict) -> str:
    """The camera most shots were filmed on: groups are anchored on it, so its clock reads like its files."""
    from .multicam import take_root
    count: dict[str, int] = {}
    for shot in project["shots"]:
        hit = take_root(project, project["takes"].get(shot.get("activeVideo") or ""))
        if hit and hit[0].get("kind") == "video":
            cam = (hit[0].get("sync") or {}).get("cam") or cam_label(hit[0].get("name") or "")
            count[cam] = count.get(cam, 0) + 1
    return max(count, key=count.get) if count else ""
