"""CRASHOUT settings: the editable config.json fields, their bounds, and a live estimate of what each value costs
(CPU of the agent and the monitor, disk taken by the monitor files and the report summaries).
CPU: measured on the running agent and monitor processes (GetProcessTimes deltas), scaled to the chosen interval.
Disk: rows per minute for given thresholds from a sample of unfiltered monitor minutes (logs/calibration.json.gz,
built once from a day the monitor logged in full), times the bytes per row and the gzip ratio."""
import ctypes
import glob
import gzip
import json
import os
import random
import shutil
import time
from ctypes import wintypes as wt

import pcopt_core as core
import pcopt_report as rep

CALIB = os.path.join(core.LOGDIR, "calibration.json.gz")
BYTES_PER_ROW = 78            # measured on the monitor's files
SUMMARY_KB = 10               # one gzipped day summary in logs/report_cache

# (path in config.json, label, unit, choices) - values outside the choices are kept and shown as they are
FIELDS = [
    (("mode",), "Actions on the PC", "", ["observe", "act"]),
    (("poll_s",), "Agent checks every", "s", [1, 2, 3, 5, 10, 15, 30]),
    (("hold_s",), "Keep profile after app closes", "s", [0, 10, 30, 60, 120, 300, 600]),
    (("away_after_s",), "Server profile after idle", "min", [60, 300, 600, 900, 1800, 3600, 7200]),
    (("monitor", "interval_s"), "Monitor sample every", "s", [2, 5, 10, 15, 30, 60]),
    (("monitor", "interval_s_by_profile", "audio"), "Monitor sample in Audio", "s", [1, 2, 5, 10]),
    (("monitor", "min_cpu_core_pct"), "Log processes above CPU", "%/core", [0, 0.25, 0.5, 1, 2, 5]),
    (("monitor", "min_io_kbs"), "  or above disk I/O", "KB/s", [0, 16, 32, 64, 128, 256, 1024]),
    (("monitor", "min_ws_mb"), "  or above RAM", "MB", [0, 100, 200, 300, 500, 1000, 2000]),
    (("monitor", "full_every_min"), "Snapshot of all processes", "min", [0, 15, 30, 60, 120, 240]),
    (("monitor", "keep_days"), "Keep monitor files", "days", [3, 7, 14, 30, 60, 90]),
    (("alerts", "every_min"), "Check serious errors every", "min", [0, 15, 30, 60, 120, 240, 720]),
    (("learn", "on"), "Learn new apps", "", [0, 1]),
    (("calm", "auto"), "Calm apps from usage", "", [0, 1]),
    (("report", "keep_summary_days"), "Keep daily summaries", "days", [14, 30, 90, 180, 365]),
]
DEFAULTS = {("mode",): "act", ("monitor", "min_ws_mb"): 300, ("monitor", "full_every_min"): 60, ("alerts", "every_min"): 60, ("learn", "on"): 1, ("calm", "auto"): 1, ("report", "keep_summary_days"): 90}


def fields(cfg) -> list:
    """FIELDS as this config shows them: the idle setting names the away profile; a monitor sample interval of
    its own for each profile that has one in the config (and for a profile named audio, as before), by label."""
    out = []
    for path, label, unit, ch in FIELDS:
        if path[:2] == ("monitor", "interval_s_by_profile"):
            by = cfg.get("monitor", {}).get("interval_s_by_profile") or {}
            for p in [q for q in cfg["profiles"] if q in by or q == "audio"]:
                out.append((path[:2] + (p,), f"Monitor sample in {cfg['profiles'][p]['label']}", unit, ch))
            continue
        if path == ("away_after_s",):
            label = f"{cfg['profiles'].get(cfg['away_profile'], {}).get('label', 'Away')} profile after idle"
        out.append((path, label, unit, ch))
    return out


def get(cfg, path):
    v = cfg
    for k in path:
        if not isinstance(v, dict) or k not in v:
            return DEFAULTS.get(path)
        v = v[k]
    return v


def put(cfg, path, value):
    v = cfg
    for k in path[:-1]:
        v = v.setdefault(k, {})
    v[path[-1]] = value


