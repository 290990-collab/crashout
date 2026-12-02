"""CRASHOUT editing: the Settings tab (config values with a live cost estimate) and the editing part of the Profiles
tab (power plan per profile with what that plan does, apps that trigger a profile). All edits go to a draft copy of
config.json; S saves it (validated, config.json.bak kept), U drops the draft and reads config.json again.
config.json can also change outside the console (by hand, an AI agent, another console): without unsaved changes the
console reloads it at once; with unsaved changes S is refused, so the outside edit is never overwritten."""
import copy
import ctypes
import os
import re
import subprocess
import time
from ctypes import wintypes as wt

from rich.console import Group
from rich.table import Table
from rich.text import Text

import pcopt_calm as calm
import pcopt_core as core
import pcopt_learn as learn
import pcopt_settings as cs
import pcopt_theme as th

# power plan settings worth showing, by GUID (the powercfg output is localised, the GUIDs are not)
PLAN_KEYS = {
    "893dee8e-2bef-41e0-89c6-b55d0929964c": "cpu_min",
    "bc5038f7-23e0-4960-96da-33abaf5935ec": "cpu_max",
    "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e": "screen_s",
    "6738e2c4-e8a5-4a42-b16a-e040e769756e": "disk_s",
    "48e6b7a6-50f5-4782-a5d4-53bb8f07e226": "usb_suspend",
    "ee12f906-d277-404b-b6da-e5fa1a576df5": "aspm",
}
_plan_cache: dict = {}


def plan_facts(guid):
    """{name: AC value} for PLAN_KEYS, read once per plan with powercfg /q (only when the Profiles tab needs it)."""
    if guid in _plan_cache:
        return _plan_cache[guid]
    out = {}
    try:
        r = subprocess.run(["powercfg", "/q", guid], capture_output=True, text=True, timeout=5,
                           creationflags=core.NO_WINDOW, errors="replace")
        cur = None
        for line in r.stdout.splitlines():
            m = core.GUID_RE.search(line)
            if m and m.group(0).lower() in PLAN_KEYS:
                cur = PLAN_KEYS[m.group(0).lower()]
                continue
            hx = re.search(r":\s*0x([0-9a-f]+)\s*$", line, re.I)
            if cur and hx and cur not in out and ("CA" in line or "AC" in line):
                out[cur] = int(hx.group(1), 16)
                cur = None
    except (OSError, subprocess.TimeoutExpired):
        pass
    _plan_cache[guid] = out
    return out


def plan_summary(guid):
    f = plan_facts(guid)
    if not f:
        return "settings not readable"
    t = lambda s: "never" if not s else f"{s // 60} min" if s >= 60 else f"{s} s"  # noqa: E731
    parts = [f"CPU {f.get('cpu_min', '?')}-{f.get('cpu_max', '?')} %", f"screen off {t(f.get('screen_s', 0))}",
             f"disk off {t(f.get('disk_s', 0))}", "USB saving " + ("on" if f.get("usb_suspend") else "off"),
             "PCIe saving " + {0: "off", 1: "moderate", 2: "max"}.get(f.get("aspm"), "?")]
    if f.get("cpu_min", 0) >= 100:
        parts.append("cores never slow down: more power at idle")
    return ", ".join(parts)


# ---------------- apps with a window (for "add app") ----------------
_U32 = ctypes.windll.user32
_WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
SKIP_APPS = {"explorer.exe", "conhost.exe", "openconsole.exe", "windowsterminal.exe", "textinputhost.exe",
             "applicationframehost.exe", "systemsettings.exe", "shellexperiencehost.exe", "searchhost.exe",
             "startmenuexperiencehost.exe", "lockapp.exe", "cmd.exe", "python.exe", "pythonw.exe"}


