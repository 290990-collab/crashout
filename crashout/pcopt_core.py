"""Shared pieces of the PC optimizer: config, process snapshot, profile decision, state files."""
import ctypes
import json
import os
import re
import subprocess
import time
from ctypes import wintypes as wt

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
STATE = os.path.join(HERE, "state.json")        # written by the agent
OVERRIDE = os.path.join(HERE, "override.json")  # written by the TUI: {"profile": "<name>"} or absent = auto
LOGDIR = os.path.join(HERE, "logs")
TRANSITIONS = os.path.join(LOGDIR, "transitions.jsonl")
NO_WINDOW = 0x08000000
GUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)


# number bounds: (path, low, high, required). The monitor (PcOptMonitor.cs) checks its "monitor" values with the
# same bounds, so a config the console saves is never one the monitor would reject.
BOUNDS = [
    (("poll_s",), 0.5, 60, True),
    (("hold_s",), 0, 86400, True),
    (("away_after_s",), 10, 86400, True),
    (("monitor", "interval_s"), 1, 600, True),
    (("monitor", "min_cpu_core_pct"), 0, 10000, True),
    (("monitor", "min_io_kbs"), 0, 1e7, True),
    (("monitor", "min_ws_mb"), 0, 1e7, False),
    (("monitor", "keep_days"), 1, 90, True),
    (("monitor", "full_every_min"), 0, 1440, False),
    (("alerts", "every_min"), 0, 10080, False),
    (("report", "keep_summary_days"), 1, 3650, False),
]
PROFILE_RE = re.compile(r"^[a-z_]{1,20}$")  # the monitor writes profile names into its CSV: same pattern there


def _num(v, where: str, lo: float, hi: float) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError(f"config: {where}={v!r} must be a number from {lo:g} to {hi:g}")


def load_config(path: str = CONFIG) -> dict:
    """Reads and validates config.json; any problem raises ValueError / KeyError with what is wrong."""
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    names = set(cfg["profiles"])
    for p, prof in cfg["profiles"].items():
        if not PROFILE_RE.match(p):
            raise ValueError(f"config: profile name {p!r} must be 1-20 lower-case letters or _")
        if not GUID_RE.fullmatch(str(prof.get("plan", ""))):
            raise ValueError(f"config: plan of {p!r} is not a power plan GUID")
        _num(prof.get("priority"), f"profiles.{p}.priority", -1000, 1000)
    for key in ("default_profile", "away_profile"):
        if cfg[key] not in names:
            raise ValueError(f"config: {key}={cfg[key]!r} is not a profile")
    for r in cfg["rules"]:
        if r["profile"] not in names:
            raise ValueError(f"config: rule for unknown profile {r['profile']!r}")
    for keys, lo, hi, required in BOUNDS:
        v = cfg
        for k in keys:
            v = v.get(k) if isinstance(v, dict) else None
        if v is None and not required:
            continue
        _num(v, ".".join(keys), lo, hi)
    for p, v in (cfg.get("monitor", {}).get("interval_s_by_profile") or {}).items():
        _num(v, f"monitor.interval_s_by_profile.{p}", 1, 600)
    return cfg


def match_profiles(cfg: dict, names: set, paths: set = frozenset()) -> dict:
    """profile -> sorted process names that trigger it. A rule matches lower-case exe names by "prefix" and/or full
    lower-case image paths by "path" (folder prefixes, e.g. game libraries)."""
    out: dict = {}
    for r in cfg["rules"]:
        pre = tuple(p.lower() for p in r.get("prefix", ()))
        hit = {n for n in names if pre and n.startswith(pre)}
        dirs = tuple(d.lower().rstrip("\\") + "\\" for d in r.get("path", ()))
        hit |= {os.path.basename(p) for p in paths if dirs and p.startswith(dirs)}
        if hit:
            out.setdefault(r["profile"], set()).update(hit)
    return {p: sorted(v) for p, v in out.items()}


def needs_paths(cfg: dict) -> bool:
    return any(r.get("path") for r in cfg["rules"])


def decide(cfg: dict, active: set, last_seen: dict, now: float, away: bool, override: str | None = None) -> str:
    """Profile to be in. `active`: profiles whose processes run now. `last_seen` (profile -> last time active) is
    updated in place: a profile stays in force for hold_s after its last process closed. Highest priority wins;
    with nothing active: away_profile if nobody used the PC for away_after_s, else default_profile."""
    for p in active:
        last_seen[p] = now
    if override is not None:
        if override not in cfg["profiles"]:
            raise ValueError(f"override to unknown profile {override!r}")
        return override
    held = {p for p, t in last_seen.items() if now - t < cfg["hold_s"]}
    if held:
        return max(held, key=lambda p: cfg["profiles"][p]["priority"])
    return cfg["away_profile"] if away else cfg["default_profile"]


# ---------------- Windows helpers ----------------
class _PE32(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
                ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                ("szExeFile", ctypes.c_wchar * 260)]


