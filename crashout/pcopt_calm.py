"""Calm background apps. While a profile with "calm": true runs (Game in the example config), some background apps get
below-normal priority and EcoQoS (Windows power throttling), so the game or the DAW wins every contest for a core;
when the profile ends they go back to normal priority and "Windows decides".
Which apps: the ones in cfg["calm"]["apps"] (always) plus, if cfg["calm"]["auto"], the ≤ 8 apps that cost the most CPU
in the monitor data (average with a 7-day half-life, so what you stop using fades out; in from 0.3 % of a core,
out under 0.15 %), minus cfg["calm"]["never"]. The automatic choice is made when a calm profile starts.
Never touched: processes of other users / Windows (C:\\Windows), a process playing audio (AudioSes.dll loaded:
Chrome's audio process, Spotify, Discord), a priority set by hand or by the app, the apps that trigger a profile,
Python (this agent, your scripts), the GPU overlay /
recording / tuning tools. Each process is touched once per calm period: an app that raises itself is not
fought. A process a calmed app starts during the period (a terminal of a calmed editor) gets its below-normal
priority from Windows: it is put back with the rest when the period ends, at once if it triggers a profile.
The touched pids are kept in calm.json, so an agent restart can put them back."""
import ctypes
import os
import time
from ctypes import wintypes as wt

import pcopt_core as core
import pcopt_win as win

FILE = os.path.join(core.HERE, "calm.json")
NORMAL, BELOW = 0x20, 0x4000
ACCESS = 0x0200 | 0x1000  # PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
POWER_THROTTLING = 4      # ProcessPowerThrottling
AUTO_MAX, AUTO_IN, AUTO_OUT, HALF_LIFE, DAYS = 8, 0.3, 0.15, 7.0, 28
NEVER_AUTO = {"python.exe", "pythonw.exe", "pcoptmonitor.exe", "conhost.exe", "openconsole.exe",
              "windowsterminal.exe", "explorer.exe", "audiodg.exe",
              # they work for the game itself: overlay, recording, GPU tuning / OSD
              "nvcontainer.exe", "nvdisplay.container.exe", "nvidia overlay.exe", "nvsphelper64.exe",
              "msiafterburner.exe", "rtss.exe", "rtsshooksloader64.exe"}


class _PPT(ctypes.Structure):
    _fields_ = [("Version", wt.ULONG), ("ControlMask", wt.ULONG), ("StateMask", wt.ULONG)]


_K32 = ctypes.windll.kernel32
_K32.OpenProcess.restype = ctypes.c_void_p
_K32.GetPriorityClass.argtypes = [ctypes.c_void_p]
_K32.SetPriorityClass.argtypes = [ctypes.c_void_p, wt.DWORD]
_K32.SetProcessInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
_K32.CloseHandle.argtypes = [ctypes.c_void_p]


def set_calm(pid: int, calm: bool):
    """Calms (or restores) one process: True if changed, False if left alone (not at normal priority), None if it
    cannot be opened (another user's or a protected process)."""
    h = _K32.OpenProcess(ACCESS, False, pid)
    if not h:
        return None
    try:
        cur = _K32.GetPriorityClass(h)
        if calm:
            if cur != NORMAL:
                return False
            if not _K32.SetPriorityClass(h, BELOW):
                return None
            s = _PPT(1, 1, 1)   # execution speed throttling on (EcoQoS)
        else:
            if cur == BELOW:
                _K32.SetPriorityClass(h, NORMAL)
            s = _PPT(1, 0, 0)   # back to "Windows decides"
        _K32.SetProcessInformation(h, POWER_THROTTLING, ctypes.byref(s), ctypes.sizeof(s))
        return True
    finally:
        _K32.CloseHandle(h)


def plays_audio(pid: int) -> bool:
    return "audioses.dll" in win.modules(pid)