def window_apps():
    """Sorted exe names of the processes that have a visible, titled top-level window (what a user calls an app)."""
    pids = set()

    def cb(hwnd, _):
        if _U32.IsWindowVisible(hwnd) and _U32.GetWindowTextLengthW(hwnd) > 0:
            pid = wt.DWORD()
            _U32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            pids.add(pid.value)
        return True
    _U32.EnumWindows(_WNDENUMPROC(cb), 0)
    names = set()
    snap = cs._K32.CreateToolhelp32Snapshot(0x2, 0)
    try:
        e = core._PE32()
        e.dwSize = ctypes.sizeof(core._PE32)
        ok = cs._K32.Process32FirstW(ctypes.c_void_p(snap), ctypes.byref(e))
        while ok:
            if e.th32ProcessID in pids:
                names.add(e.szExeFile.lower())
            ok = cs._K32.Process32NextW(ctypes.c_void_p(snap), ctypes.byref(e))
    finally:
        cs._K32.CloseHandle(snap)
    return sorted(names - SKIP_APPS)


# ---------------- editor ----------------
class _Every:
    """fn() at most every `every` seconds."""
    def __init__(self, fn, every):
        self.fn, self.every, self.t, self.v = fn, every, -1e9, None

    def get(self):
        if time.monotonic() - self.t >= self.every:
            self.v, self.t = self.fn(), time.monotonic()
        return self.v


ST = [42, 10, 11, 25]  # setting | value | unit | saved value / with changes
LEARNED = "  (learned)"
SVC_FILE = r"C:\ProgramData\PcOpt\services.json"


