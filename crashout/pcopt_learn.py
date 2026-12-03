"""Learns the profile of an app from what it does, so a DAW, game or local AI app installed later is recognised
without adding its name by hand. Three signals, each mapped to a profile by cfg["signals"] (or off with null):
- asio:           the foreground app has an ASIO driver loaded (every DAW does while its audio engine runs);
- fullscreen_gpu: the foreground app fills its screen without a title bar and keeps the GPU 3D engine ≥ 25 % busy;
- vram_headless:  an app without a window holds ≥ 3 GB of video memory and keeps the GPU ≥ 10 % busy (Windows
                  counts CUDA work on the 3D engine, so the missing window is what tells a model server from a game).
Without "signals" in the config they go to audio / game / ai, as before, when those profiles exist. A learned app
keeps its signal: mapping the signal to another profile moves its apps too, null turns them off.
GPU and screen signals must hold for two checks in a row (10 s apart). Apps already matched by config.json, Windows'
own programs and the names in cfg["learn"]["never"] are never learned; a learned app is matched by its exe name like
the config ones, but only while it is really in use: an asio / fullscreen_gpu app while it has a visible window
(not a helper left in the background), a vram_headless app while it holds ≥ 1 GB of video memory (a model is
loaded). Forgotten after
60 days unseen. It also notes when each config app was last seen, so the
Profiles tab can point at the ones that are no longer used. State in learned.json (agent only)."""
import os
import time

import pcopt_core as core
import pcopt_win as win

FILE = os.path.join(core.HERE, "learned.json")
GPU_EVERY = 10
SEEN_EVERY = 60
FORGET_S = 60 * 86400
GAME_3D, AI_GPU, AI_MEM = 25.0, 10.0, 3 * 2**30
SKIP = {"explorer.exe", "dwm.exe", "python.exe", "pythonw.exe", "conhost.exe", "windowsterminal.exe",
        "openconsole.exe", "applicationframehost.exe", "shellexperiencehost.exe", "searchhost.exe",
        "startmenuexperiencehost.exe", "textinputhost.exe", "lockapp.exe", "systemsettings.exe", "taskmgr.exe",
        "cmd.exe", "powershell.exe", "pwsh.exe", "pcoptmonitor.exe", "code.exe", "chrome.exe", "msedge.exe",
        "firefox.exe", "vlc.exe", "mpv.exe", "mpc-hc64.exe", "mpc-be64.exe", "potplayermini64.exe",
        "potplayer.exe", "kodi.exe", "plex.exe", "obs64.exe"}  # video players / streaming use the 3D engine too
WHY = {"asio": "loads an ASIO audio driver", "fullscreen_gpu": "fills the screen and keeps the GPU busy",
       "vram_headless": "works the GPU with GBs of video memory and no window"}  # by signal (core.SIGNALS)
DEFAULT_MAP = {"asio": "audio", "fullscreen_gpu": "game", "vram_headless": "ai"}
_OLD = {p: s for s, p in DEFAULT_MAP.items()}  # learned.json written before signals: profile -> signal


def signal_map(cfg) -> dict:
    """{signal: profile or None (off)}. A signal missing from cfg["signals"] keeps its default, if that profile
    exists; a profile removed from the config turns its signal off."""
    own = cfg.get("signals") or {}
    out = {}
    for s in core.SIGNALS:
        p = own[s] if s in own else DEFAULT_MAP[s]
        out[s] = p if p in cfg["profiles"] else None
    return out


def signal_of(a: dict):
    """The signal a learned app was learned by (older entries only have the profile)."""
    return a.get("signal") or _OLD.get(a.get("profile"))


def profile_of(cfg, a: dict):
    """The profile a learned app counts for now, None if its signal is off."""
    return signal_map(cfg).get(signal_of(a))


def enabled(cfg) -> bool:
    return bool(cfg.get("learn", {}).get("on", 1))