def scores(calm_profiles=("audio", "game"), idle=("server",), days=DAYS, half_life=HALF_LIFE) -> dict:
    """{exe name: average CPU, % of one core} of the background apps, from the finished days of the monitor data,
    newer days weighing more. From the time in the calm profiles once there are 2 hours of it (what runs behind the
    game / DAW); before that from all the time in use (not Server) and only for processes present at least half of
    it, so an app used now and then in the foreground (a benchmark) does not count. idle: the away profile(s), left
    out like the time the agent was stopped."""
    import pcopt_report as rep
    today = time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d"))
    acc = {"calm": [{}, {}, 0.0], "use": [{}, {}, 0.0]}  # [cpu*dt by exe, seconds seen by exe, seconds in total]
    for day, path in rep.day_files().items():
        age = (today - time.mktime(time.strptime(day, "%Y-%m-%d"))) / 86400
        if age < 1 or age > days:
            continue
        w = 0.5 ** (age / half_life)
        a = rep._day_acc(path)
        for prof, t in a.tot.items():
            if prof in idle or prof == "agente_fermo":
                continue
            for k in ("calm", "use") if prof in calm_profiles else ("use",):
                num, seen, _ = acc[k]
                acc[k][2] += w * t[0]
                for name, p in a.procs.get(prof, {}).items():
                    if not name.startswith(("_", rep.SNAP)):
                        exe = name if name.endswith(".exe") else name + ".exe"
                        num[exe] = num.get(exe, 0.0) + w * p[0]
                        seen[exe] = seen.get(exe, 0.0) + w * p[2] * 60
    if acc["calm"][2] >= 7200:
        num, _, den = acc["calm"]
        return {k: v / den for k, v in num.items()}
    num, seen, den = acc["use"]
    return {k: v / den for k, v in num.items() if seen[k] >= den / 2} if den else {}


def openable(name: str, procs) -> bool:
    """True if a running process with this name can be calmed by this user (not Windows, not elevated)."""
    for pid, n in procs:
        if n == name:
            h = _K32.OpenProcess(ACCESS, False, pid)
            if h:
                _K32.CloseHandle(h)
                return True
    return False


def pick(sc: dict, prev, skip, ok=lambda n: True) -> list:
    """The automatic list: highest scores first, in from AUTO_IN, kept down to AUTO_OUT, at most AUTO_MAX."""
    out = []
    for s, n in sorted(((s, n) for n, s in sc.items() if n not in skip), reverse=True):
        if len(out) == AUTO_MAX or s < AUTO_OUT:
            break
        if (s >= AUTO_IN or n in prev) and ok(n):
            out.append(n)
    return out


def wanted(cfg: dict, profile: str) -> bool:
    return bool(cfg["profiles"].get(profile, {}).get("calm"))


