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
SIGNALS = ("asio", "fullscreen_gpu", "vram_headless")  # what pcopt_learn recognises apps by (texts there)
LIVE = ("call", "recording", "render", "media", "download", "remote", "battery")  # pcopt_live, read every poll
STAY = "stay"  # a live signal's target: not a profile, it keeps the away profile from starting
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
HOURS_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
MODES = ("act", "observe")  # observe: profiles are recognised and logged, nothing on the PC is changed
PROFILE_RE = re.compile(r"^[a-z_]{1,20}$")  # the monitor writes profile names into its CSV: same pattern there


def _num(v, where: str, lo: float, hi: float) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ValueError(f"config: {where}={v!r} must be a number from {lo:g} to {hi:g}")


def load_config(path: str = CONFIG) -> dict:
    """Reads and validates config.json; any problem raises ValueError / KeyError with what is wrong."""
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    return check_config(cfg)


def check_config(cfg) -> dict:
    """The checks of load_config on a config already in memory (a draft, a proposal applied): returns it, or raises
    ValueError with what is wrong (also for a wrong type anywhere, so a bad draft never becomes a crash)."""
    if not isinstance(cfg, dict):
        raise ValueError("config: not a JSON object")
    try:
        return _check(cfg)
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"config: missing or wrong type: {type(e).__name__} {e}") from None


def _check(cfg: dict) -> dict:
    if not isinstance(cfg["profiles"], dict) or not cfg["profiles"]:
        raise ValueError("config: profiles must be an object with at least one profile")
    names = set(cfg["profiles"])
    for p, prof in cfg["profiles"].items():
        if not isinstance(prof, dict):
            raise ValueError(f"config: profile {p!r} must be an object")
        lab = prof.get("label")
        if not isinstance(lab, str) or not 1 <= len(lab) <= 40 or not lab.isprintable():
            raise ValueError(f"config: label of {p!r} must be text of 1-40 characters")
        if p == STAY:
            raise ValueError(f"config: {STAY!r} cannot be a profile name (it is the target that keeps the PC awake)")
        if not PROFILE_RE.match(p):
            raise ValueError(f"config: profile name {p!r} must be 1-20 lower-case letters or _")
        if prof.get("plan") is not None and not GUID_RE.fullmatch(str(prof["plan"])):
            raise ValueError(f"config: plan of {p!r} is not a power plan GUID (leave it out: the plan is not touched)")
        if not isinstance(prof.get("calm", False), bool):
            raise ValueError(f"config: calm of {p!r} must be true or false")
        _num(prof.get("priority"), f"profiles.{p}.priority", -1000, 1000)
    if cfg.get("mode", "act") not in MODES:
        raise ValueError(f"config: mode={cfg['mode']!r} must be one of {', '.join(MODES)}")
    sig = cfg.get("signals", {})
    if not isinstance(sig, dict):
        raise ValueError("config: signals must be an object {signal: profile or null}")
    for s, p in sig.items():
        if s not in SIGNALS + LIVE:
            raise ValueError(f"config: unknown signal {s!r} (known: {', '.join(SIGNALS + LIVE)})")
        if p is not None and p not in names and not (s in LIVE and p == STAY):
            raise ValueError(f"config: signal {s!r} goes to {p!r}, which is not a profile (null turns it off"
                             + (', "stay" keeps the PC from the away profile)' if s in LIVE else ")"))
    for key in ("default_profile", "away_profile"):
        if cfg[key] not in names:
            raise ValueError(f"config: {key}={cfg[key]!r} is not a profile")
    if not isinstance(cfg["rules"], list):
        raise ValueError("config: rules must be a list")
    for r in cfg["rules"]:
        if not isinstance(r, dict) or r.get("profile") not in names:
            raise ValueError(f"config: rule for unknown profile {r.get('profile') if isinstance(r, dict) else r!r}")
        for k, n in (("prefix", 80), ("path", 260), ("hours", 11), ("days", 3)):
            _texts(r.get(k, []), f"rule {k} of {r['profile']!r}", n)
        for h in r.get("hours", []):
            if not isinstance(h, str) or not HOURS_RE.match(h):
                raise ValueError(f"config: rule hours {h!r} must look like \"21:00-23:30\"")
        for d in r.get("days", []):
            if d not in DAYS:
                raise ValueError(f"config: rule day {d!r} must be one of {', '.join(DAYS)}")
        if not any(r.get(k) for k in ("prefix", "path", "hours", "days")):
            raise ValueError(f"config: a rule for {r['profile']!r} needs prefix, path, hours or days")
    for keys, lo, hi, required in BOUNDS:
        v = cfg
        for k in keys:
            v = v.get(k) if isinstance(v, dict) else None
        if v is None and not required:
            continue
        _num(v, ".".join(keys), lo, hi)
    by = cfg.get("monitor", {}).get("interval_s_by_profile") or {}
    if not isinstance(by, dict):
        raise ValueError("config: monitor.interval_s_by_profile must be an object {profile: seconds}")
    for p, v in by.items():
        _num(v, f"monitor.interval_s_by_profile.{p}", 1, 600)
    for sect, lists, flag in (("calm", ("apps", "never"), "auto"), ("learn", ("never",), "on")):
        c = cfg.get(sect, {})
        if not isinstance(c, dict):
            raise ValueError(f"config: {sect} must be an object")
        for k in lists:
            _texts(c.get(k, []), f"{sect}.{k}", 80)
        if c.get(flag, 1) not in (0, 1):  # 0 / 1 or false / true
            raise ValueError(f"config: {sect}.{flag} must be 0 / 1 (off / on)")
    notes = cfg.get("notes", {})
    if not isinstance(notes, dict):
        raise ValueError("config: notes must be an object of lists")
    for k, v in notes.items():
        _texts(v, f"notes.{k}", 2000)
    return cfg