class Learner:
    def __init__(self, gpu="auto"):
        st = core.read_json(FILE) or {}
        self.apps = st.get("apps", {})          # exe -> {"profile", "since", "seen", "why"}
        self.rules_seen = st.get("rules_seen", {})  # config prefix -> last time a running process matched it
        self.start = st.get("start") or time.time()
        win.dpi_aware()  # window and screen sizes in real pixels, also at 125 % / 150 % scaling
        if gpu == "auto":
            try:
                gpu = win.Gpu()
            except OSError:
                gpu = None
        self.gpu, self.g, self.asio = gpu, {}, win.asio_dlls()
        self.hits = {}                    # (pid, name, profile) -> checks in a row
        self.fg, self.fg_since, self.next_asio = None, 0.0, 0.0
        self.next_gpu = self.next_seen = 0.0
        self.dirty, self.saved_at = not st, 0.0

    # ---- state ----
    def rules(self, cfg) -> list:
        """The learned apps as config-style rules, to add to cfg["rules"] when matching (signals turned off: none)."""
        by = {}
        for exe, a in self.apps.items():
            p = profile_of(cfg, a)
            if p:
                by.setdefault(p, []).append(exe)
        return [{"profile": p, "prefix": sorted(v)} for p, v in sorted(by.items())]

    def active_rules(self, cfg, procs) -> list:
        """Like rules(), only the learned apps that count now: asio / fullscreen_gpu ones with a visible window,
        vram_headless ones with ≥ 1 GB of video memory."""
        pids = {}
        for pid, n in procs:
            if n in self.apps:
                pids.setdefault(n, []).append(pid)
        by, shown = {}, None
        for n, ps in pids.items():
            prof = profile_of(cfg, self.apps[n])
            if not prof:
                continue
            if signal_of(self.apps[n]) == "vram_headless":
                ok = any(self.g.get(p, (0, 0, 0))[2] >= 2**30 for p in ps)
            else:
                shown = win.windowed_pids() if shown is None else shown
                ok = any(p in shown for p in ps)
            if ok:
                by.setdefault(prof, []).append(n)
        return [{"profile": p, "prefix": sorted(v)} for p, v in sorted(by.items())]

    def save(self, now, force=False):
        if self.dirty and (force or now - self.saved_at >= 3600):
            core.write_json(FILE, {"apps": self.apps, "rules_seen": self.rules_seen, "start": self.start})
            self.dirty, self.saved_at = False, now

    def _known(self, cfg, pid, name) -> bool:
        if name in SKIP or name in self.apps or name in cfg.get("learn", {}).get("never", []):
            return True
        for r in cfg["rules"]:
            if any(name.startswith(x.lower()) for x in r.get("prefix", [])):
                return True
        path = core._PATHS.get((pid, name)) or ""
        return path.startswith("c:\\windows\\") or any(path.startswith(x.lower()) for r in cfg["rules"]
                                                       for x in r.get("path", []))

    def _learn(self, name, signal, profile, now):
        self.apps[name] = {"signal": signal, "profile": profile, "since": now, "seen": now, "why": WHY[signal]}
        self.dirty = True
        self.save(now, force=True)
        return name, profile, signal

    def _twice(self, key, ok, seen):
        if ok:
            seen.add(key)
            self.hits[key] = self.hits.get(key, 0) + 1
            return self.hits[key] >= 2
        return False

    # ---- one agent poll ----
    def step(self, cfg, procs, now) -> list:
        """procs: [(pid, exe name)]. Returns [(exe, profile, signal)] learned in this poll; a signal turned off in
        the config is not looked for."""
        out = []
        for name in cfg.get("learn", {}).get("never", []):
            if self.apps.pop(name, None):
                self.dirty = True
        names = dict(procs)
        if now >= self.next_seen:
            self.next_seen = now + SEEN_EVERY
            running = set(names.values())
            for exe in running & self.apps.keys():
                self.apps[exe]["seen"] = now
            for r in cfg["rules"]:
                for x in r.get("prefix", []):
                    if any(n.startswith(x.lower()) for n in running):
                        self.rules_seen[x] = now
            for exe in [e for e, a in self.apps.items() if now - a["seen"] > FORGET_S]:
                del self.apps[exe]
            self.dirty = True
        gpu_new = self.gpu is not None and now >= self.next_gpu
        if gpu_new:  # also with learning off: learned AI apps count only while they hold video memory
            self.g, self.next_gpu = self.gpu.collect(), now + GPU_EVERY
        sig = signal_map(cfg)
        if enabled(cfg):
            seen = set()
            fg = win.foreground()
            if fg:
                hwnd, pid = fg
                name = names.get(pid)
                if (pid, name) != self.fg:
                    self.fg, self.fg_since, self.next_asio = (pid, name), now, now
                if name and not self._known(cfg, pid, name):
                    if sig["asio"] and self.asio and now >= self.next_asio and now - self.fg_since <= 120:
                        self.next_asio = now + GPU_EVERY
                        if win.modules(pid) & self.asio:
                            out.append(self._learn(name, "asio", sig["asio"], now))
                    if sig["fullscreen_gpu"] and gpu_new and name not in self.apps and self._twice(
                            (pid, name, "game"), self.g.get(pid, (0,))[0] >= GAME_3D and win.fills_screen(hwnd), seen):
                        out.append(self._learn(name, "fullscreen_gpu", sig["fullscreen_gpu"], now))
            if gpu_new and sig["vram_headless"]:
                cand = [(pid, names.get(pid)) for pid, (d3, comp, mem, *_) in self.g.items()
                        if mem >= AI_MEM and d3 + comp >= AI_GPU and names.get(pid)]
                cand = [(p, n) for p, n in cand if not self._known(cfg, p, n)]
                if cand:
                    shown = win.windowed_pids()
                    for pid, name in cand:
                        if self._twice((pid, name, "ai"), pid not in shown, seen) and name not in self.apps:  # 2 pids
                            out.append(self._learn(name, "vram_headless", sig["vram_headless"], now))
            if gpu_new:
                self.hits = {k: v for k, v in self.hits.items() if k in seen}
        self.save(now)
        return out



def stale(cfg, st, now, days=60) -> set:
    """Config app names not seen running for `days` (counted from when learning started), from learned.json."""
    seen, start = st.get("rules_seen", {}), st.get("start") or now
    return {x for r in cfg["rules"] for x in r.get("prefix", []) if now - seen.get(x, start) > days * 86400}