class Calmer:
    def __init__(self, setter=set_calm, audio=plays_audio, scorer=scores):
        self.set, self.audio, self.scorer = setter, audio, scorer
        st = core.read_json(FILE) or {}
        self.left = {int(k): v for k, v in st.get("pids", {}).items()}  # from a previous agent run
        self.auto, self.denied = st.get("auto", []), set(st.get("denied", []))
        self.sc, self.scored = st.get("scores", {}), st.get("scored", "")
        self.done = {}      # pid -> exe name, calmed by us
        self.kids = {}      # pid -> exe name, started by a calmed process during the period: Windows gives them the
        #                     parent's below-normal priority, so they are put back with the rest
        self.known = None   # pids of the previous poll of the period (None: no period, or no parent pids)
        self.tried = set()  # (pid, name) already looked at in this calm period
        self.active = False
        self.period = set()  # exe names calmed since the last take_period() (the agent logs them per profile)

    def _save(self):
        top = dict(sorted(self.sc.items(), key=lambda x: -x[1])[:20])
        core.write_json(FILE, {"pids": {str(k): v for k, v in {**self.kids, **self.done}.items()}, "auto": self.auto,
                               "denied": sorted(self.denied), "scores": {k: round(v, 3) for k, v in top.items()},
                               "scored": self.scored})

    def _skip(self, cfg, procs) -> set:
        """Names the automatic list must not hold."""
        c = cfg.get("calm", {})
        s = NEVER_AUTO | self.denied | {x.lower() for x in c.get("never", []) + c.get("apps", [])}
        trig = tuple(x.lower() for r in cfg["rules"] for x in r.get("prefix", []))
        for pid, name in procs:
            path = core._PATHS.get((pid, name)) or ""
            if path.startswith("c:\\windows\\") or (trig and name.startswith(trig)):
                s.add(name)
        return s

    def _choose(self, cfg, procs):
        if not cfg.get("calm", {}).get("auto", True):
            self.auto = []
            return
        today = time.strftime("%Y-%m-%d")
        if self.scored != today:
            try:
                self.sc, self.scored = self.scorer([p for p in cfg["profiles"] if wanted(cfg, p)],
                                                   [cfg.get("away_profile", "server")]), today
            except Exception:  # noqa: BLE001  (no monitor data: manual list only)
                self.sc = {}
        self.auto = pick(self.sc, self.auto, self._skip(cfg, procs), lambda n: openable(n, procs))

    def apps(self, cfg) -> tuple:
        c = cfg.get("calm", {})
        never = {x.lower() for x in c.get("never", [])}
        return tuple(x for x in [a.lower() for a in c.get("apps", [])] + self.auto if x not in never)

    def _children(self, procs, parents, protect) -> bool:
        """Notes the processes started since the previous poll by a calmed process (or by one of its children):
        they inherited below-normal priority. One that triggers a profile is put back at once. True if changed."""
        now = {pid for pid, _ in procs}
        if self.known is None:  # first poll of the period: children already running did not inherit anything
            self.known = now
            return False
        new = [(pid, n) for pid, n in procs if pid not in self.known and pid not in self.done]
        self.known = now
        changed, grew = False, True
        while grew:  # a child's child started in the same poll
            grew = False
            for pid, n in new:
                if pid not in self.kids and (parents.get(pid) in self.done or parents.get(pid) in self.kids):
                    self.kids[pid], grew, changed = n, True, True
        for pid, n in list(self.kids.items()):
            if protect and n.startswith(protect) and pid in now:
                self.set(pid, False)
                del self.kids[pid]
        return changed

    def _put_back_kids(self, alive) -> None:
        for pid, name in self.kids.items():
            if alive.get(pid) == name:
                self.set(pid, False)
        self.kids, self.known = {}, None

    def step(self, cfg: dict, profile: str, procs: list, parents: dict | None = None) -> int:
        """procs: [(pid, lower-case exe name)] of this poll; parents: {pid: parent pid} of the same snapshot (None:
        children of calmed apps are not followed). Returns how many processes are calmed now."""
        on = wanted(cfg, profile)
        alive = dict(procs)
        changed = False
        if on and not self.active:
            self._choose(cfg, procs)
            changed = True
        self.active = on
        apps = self.apps(cfg) if on else ()
        if self.left:  # put back what a previous run left calmed, or adopt it if still wanted
            for pid, name in self.left.items():
                if alive.get(pid) == name:
                    if apps and name.startswith(apps):
                        self.done[pid] = name
                        self.period.add(name)
                        self.tried.add((pid, name))
                    else:
                        self.set(pid, False)
            self.left, changed = {}, True
        if not apps:
            if self.done or self.kids:
                for pid, name in self.done.items():
                    if alive.get(pid) == name:
                        self.set(pid, False)
                self._put_back_kids(alive)
                self.done, changed = {}, True
            self.tried.clear()
            self.known = None
        else:
            protect = tuple(x.lower() for r in cfg["rules"] for x in r.get("prefix", []))
            denied = False
            for key in procs:
                if key in self.tried:
                    continue
                self.tried.add(key)
                pid, name = key
                if not name.startswith(apps) or (protect and name.startswith(protect)) or self.audio(pid):
                    continue
                r = self.set(pid, True)
                if r:
                    self.done[pid], changed = name, True
                    self.period.add(name)
                elif r is None and name in self.auto and not any(n == name for n in self.done.values()):
                    self.denied.add(name)
                    denied = True
            if denied:  # a protected process took a place in the automatic list: choose again without it
                self.auto = [n for n in self.auto if n not in self.denied]
                self._choose(cfg, procs)
                self.tried = {k for k in self.tried if k[1] not in self.auto}
                changed = True
            self.tried &= set(procs)
            if parents is not None:
                changed = self._children(procs, parents, protect) or changed
            gone = [p for p, n in self.done.items() if alive.get(p) != n]
            for p in gone:
                del self.done[p]
            ended = [p for p, n in self.kids.items() if alive.get(p) != n]
            for p in ended:
                del self.kids[p]
            changed = changed or bool(gone) or bool(ended)
        if changed:
            self._save()
        return len(self.done)

    def take_period(self) -> list:
        """Sorted exe names calmed since the previous call, then forgotten."""
        out, self.period = sorted(self.period), set()
        return out

    def release(self, procs: list) -> None:
        """Puts every calmed process back (agent exit)."""
        alive = dict(procs)
        for pid, name in self.done.items():
            if alive.get(pid) == name:
                self.set(pid, False)
        self._put_back_kids(alive)
        self.done = {}
        self._save()