def shown(path, value):
    if value is None:
        return "-"
    if isinstance(value, str):
        return value
    if path in (("monitor", "full_every_min"), ("alerts", "every_min")) and value == 0:
        return "off"
    if path in (("learn", "on"), ("calm", "auto")):
        return "on" if value else "off"
    if path == ("away_after_s",):
        return f"{value / 60:g}"
    return f"{value:g}"


def step(path, value, d):
    """Next/previous choice from the current value."""
    ch = next(f[3] for f in FIELDS if f[0] == path or f[0][:2] == path[:2] == ("monitor", "interval_s_by_profile"))
    if value is None:
        return ch[0]
    if isinstance(ch[0], str):  # a word setting: + / − move along the list (an unknown value starts at the first)
        i = ch.index(value) if value in ch else -1
        return ch[max(0, min(len(ch) - 1, i + (1 if d > 0 else -1)))] if i >= 0 else ch[0]
    if d > 0:
        return next((c for c in ch if c > value), ch[-1])
    return next((c for c in reversed(ch) if c < value), ch[0])


# ---------------- CPU of our own processes ----------------
class _FT(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.DWORD)]


_K32 = ctypes.windll.kernel32
_K32.OpenProcess.restype = ctypes.c_void_p
_K32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(_FT)] * 4
_K32.CloseHandle.argtypes = [ctypes.c_void_p]


def _cpu_s(pid):
    h = _K32.OpenProcess(0x1000, False, pid)
    if not h:
        return None
    try:
        a, b, k, u = _FT(), _FT(), _FT(), _FT()
        if not _K32.GetProcessTimes(h, a, b, k, u):
            return None
        return (((k.hi << 32) | k.lo) + ((u.hi << 32) | u.lo)) / 1e7
    finally:
        _K32.CloseHandle(h)


class CpuWatch:
    """% of one core used by the agent, the monitor and this console since the first call (longer = steadier)."""
    def __init__(self):
        self.start = {}

    def pids(self):
        st = core.read_json(core.STATE) or {}
        names, _ = core.process_snapshot()
        out = {"agent": st.get("pid"), "console": os.getpid(), "monitor": None}
        if "pcoptmonitor.exe" in names:
            out["monitor"] = _pid_of("pcoptmonitor.exe")
        return out

    def read(self):
        now, res = time.monotonic(), {}
        for who, pid in self.pids().items():
            c = _cpu_s(pid) if pid else None
            if c is None:
                res[who] = None
                continue
            t0, c0, p0 = self.start.get(who, (None, None, None))
            if p0 != pid:
                self.start[who] = (now, c, pid)
                res[who] = None
            else:
                res[who] = (c - c0) / max(now - t0, 1e-6) * 100 if now - t0 >= 3 else None
        return res


def monitor_cpu_logged():
    """(the monitor's own CPU in % of one core, {profile: seconds}) from the newest day summary: it runs as SYSTEM,
    so this user cannot read its process times directly. (None, {}) without a summary."""
    if not os.path.isdir(rep.CACHE):
        return None, {}
    for fn in sorted(os.listdir(rep.CACHE), reverse=True):
        c = rep._cache_read(fn[:10]) if fn.endswith(".json.gz") else None
        if not c:
            continue
        res = c[1].result()
        t = sum(r["time_s"] for r in res.values())
        cpu = sum(r["procs"].get("pcoptmonitor.exe", {}).get("cpu_avg", 0) * r["time_s"] for r in res.values())
        return (cpu / t if t else None), {p: r["time_s"] for p, r in res.items()}
    return None, {}


def monitor_samples(cfg, times) -> float:
    """Samples per second the monitor takes with cfg, averaged over the time spent in each profile (`times`, from
    monitor_cpu_logged): its CPU grows with this, so the ratio of two configs scales the measured CPU."""
    base = get(cfg, ("monitor", "interval_s")) or 10
    by = (cfg.get("monitor", {}).get("interval_s_by_profile") or {})
    total = sum(times.values())
    if not total:
        return 1 / base
    return sum(t / (by.get(p) or base) for p, t in times.items()) / total


def _pid_of(exe):
    snap = _K32.CreateToolhelp32Snapshot(0x2, 0)
    try:
        e = core._PE32()
        e.dwSize = ctypes.sizeof(core._PE32)
        ok = _K32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() == exe:
                return e.th32ProcessID
            ok = _K32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(e))
    finally:
        _K32.CloseHandle(snap)
    return None