def _texts(v, where: str, longest: int) -> None:
    """A list of texts, each 1..longest characters."""
    if not isinstance(v, list) or not all(isinstance(x, str) and 0 < len(x) <= longest for x in v):
        raise ValueError(f"config: {where} must be a list of texts (up to {longest} characters each)")


def acting(cfg: dict) -> bool:
    """False in observe mode (no plan, calm or service change). A config without "mode" acts, as before."""
    return cfg.get("mode", "act") == "act"


def plan_of(cfg: dict, profile) -> str | None:
    """Lower-case plan GUID of a profile, or None: no plan set (the plan is left as it is) or no such profile."""
    g = cfg["profiles"].get(profile, {}).get("plan")
    return g.lower() if g else None


def in_hours(r: dict, when) -> bool:
    """True if the rule has no "hours" / "days", or `when` (time.struct_time) falls in them. "22:00-02:00" runs
    past midnight; its days are the days it starts on."""
    days, hours = r.get("days") or [], r.get("hours") or []
    wd, m = when.tm_wday, when.tm_hour * 60 + when.tm_min
    if not hours:
        return not days or DAYS[wd] in days
    for h in hours:
        a, b = (int(x[:2]) * 60 + int(x[3:]) for x in h.split("-"))
        if a <= b:
            if a <= m < b and (not days or DAYS[wd] in days):
                return True
        elif (m >= a and (not days or DAYS[wd] in days)) or (m < b and (not days or DAYS[wd - 1] in days)):
            return True
    return False


def match_profiles(cfg: dict, names: set, paths: set = frozenset(), when=None) -> dict:
    """profile -> sorted reasons that trigger it. A rule matches lower-case exe names by "prefix" and/or full
    lower-case image paths by "path" (folder prefixes, e.g. game libraries); "hours" / "days" limit it to those
    times, and a rule with only hours / days starts its profile in them (reason "time 21:00-23:30")."""
    out: dict = {}
    when = when or time.localtime()
    for r in cfg["rules"]:
        if not in_hours(r, when):
            continue
        pre = tuple(p.lower() for p in r.get("prefix", ()))
        hit = {n for n in names if pre and n.startswith(pre)}
        dirs = tuple(d.lower().rstrip("\\") + "\\" for d in r.get("path", ()))
        hit |= {os.path.basename(p) for p in paths if dirs and p.startswith(dirs)}
        if not pre and not dirs and (r.get("hours") or r.get("days")):
            hit = {"time " + (", ".join(r.get("hours") or []) or ", ".join(r.get("days")))}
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
    held = set(active) | {p for p, t in last_seen.items() if now - t < cfg["hold_s"]}  # active ones even at hold 0
    held &= cfg["profiles"].keys()  # a profile removed from the config while it was held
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
LAST_PARENTS: dict = {}  # pid -> parent pid, same snapshot (calm: children of a calmed app)