class Editor:
    def __init__(self, cfg, order, theme=None):  # theme: unused, kept for old callers
        self.saved, self.order = cfg, order
        self.draft = copy.deepcopy(cfg)
        self.mtime = self._mtime()
        self.outside = False      # config.json changed outside while there were unsaved changes
        self.sel = {"Settings": 0, "Profiles": 0}
        self.picker = None        # (title, items, index, on_pick) while choosing from a list
        self.cpu = cs.CpuWatch()
        self.cpu.read()
        self.calib = None
        self.quit_armed = False
        self._times = {}          # seconds per profile in the newest day summary (monitor CPU estimate)
        self.audio = lambda: {}   # set by the console: on-demand audio services, new / missing (pcopt_inventory)
        # Settings footprint: CPU averages since the tab opened (5 s refresh loses nothing), monitor CPU + disk 30 s
        self._cpu_c = _Every(self.cpu.read, 5)
        self._disk_c = _Every(lambda: (*cs.monitor_cpu_logged(), cs.disk_now()), 30)

    @property
    def dirty(self):
        return self.draft != self.saved

    @staticmethod
    def _mtime():
        try:
            return os.path.getmtime(core.CONFIG)
        except OSError:
            return None

    def _reload(self):
        """config.json from disk as the saved config and the draft; False if it is not valid (kept as it was)."""
        try:
            cfg = core.load_config(core.CONFIG)
        except (OSError, ValueError, KeyError):
            return False
        self.saved, self.draft, self.outside = cfg, copy.deepcopy(cfg), False
        self.order[:] = sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"])
        self.sel["Profiles"] = min(self.sel["Profiles"], len(self.order) - 1)
        return True

    def sync(self):
        """Called by the console every refresh: picks up an outside change of config.json. Returns a message or ""."""
        m = self._mtime()
        if m == self.mtime:
            return ""
        self.mtime = m
        try:
            disk = core.load_config(core.CONFIG)
        except (OSError, ValueError, KeyError) as e:
            return f"config.json changed outside and is not valid ({e}): the agent keeps the previous one"
        if disk == self.saved:
            return ""
        if not self.dirty:
            self._reload()
            return "config.json changed outside the console: reloaded"
        self.outside = True
        return "config.json changed outside the console: S is blocked, U reloads it (your changes are dropped)"

    # ---- rendering ----
    @staticmethod
    def _unsaved():
        return Text(" unsaved changes ", style=f"bold {th.INK} on {th.ACCENT}")

    @staticmethod
    def _rows(t, label, items):
        """One line per item, the label on the first."""
        for i, v in enumerate(items or [th.dim("none")]):
            t.add_row(th.dim(label) if i == 0 else "", v)

    def picker_view(self, cw=100):
        title, items, i, _ = self.picker
        c = th.Cols(cw, [5, 95])
        t = c.table("left", "left")
        for j, it in enumerate(items):
            t.add_row(Text("▸" if j == i else " ", style=th.ACCENT), Text(it, style=f"bold {th.FG}" if j == i else th.FG))
        body = Group(t if items else th.dim("nothing to choose"), Text(""), th.dim("Enter choose   Esc cancel"))
        return th.section(title, body)

    def settings_view(self, cw=100):
        if self.calib is None:
            self.calib = cs.calibration() or {}
        c = th.Cols(cw, ST)
        d, s = self.draft, self.saved
        cpu, (mon, times, disk) = self._cpu_c.get(), self._disk_c.get()
        self._times = times
        t = c.table("left", "right", "left", "left")
        for i, (path, label, unit, _) in enumerate(cs.FIELDS):
            v, v0 = cs.get(d, path), cs.get(s, path)
            sel = i == self.sel["Settings"]
            shown = cs.shown(path, v)
            u = "" if shown in ("on", "off") else unit
            t.add_row(Text(("▸ " if sel else "  ") + label, style=f"bold {th.FG}" if sel else th.FG),
                      Text(shown, style=f"bold {th.ACCENT}" if v != v0 else f"bold {th.FG}"), th.dim(u),
                      th.dim(f"saved {cs.shown(path, v0)}") if v != v0 else "")
        parts = [th.section("Settings", t), th.section("Footprint", self._footprint(c, cpu, mon, disk))]
        if self.dirty:
            parts.append(self._unsaved())
        return Group(*parts)

    def _footprint(self, c, cpu, mon, disk):
        """What CRASHOUT costs now, and the same totals recalculated with the unsaved values (only when they differ)."""
        d, s = self.draft, self.saved
        est0, est1 = cs.disk_estimate(s, self.calib), cs.disk_estimate(d, self.calib)
        agent = cpu.get("agent")
        scale = lambda x, path: x * cs.get(s, path) / cs.get(d, path) if x and cs.get(d, path) else x  # noqa: E731
        f = lambda x, n=2: "-" if x is None else f"{x:.{n}f}"  # noqa: E731
        kd0, kd1 = cs.get(s, ("monitor", "keep_days")) or 14, cs.get(d, ("monitor", "keep_days")) or 14
        rows_ = [("Agent CPU", agent, scale(agent, ("poll_s",)), "%/core", 2),
                 ("Monitor CPU", mon, mon * cs.monitor_samples(d, self._times) / cs.monitor_samples(s, self._times)
                  if mon else mon, "%/core", 2),
                 ("Console CPU", cpu.get("console"), None, "%/core", 2),
                 ("Disk in use", disk, None, "MB", 1)]
        if est0:
            rows_ += [("Disk per day", est0[1], est1[1], "MB", 2), (f"Disk in {kd0} days", est0[2], est1[2], "MB", 1)]
        dirty = self.dirty
        t = c.table("left", "right", "left", "left", head=["", "now", "", "with changes" if dirty else ""])
        for label, now, new, unit, n in rows_:
            changed = dirty and new is not None and f(new, n) != f(now, n)
            extra = f(new, n) + (f" in {kd1} days" if label.startswith("Disk in") and kd1 != kd0 else "")
            t.add_row(label, f(now, n), th.dim(unit), Text(extra, style=th.ACCENT) if changed else "")
        return t

    def profiles_extra(self, c=None):
        """Selected profile: its plan's settings, the apps that start it, services and calm apps, one per line."""
        c = c or th.Cols(100, [5, 15, 27, 7, 16])
        p = self.order[self.sel["Profiles"]]
        prof = self.draft["profiles"][p]
        trig = [x for r in self.draft["rules"] if r["profile"] == p for x in r.get("prefix", []) + r.get("path", [])]
        lst = core.read_json(learn.FILE) or {}
        old = learn.stale(self.draft, lst, time.time())
        t = c.table("left", "left", span=[2, 3])
        f = plan_facts(prof["plan"].lower())
        if f:
            dur = lambda s: "never" if not s else f"{s // 60} min" if s >= 60 else f"{s} s"  # noqa: E731
            facts = [("CPU", f"{f.get('cpu_min', '?')}-{f.get('cpu_max', '?')} %"),
                     ("screen off", dur(f.get("screen_s", 0))), ("disk off", dur(f.get("disk_s", 0))),
                     ("USB saving", "on" if f.get("usb_suspend") else "off"),
                     ("PCIe saving", {0: "off", 1: "moderate", 2: "max"}.get(f.get("aspm"), "?"))]
            g = Table(box=None, padding=(0, th.GAP, 0, 0), show_edge=False, pad_edge=False, header_style=th.DIM,
                      show_header=c.span_width(2, 3) >= 64)
            if g.show_header:
                for h, _ in facts:
                    g.add_column(h, no_wrap=True)
                g.add_row(*[v for _, v in facts])
            else:
                g.add_column(style=th.DIM, no_wrap=True)
                g.add_column(no_wrap=True)
                for h, v in facts:
                    g.add_row(h, v)
            t.add_row(th.dim("Plan"), g)
        else:
            t.add_row(th.dim("Plan"), Text("settings not readable", style=th.WARN))
        t.add_row("", "")
        self._rows(t, "Apps", [Text(x) + (th.dim("   unused for 60 days") if x in old else Text("")) for x in trig])
        never = self.draft.get("learn", {}).get("never", [])
        got = sorted(x for x, a in lst.get("apps", {}).items() if a["profile"] == p and x not in never)
        if got:
            t.add_row("", "")
            self._rows(t, "Learned", got)
        if p == "audio":
            t.add_row("", "")
            svc = core.read_json(SVC_FILE)
            if svc:
                a = self.audio() or {}
                gone = set(a.get("missing", []))
                items = []
                for n, tr in svc.get("services", {}).items():
                    tag = Text("   not installed", style=th.WARN) if n in gone else \
                        th.dim("   with its app") if "@audio" not in tr else Text("")
                    items.append(Text(n) + tag)
                self._rows(t, "Services", items)
            else:
                self._rows(t, "Services", [th.dim("always running")])
        t.add_row("", "")
        if prof.get("calm"):
            manual, auto, _ = self._calm_lists()
            self._rows(t, "Calm", [Text(x.removesuffix(".exe")) for x in manual] +
                       [Text(x.removesuffix(".exe")) + th.dim("   from usage") for x in auto])
        else:
            self._rows(t, "Calm", [th.dim("off")])
        parts = [th.section(prof["label"], t)]
        if self.dirty:
            parts.append(self._unsaved())
        return Group(*parts)

    # ---- keys ----
    def key(self, k, tab, plans):
        """Handles k on the Settings / Profiles tab; returns (consumed, message)."""
        if self.picker:
            title, items, i, on_pick = self.picker
            if k in ("up", "down"):
                self.picker = (title, items, max(0, min(len(items) - 1, i + (1 if k == "down" else -1))), on_pick)
            elif k == "enter" and items:
                self.picker = None
                return True, on_pick(items[i])
            elif k == "esc":
                self.picker = None
            return True, ""
        n = len(cs.FIELDS) if tab == "Settings" else len(self.order)
        if k in ("up", "down"):
            self.sel[tab] = (self.sel[tab] + (1 if k == "down" else -1)) % n
            return True, ""
        if k == "s":
            if not self.dirty:
                return True, "Nothing to save"
            self.sync()
            if self.outside:
                return True, "Not saved: config.json changed outside the console. U reloads it"
            err = cs.save(self.draft)
            if err:
                return True, err
            self.saved = copy.deepcopy(self.draft)
            self.mtime = self._mtime()
            return True, "Saved (previous config in config.json.bak)"
        if k == "u":
            if self._reload():
                return True, "Changes dropped, config.json read again"
            self.draft, self.outside = copy.deepcopy(self.saved), False
            return True, "Changes dropped (config.json on disk is not valid: the console keeps the last good one)"
        if tab == "Settings" and k in ("+", "-", "="):
            path = cs.FIELDS[self.sel[tab]][0]
            cs.put(self.draft, path, cs.step(path, cs.get(self.draft, path), -1 if k == "-" else 1))
            return True, ""
        if tab == "Profiles":
            p = self.order[self.sel[tab]]
            if k == "p":
                guids = sorted(plans)
                if not guids:
                    return True, "No power plans found (powercfg /list)"
                cur = self.draft["profiles"][p]["plan"].lower()
                nxt = guids[(guids.index(cur) + 1) % len(guids)] if cur in guids else guids[0]
                self.draft["profiles"][p]["plan"] = nxt
                return True, f"{self.draft['profiles'][p]['label']}: {plans[nxt]}"
            if k == "n":
                taken = {x for r in self.draft["rules"] for x in r.get("prefix", [])}
                self.picker = (f"Add an open app to {self.draft['profiles'][p]['label']}",
                               [a for a in window_apps() if a not in taken], 0, lambda a: self._add(p, a))
                return True, ""
            if k == "c":
                prof = self.draft["profiles"][p]
                prof["calm"] = not prof.get("calm")
                return True, f"{prof['label']}: calm background apps {'on' if prof['calm'] else 'off'} (S to save)"
            if k == "l":
                self._calm_picker(0, window_apps())
                return True, ""
            if k == "x":
                trig = [x for r in self.draft["rules"] if r["profile"] == p for x in r.get("prefix", []) + r.get("path", [])]
                never = self.draft.get("learn", {}).get("never", [])
                trig += [x + LEARNED for x, a in (core.read_json(learn.FILE) or {}).get("apps", {}).items()
                         if a["profile"] == p and x not in never]
                self.picker = (f"Remove an app from {self.draft['profiles'][p]['label']}", trig, 0,
                               lambda a: self._remove(p, a))
                return True, ""
        return False, ""

    def _add(self, p, exe):
        rule = next((r for r in self.draft["rules"] if r["profile"] == p), None)
        if rule is None:
            rule = {"profile": p, "prefix": []}
            self.draft["rules"].append(rule)
        rule.setdefault("prefix", []).append(exe)
        return f"{exe} → {self.draft['profiles'][p]['label']} (S to save)"

    def _calm_lists(self):
        """(always, chosen from usage, never) for the calm profiles, as the agent will apply them."""
        c = self.draft.get("calm", {})
        manual, never = c.get("apps", []), c.get("never", [])
        auto = [] if not c.get("auto", True) else [
            a for a in (core.read_json(calm.FILE) or {}).get("auto", []) if a not in manual and a not in never]
        return [a for a in manual if a not in never], auto, never

    def _calm_picker(self, i, extra):
        manual, auto, never = self._calm_lists()
        mark = lambda a: "+ " if a in manual else "− " if a in never else "a " if a in auto else "  "  # noqa: E731
        names = sorted(set(manual) | set(auto) | set(never) | set(extra))
        self.picker = ("Calm apps   + always   − never   a from usage",
                       [mark(a) + a for a in names], min(i, max(len(names) - 1, 0)),
                       lambda item: self._calm_toggle(item, names, extra))

    def _calm_toggle(self, item, names, extra):
        """Enter: (none / from usage) -> always -> never -> none; the list stays open."""
        exe, c = item[2:], self.draft.setdefault("calm", {})
        cur, never = c.setdefault("apps", []), c.setdefault("never", [])
        if exe in cur:
            cur.remove(exe)
            never.append(exe)
            msg = f"{exe}: never calmed"
        elif exe in never:
            never.remove(exe)
            msg = f"{exe}: calmed only if chosen from usage"
        else:
            cur.append(exe)
            msg = f"{exe}: always calmed"
        self._calm_picker(names.index(exe), extra)
        return msg + " (S to save)"

    def _remove(self, p, item):
        if item.endswith(LEARNED):
            exe = item[:-len(LEARNED)]
            self.draft.setdefault("learn", {}).setdefault("never", []).append(exe)
            return f"{exe} forgotten, not learned again (S to save)"
        for r in self.draft["rules"]:
            if r["profile"] == p:
                for k in ("prefix", "path"):
                    if item in r.get(k, []):
                        r[k].remove(item)
        self.draft["rules"] = [r for r in self.draft["rules"] if r.get("prefix") or r.get("path")]
        return f"{item} removed (S to save)"

    def ask_quit(self):
        """True if the console may close now: with unsaved changes the first Q only warns."""
        if self.dirty and not self.quit_armed:
            self.quit_armed = True
            return False
        return True