_K32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
_K32.Process32FirstW.argtypes = _K32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


# ---------------- disk ----------------
def _unfiltered(path):
    """True if the file logs every process (idle ones included), i.e. it was written without thresholds."""
    with (gzip.open if path.endswith(".gz") else open)(path, "rt", encoding="utf-8", errors="replace") as f:
        head = [next(f, "") for _ in range(400)]
    return not any(",_rest_," in ln for ln in head) and sum(",0,0," in ln for ln in head) > 50


def calibration():
    """{"minutes": n, "rows": [[cpu_max, io_kbs, ws_mb], ...], "gz_ratio": r} from up to 60 minutes spread over an
    unfiltered day; built once, then read from logs/calibration.json.gz (a few tens of KB)."""
    try:
        with gzip.open(CALIB, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        pass
    for path in sorted(rep.day_files().values(), reverse=True):
        if not _unfiltered(path):
            continue
        by_min: dict = {}
        with (gzip.open if path.endswith(".gz") else open)(path, "rt", encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()[1:]
        for ln, r in zip(lines, rep._rows(lines)):
            if r["name"] != "_total_":
                by_min.setdefault(r["ts"], []).append(
                    ([float(r["cpu_max"]), float(r["io_read_kbs"]) + float(r["io_write_kbs"]), float(r["ws_mb"])], ln))
        mins = sorted(by_min)
        if len(mins) < 60:
            continue
        pick = mins[::max(len(mins) // 60, 1)][:60]
        sample = [x for m in pick for x, _ in by_min[m]]
        raw = "\n".join(ln for m in mins[-120:] for _, ln in by_min[m])  # 2 h of real rows, in file order
        ratio = len(gzip.compress(raw.encode(), 6)) / max(len(raw), 1)
        c = {"minutes": len(pick), "rows": [[round(a, 2), round(i, 1), round(w)] for a, i, w in sample],
             "gz_ratio": round(ratio, 3), "from": os.path.basename(path)}
        os.makedirs(core.LOGDIR, exist_ok=True)
        with gzip.open(CALIB, "wt", encoding="utf-8") as f:
            json.dump(c, f, separators=(",", ":"))
        return c
    return None


def disk_estimate(cfg, calib):
    """(raw MB/day, gz MB/day, max MB on disk for monitor files + summaries) for the thresholds in cfg."""
    if not calib:
        return None
    mc, mi, mw = (get(cfg, ("monitor", k)) or 0 for k in ("min_cpu_core_pct", "min_io_kbs", "min_ws_mb"))
    rows = sum(1 for a, i, w in calib["rows"] if a >= mc or i >= mi or w >= mw) / calib["minutes"]
    rows += 2  # _total_ and _rest_
    fe = get(cfg, ("monitor", "full_every_min"))
    if fe:  # snapshot minutes add the idle processes one by one
        rows += (len(calib["rows"]) / calib["minutes"] + 2 - rows) / fe
    raw = rows * BYTES_PER_ROW * 1440 / 1e6
    gz = raw * calib["gz_ratio"]
    keep = get(cfg, ("monitor", "keep_days")) or 14
    summ = (get(cfg, ("report", "keep_summary_days")) or 90) * SUMMARY_KB / 1000
    return raw, gz, raw + gz * (keep - 1) + summ


def disk_now():
    """MB used right now by the monitor files and the report summaries."""
    tot = 0
    for pat in (os.path.join(rep.MONDIR, "*"), os.path.join(rep.CACHE, "*"), CALIB):
        for f in glob.glob(pat):
            try:
                tot += os.path.getsize(f)
            except OSError:
                pass
    return tot / 1e6


# ---------------- save ----------------
def save(cfg):
    """Validates (same checks as the agent) and writes config.json, keeping config.json.bak. Returns an error
    string or None."""
    tmp = core.CONFIG + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    try:
        core.load_config(tmp)
    except (ValueError, KeyError) as e:
        os.remove(tmp)
        return f"not saved: {e}"
    shutil.copy2(core.CONFIG, core.CONFIG + ".bak")
    os.replace(tmp, core.CONFIG)
    return None


def demo_rows(n=5):
    """Random sample rows, for tests."""
    return [[random.random(), random.random() * 100, random.random() * 500] for _ in range(n)]