def process_snapshot(with_paths: bool = False) -> tuple[set, set]:
    """(lower-case exe names, lower-case full image paths). Paths only if with_paths; processes this user cannot
    open (system/protected ones) have no path, which is fine: game and app processes run as the user. Paths are
    looked up once per process (pid + name, so a reused pid is looked up again), not on every poll."""
    snap = _K32.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        raise OSError("CreateToolhelp32Snapshot failed")
    names, procs, parents = set(), [], {}
    try:
        e = _PE32()
        e.dwSize = ctypes.sizeof(_PE32)
        ok = _K32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            n = e.szExeFile.lower()
            names.add(n)
            procs.append((e.th32ProcessID, n))
            parents[e.th32ProcessID] = e.th32ParentProcessID
            ok = _K32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _K32.CloseHandle(snap)
    global LAST_PROCS, LAST_PARENTS
    LAST_PROCS, LAST_PARENTS = procs, parents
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


BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
HIGH = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
# Windows' own plans: powercfg prints their names in the language of Windows, the console shows them in English
BUILTIN_PLANS = {BALANCED: "Balanced", HIGH: "High performance",
                 "a1841308-3541-4fab-bc81-f71556f20b4a": "Power saver",
                 "e9a42b02-d5df-448d-aa00-03f14749eb61": "Ultimate performance",
                 "ded574b5-45a0-4f42-8737-46345c09c238": "Ultimate performance"}
_PLAN_LINE = re.compile(r"(" + GUID_RE.pattern + r")\s+\((.+?)\)", re.I)


def _powercfg(*args) -> str:
    try:
        return subprocess.run(["powercfg", *args], capture_output=True, text=True, timeout=10,
                              creationflags=NO_WINDOW, errors="replace").stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def english_names(found: dict, local=None) -> dict:
    """found {guid: name as powercfg prints it}: Windows' own plans get their English name, and so does a copy of
    one that still has its name (Windows names a copy like the original). local: {localised name: English name} of
    the built-in plans that are not in `found` (read with powercfg /q, which also knows hidden plans)."""
    tr = dict(local or {})
    for g, n in found.items():
        if g in BUILTIN_PLANS:
            tr.setdefault(n, BUILTIN_PLANS[g])
    return {g: BUILTIN_PLANS.get(g) or tr.get(n, n) for g, n in found.items()}


def plan_names() -> dict:
    """{plan GUID: name} of the power plans on this PC, Windows' own in English."""
    out = {m.group(1).lower(): m.group(2) for m in map(_PLAN_LINE.search, _powercfg("/list").splitlines()) if m}
    local = {}
    if any(n not in BUILTIN_PLANS.values() for g, n in out.items() if g not in BUILTIN_PLANS):
        for g, en in BUILTIN_PLANS.items():  # copies with a localised name: what is that name for each original?
            if g not in out:
                m = _PLAN_LINE.search(_powercfg("/q", g).split("\n", 1)[0])
                if m:
                    local.setdefault(m.group(2), en)
    return english_names(out, local)


def copy_plan(base: str, name: str) -> str:
    """Creates a new power plan as a copy of `base` (no administrator rights needed), named `name`; returns its
    GUID. Raises RuntimeError if Windows refuses."""
    out = _powercfg("/duplicatescheme", base)
    m = GUID_RE.search(out)
    if not m:
        raise RuntimeError(f"powercfg /duplicatescheme {base}: {out.strip() or 'no answer'}")
    g = m.group(0).lower()
    _powercfg("/changename", g, name)
    return g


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