_K32 = ctypes.windll.kernel32
_K32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
_K32.CloseHandle.argtypes = [ctypes.c_void_p]
_K32.LocalFree.argtypes = [ctypes.c_void_p]
_K32.Process32FirstW.argtypes = _K32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


_K32.OpenProcess.restype = ctypes.c_void_p
_K32.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]


_PATHS: dict = {}  # (pid, exe name) -> lower-case image path or None: a process's path never changes
LAST_PROCS: list = []  # [(pid, lower-case exe name)] of the latest snapshot (the agent's calm step uses it)


def process_snapshot(with_paths: bool = False) -> tuple[set, set]:
    """(lower-case exe names, lower-case full image paths). Paths only if with_paths; processes this user cannot
    open (system/protected ones) have no path, which is fine: game and app processes run as the user. Paths are
    looked up once per process (pid + name, so a reused pid is looked up again), not on every poll."""
    snap = _K32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise OSError("CreateToolhelp32Snapshot failed")
    names, procs = set(), []
    try:
        e = _PE32()
        e.dwSize = ctypes.sizeof(_PE32)
        ok = _K32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            n = e.szExeFile.lower()
            names.add(n)
            procs.append((e.th32ProcessID, n))
            ok = _K32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _K32.CloseHandle(snap)
    global LAST_PROCS
    LAST_PROCS = procs
    paths = set()
    if with_paths:
        buf = ctypes.create_unicode_buffer(1024)
        alive = set(procs)
        for key in procs:
            if key not in _PATHS:
                _PATHS[key] = None
                h = _K32.OpenProcess(0x1000, False, key[0])  # PROCESS_QUERY_LIMITED_INFORMATION
                if h:
                    try:
                        n = wt.DWORD(len(buf))
                        if _K32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                            _PATHS[key] = buf.value.lower()
                    finally:
                        _K32.CloseHandle(h)
            if _PATHS[key]:
                paths.add(_PATHS[key])
        for key in [k for k in _PATHS if k not in alive]:  # forget processes that ended
            del _PATHS[key]
    return names, paths


class _LII(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def idle_seconds() -> float:
    """Seconds since the last keyboard/mouse input in this session."""
    li = _LII(ctypes.sizeof(_LII), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        raise OSError("GetLastInputInfo failed")
    return ((_K32.GetTickCount() - li.dwTime) & 0xFFFFFFFF) / 1000.0


class _GUID(ctypes.Structure):
    _fields_ = [("d1", wt.DWORD), ("d2", wt.WORD), ("d3", wt.WORD), ("d4", ctypes.c_ubyte * 8)]


def active_plan() -> str:
    """Active power plan GUID, lower case. Read through powrprof (no process started: the agent asks every poll);
    powercfg only if that call fails."""
    try:
        pp = ctypes.windll.powrprof
        ptr = ctypes.POINTER(_GUID)()
        if pp.PowerGetActiveScheme(None, ctypes.byref(ptr)) == 0:
            try:
                g = ptr.contents
                tail = bytes(g.d4).hex()
                return f"{g.d1:08x}-{g.d2:04x}-{g.d3:04x}-{tail[:4]}-{tail[4:]}"
            finally:
                _K32.LocalFree(ptr)
    except OSError:
        pass
    r = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, creationflags=NO_WINDOW)
    m = GUID_RE.search(r.stdout)
    if not m:
        raise RuntimeError(f"powercfg /getactivescheme: {r.stdout.strip()} {r.stderr.strip()}")
    return m.group(0).lower()


def set_plan(guid: str) -> None:
    r = subprocess.run(["powercfg", "/setactive", guid], capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(f"powercfg /setactive {guid} failed: {r.stdout.strip()} {r.stderr.strip()}")


def plan_names() -> dict:
    r = subprocess.run(["powercfg", "/list"], capture_output=True, text=True, creationflags=NO_WINDOW)
    out = {}
    for line in r.stdout.splitlines():
        m = re.search(r"(" + GUID_RE.pattern + r")\s+\((.+?)\)", line, re.I)
        if m:
            out[m.group(1).lower()] = m.group(2)
    return out


# ---------------- state files ----------------
def write_json(path: str, obj) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    for i in range(5):  # a reader (monitor, panel) holding the file open makes the replace fail for a moment
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if i == 4:
                raise
            time.sleep(0.05)


def read_json(path: str):
    """None if the file does not exist; a corrupt file raises."""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def log_transition(entry: dict) -> None:
    os.makedirs(LOGDIR, exist_ok=True)
    if os.path.exists(TRANSITIONS) and os.path.getsize(TRANSITIONS) > 1 << 20:
        os.replace(TRANSITIONS, TRANSITIONS + ".1")
    with open(TRANSITIONS, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def recent_transitions(n: int = 8) -> list:
    try:
        with open(TRANSITIONS, encoding="utf-8") as f:
            lines = f.readlines()[-n:]
    except FileNotFoundError:
        return []
    return [json.loads(x) for x in lines if x.strip()]


def now_s() -> float:
    return time.time()
