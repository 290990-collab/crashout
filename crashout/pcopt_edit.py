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
import pcopt_live as live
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


def running_apps():
    """Exe names of the running programs this user can open whose program is outside C:\\Windows (what was
    installed: apps, games, tools, also those without a window)."""
    try:
        core.process_snapshot(with_paths=True)
    except OSError:
        return []
    return sorted({n for (_, n), path in list(core._PATHS.items())
                   if path and not path.startswith("c:\\windows\\") and n.endswith(".exe")} - SKIP_APPS)


_UNINSTALLER = re.compile(r"unins|uninst|setup|update|install|helper|crash|report", re.I)


def installed_apps():
    """Exe names of installed programs, from the registry: App Paths (what Windows' Run box knows) and the
    program of each entry in Apps & features (its icon). No uninstallers, updaters, Windows' own programs."""
    import winreg
    out = set()

    def add(path):
        path = os.path.expandvars(str(path or "")).strip().strip('"').split('",')[0].split(",")[0].strip('"')
        low = path.lower()
        name = os.path.basename(low)
        if name.endswith(".exe") and "\\windows\\" not in low and not _UNINSTALLER.search(name):
            out.add(name)
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub, val in ((r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths", None),
                         (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "DisplayIcon"),
                         (r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", "DisplayIcon")):
            try:
                k = winreg.OpenKey(root, sub)
            except OSError:
                continue
            with k:
                i = 0
                while True:
                    try:
                        name = winreg.EnumKey(k, i)
                    except OSError:
                        break
                    i += 1
                    if val is None:
                        add(name if name.lower().endswith(".exe") else "")
                        continue
                    try:
                        with winreg.OpenKey(k, name) as s:
                            add(winreg.QueryValueEx(s, val)[0])
                    except OSError:
                        continue
    return sorted(out)


SEP = "   "  # between an app and where it was found, in the add-app list


def app_choices(taken=()):
    """[item] for "add app": exe name + where it was found (window, running, installed), the open ones first;
    taken: the prefixes of the rules (apps they match are left out)."""
    win, run, inst = set(window_apps()), set(running_apps()), set(installed_apps())
    taken = tuple(x.lower() for x in taken)  # rule prefixes: an app they already match is not offered
    out = []
    for group, mark in ((win, "window"), (run - win, "running"), (inst - win - run, "installed")):
        out += [a + SEP + mark for a in sorted(group) if not (taken and a.startswith(taken))]
    return out


def services_of(svc, p, trig) -> list | None:
    """[(service, tied to the profile)] that services.json runs for profile p: "@p" triggers, and services started by
    one of the profile's apps (exe triggers). A service started only by apps of no profile is shown under the
    profile most services are tied to (the one the on-demand set-up was made for). None if the profile has nothing
    to do with services (no list shown); [] for the audio profile without services.json ("always running": the
    on-demand set-up was not made)."""
    if not svc:
        return [] if p == "audio" else None
    pre = tuple(x.lower() for x in trig)
    rules = {n: [str(x).lower() for x in (tr if isinstance(tr, list) else [tr])]
             for n, tr in (svc.get("services") or {}).items()}
    ties: dict = {}
    for tr in rules.values():
        for x in tr:
            if x.startswith("@"):
                ties[x[1:]] = ties.get(x[1:], 0) + 1
    home = max(sorted(ties), key=lambda k: ties[k]) if ties else None
    out = []
    for n, tr in rules.items():
        if "@" + p in tr:
            out.append((n, True))
        elif pre and any(not x.startswith("@") and x.startswith(pre) for x in tr):
            out.append((n, False))
        elif p == home and not any(x.startswith("@") for x in tr):
            out.append((n, False))
    return out or None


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
        self.picker_legend = ""   # what the marks in the open list mean (one dim line under its title)
        self.picker_enter = "choose"  # what Enter does in it (shown with the keys)
        self.picker_find = ""     # typed letters: the list shows only the items containing them
        self.picker_typed = None  # fn(text): Enter on a typed text no item matches (add an app by its name)
        self.view_h = 20          # rows the console has for the tab (set by it): a long list scrolls
        self._reopen = None       # title of the list whose Enter runs now (it may open itself again)
        self._find_in = lambda it: it
        self.prompt = None        # (title, text, on_done) while typing a name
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
        self._reorder()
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

    def _open(self, title, items, i, on_pick, enter="choose", legend="", typed=None, name=None):
        """Opens a list: title, items, cursor, what Enter does with the item; the keys go to the footer. The same
        list opened again by its own Enter (a toggle) keeps what was typed to find an item. name(item): the part
        of an item that typing finds (not its marks); typed(text): Enter on a text no item matches."""
        if self._reopen != title:
            self.picker_find = ""
        self._reopen = None
        self.picker, self.picker_enter, self.picker_legend = (title, items, i, on_pick), enter, legend
        self.picker_typed, self._find_in = typed, name or (lambda it: it)

    def picker_shown(self):
        """Indexes of the items the typed text lets through."""
        f = self.picker_find.lower()
        return [j for j, it in enumerate(self.picker[1]) if f in self._find_in(it).lower()]

    def picker_view(self, cw=100):
        title, items, i, _ = self.picker
        shown = self.picker_shown()
        head = [th.dim(self.picker_legend), Text("")] if self.picker_legend else []
        if self.picker_find or len(items) > 8:
            head += [Text("find ") + Text(self.picker_find, style=f"bold {th.FG}") + Text("_", style=th.ACCENT),
                     Text("")]
        room = max(self.view_h - 4 - len(head), 3)  # title, blank, "more" lines
        at = shown.index(i) if i in shown else 0
        top = max(0, min(at - room // 2, len(shown) - room))
        rows = []
        if top:
            rows.append(th.dim(f"  ↑ {top} more"))
        for j in shown[top:top + room]:
            row = Text()
            row.append("▸ " if j == i else "  ", style=th.ACCENT)
            row.append(items[j], style=f"bold {th.FG}" if j == i else th.FG)
            rows.append(row)
        if len(shown) > top + room:
            rows.append(th.dim(f"  ↓ {len(shown) - top - room} more"))
        if not shown:
            rows.append(th.dim("nothing to choose" if not items else
                               f"no match: Enter adds {self._typed_name()}" if self.picker_typed else "no match"))
        return th.section(title, Group(Text(""), *head, *rows))

    def _typed_name(self):
        """What was typed, as an app name: a rule matches exe names that start with it ("cubase" -> cubase14.exe)."""
        return self.picker_find.strip().lower()[:80]

    def _picker_key(self, k):
        title, items, i, on_pick = self.picker
        shown = self.picker_shown()
        if i not in shown and shown:
            i = shown[0]
        step = {"up": -1, "down": 1, "pgup": -10, "pgdn": 10, "home": -10**6, "end": 10**6}.get(k)
        if step and shown:
            at = shown.index(i) if i in shown else 0
            i = shown[max(0, min(len(shown) - 1, at + step))]
        elif k == "enter":
            if shown:
                self.picker, self._reopen = None, title
                try:
                    return on_pick(items[i])
                finally:
                    self._reopen = None
            if self.picker_typed and self._typed_name():
                self.picker, typed = None, self.picker_typed
                return typed(self._typed_name())
        elif k == "esc":
            if self.picker_find:
                self.picker_find = ""
            else:
                self.picker = None
                return ""
        elif k == "backspace":
            self.picker_find = self.picker_find[:-1]
        elif isinstance(k, str) and len(k) == 1 and k.isprintable() and len(self.picker_find) < 40:
            self.picker_find += k.lower()
            shown = self.picker_shown()
            i = i if i in shown else (shown[0] if shown else i)
        self.picker = (title, items, i, on_pick)
        return ""

    def prompt_view(self, cw=100):
        title, text, _ = self.prompt
        body = Group(Text(""), th.dim("lower-case letters and _ (a space becomes _), at most 20"), Text(""),
                     Text("> ") + Text(text, style=f"bold {th.FG}") + Text("_", style=th.ACCENT))
        return th.section(title, body)

    def _reorder(self, select=None):
        """The profile list follows the draft (a profile added or removed before S); select: keep it selected."""
        self.order[:] = sorted(self.draft["profiles"], key=lambda q: -self.draft["profiles"][q]["priority"])
        if select in self.order:
            self.sel["Profiles"] = self.order.index(select)
        self.sel["Profiles"] = max(0, min(self.sel["Profiles"], len(self.order) - 1))

    def _new_profile(self, name):
        """A new profile just below the selected one: no plan (the plan is left alone), no calm, no apps yet."""
        name = name.strip("_")
        if not name:
            return "No name: nothing created"
        if name in self.draft["profiles"] or name == core.STAY:
            return f"{name!r} exists already or is reserved: choose another name"
        below = self.draft["profiles"][self.order[self.sel["Profiles"]]]["priority"] - 1 if self.order else 10
        self.draft["profiles"][name] = {"label": name.replace("_", " ").capitalize()[:40],
                                        "priority": max(-1000, below)}
        self._reorder(name)
        return f"Profile {name} added: N adds apps, P sets a plan, G a signal (S to save)"

    def settings_view(self, cw=100):
        if self.calib is None:
            self.calib = cs.calibration() or {}
        c = th.Cols(cw, ST)
        d, s = self.draft, self.saved
        cpu, (mon, times, disk) = self._cpu_c.get(), self._disk_c.get()
        self._times = times
        t = c.table("left", "right", "left", "left")
        for i, (path, label, unit, _) in enumerate(cs.fields(d)):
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
        g = core.plan_of(self.draft, p)
        f = plan_facts(g) if g else None
        if g is None:
            t.add_row(th.dim("Plan"), th.dim("not changed by this profile (P sets one)"))
        elif f:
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
        got = sorted(x for x, a in lst.get("apps", {}).items()
                     if learn.profile_of(self.draft, a) == p and x not in never)
        if got:
            t.add_row("", "")
            self._rows(t, "Learned", got)
        sig = [s for s, q in learn.signal_map(self.draft).items() if q == p]
        if sig:
            t.add_row("", "")
            self._rows(t, "Learns apps", [Text(learn.WHY[s]) for s in sig])
        lv = [s for s, q in live.targets(self.draft).items() if q == p]
        if lv:
            t.add_row("", "")
            self._rows(t, "Starts while", [Text(live.WHY[s]) for s in lv])
        hours = [(", ".join(r.get("hours") or ["all day"]) + ("   " + " ".join(r["days"]) if r.get("days") else ""))
                 + ("   with its apps" if r.get("prefix") or r.get("path") else "")
                 for r in self.draft["rules"] if r["profile"] == p and (r.get("hours") or r.get("days"))]
        if hours:
            t.add_row("", "")
            self._rows(t, "Hours", [Text(h) for h in hours])
        mine = services_of(core.read_json(SVC_FILE), p, trig)
        if mine is not None:
            t.add_row("", "")
            gone = set((self.audio() or {}).get("missing", []))
            self._rows(t, "Services", [Text(n) + (Text("   not installed", style=th.WARN) if n in gone else Text(""))
                                       for n, tied in mine] or [th.dim("always running")])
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
        if self.prompt:  # typing a name: every key goes to it
            title, text, on_done = self.prompt
            if k == "enter":
                self.prompt = None
                return True, on_done(text)
            if k == "esc":
                self.prompt = None
            elif k == "backspace":
                self.prompt = (title, text[:-1], on_done)
            elif isinstance(k, str) and len(k) == 1 and (k.isascii() and (k.isalpha() or k in "_ ")) \
                    and len(text) < 20:
                self.prompt = (title, text + ("_" if k == " " else k.lower()), on_done)
            return True, ""
        if self.picker:
            return True, self._picker_key(k)
        n = len(cs.fields(self.draft)) if tab == "Settings" else len(self.order)
        self.sel[tab] = min(self.sel[tab], n - 1)  # the list can get shorter (a profile removed)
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
            path = cs.fields(self.draft)[self.sel[tab]][0]
            cs.put(self.draft, path, cs.step(path, cs.get(self.draft, path), -1 if k == "-" else 1))
            return True, ""
        if tab == "Profiles":
            p = self.order[self.sel[tab]]
            if k == "p":
                self._plan_picker(p, plans)
                return True, ""
            if k == "n":
                taken = {x for r in self.draft["rules"] for x in r.get("prefix", [])}
                self._open(f"Add an app to {self.draft['profiles'][p]['label']}", app_choices(taken), 0,
                           lambda a: self._add(p, a.split(SEP)[0]), "add",
                           "window: open now   running: in the background   installed: not running   or type a name",
                           typed=lambda a: self._add(p, a), name=lambda a: a.split(SEP)[0])
                return True, ""
            if k == "c":
                prof = self.draft["profiles"][p]
                prof["calm"] = not prof.get("calm")
                return True, f"{prof['label']}: calm background apps {'on' if prof['calm'] else 'off'} (S to save)"
            if k == "l":
                self._calm_picker(0, window_apps())
                return True, ""
            if k == "g":
                self._signal_picker(0)
                return True, ""
            if k == "+":
                self.prompt = ("New profile: its name", "", self._new_profile)
                return True, ""
            if k == "delete":
                try:
                    import pcopt_proposal as pr
                    pr.remove_profile(self.draft, p)
                except ValueError as e:
                    return True, f"Not removed: {e}"
                self._reorder()
                return True, f"Profile {p} removed with its apps and signals (S to save, U to undo)"
            if k == "x":
                trig = [x for r in self.draft["rules"] if r["profile"] == p for x in r.get("prefix", []) + r.get("path", [])]
                never = self.draft.get("learn", {}).get("never", [])
                trig += [x + LEARNED for x, a in (core.read_json(learn.FILE) or {}).get("apps", {}).items()
                         if learn.profile_of(self.draft, a) == p and x not in never]
                self._open(f"Remove an app from {self.draft['profiles'][p]['label']}", trig, 0,
                           lambda a: self._remove(p, a), "remove")
                return True, ""
        return False, ""

    NEW_HIGH = "+ new plan: High performance"

    def plan_choices(self, p, plans):
        """[(item, plan GUID | None | "new")] for P: the plans on this PC, "not changed", and a new High performance
        plan when this PC has none (laptops often list only Balanced)."""
        out = [("not changed by this profile", None)]
        names = [plans[g] for g in plans]
        for g in sorted(plans, key=lambda g: (plans[g].lower(), g)):
            out.append((plans[g] + (f"  {g[:8]}" if names.count(plans[g]) > 1 else ""), g))
        cur = core.plan_of(self.draft, p)
        if cur and cur not in plans:  # set in the config, not on this PC
            out.append((f"missing {cur[:8]}", cur))
        if core.HIGH not in plans and "High performance" not in names:
            out.append((self.NEW_HIGH, "new"))
        return out

    def _plan_picker(self, p, plans):
        ch = self.plan_choices(p, plans)
        cur = core.plan_of(self.draft, p)
        i = next((j for j, (_, g) in enumerate(ch) if g == cur), 0)
        self._open(f"Power plan of {self.draft['profiles'][p]['label']}", [x for x, _ in ch], i,
                   lambda item: self._set_plan(p, dict(ch)[item], plans), "choose", "the plans on this PC")

    def _set_plan(self, p, g, plans):
        prof = self.draft["profiles"][p]
        if g == "new":
            try:
                g = core.copy_plan(core.HIGH, "High performance")
            except RuntimeError as e:
                return f"Windows did not create the plan: {e}"
            plans.update(core.plan_names())
            plans.setdefault(g, "High performance")
            prof["plan"] = g
            return f"Plan High performance created, {prof['label']} uses it (S to save)"
        if g is None:
            prof.pop("plan", None)
        else:
            prof["plan"] = g
        return f"{prof['label']}: {plans.get(g, 'missing plan') if g else 'plan not changed'} (S to save)"

    def _add(self, p, exe):
        # a rule limited to hours / days would limit the new app too: it goes to a plain rule of the profile
        rule = next((r for r in self.draft["rules"] if r["profile"] == p and not r.get("hours") and not r.get("days")),
                    None)
        if rule is None:
            rule = {"profile": p, "prefix": []}
            self.draft["rules"].append(rule)
        if exe in rule.setdefault("prefix", []):
            return f"{exe} is already an app of {self.draft['profiles'][p]['label']}"
        rule["prefix"].append(exe)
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
        self._open("Calm apps", [mark(a) + a for a in names], min(i, max(len(names) - 1, 0)),
                   lambda item: self._calm_toggle(item, names, extra), "always / never / not calmed",
                   "+ always calmed   − never calmed   a chosen from usage", name=lambda it: it[2:])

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
        self._calm_picker(names.index(exe), names)  # every app stays in the list, also one not open now
        return msg + " (S to save)"

    def _signals(self):
        """[(signal, what it means, target)]: the learned signals, then the live ones."""
        m, lv = learn.signal_map(self.draft), live.targets(self.draft)
        return [(s, learn.WHY[s], m[s]) for s in core.SIGNALS] + [(s, live.WHY[s], lv[s]) for s in core.LIVE]

    def _target(self, t):
        if t == core.STAY:
            return "stay"
        return self.draft["profiles"][t]["label"] if t else "off"

    def _signal_picker(self, i):
        self._open("Signals", [("learn " if s in core.SIGNALS else "live  ") + f"{why}  →  {self._target(t)}"
                               for s, why, t in self._signals()], i, self._signal_next, "next profile",
                   "learn: an app doing it is learned into the profile    live: the profile holds while it lasts")

    def _signal_next(self, item):
        """Enter: the signal goes to the next profile (by priority), then (live signals) stay, then off, then the
        first again; the list stays open. Every signal is written, so the config says what is on."""
        sigs = self._signals()
        i = [why for _, why, _ in sigs].index(item[6:].split("  →  ")[0])
        s, _, cur = sigs[i]
        cycle = list(self.order) + ([core.STAY] if s in core.LIVE else []) + [None]
        nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else cycle[0]
        self.draft["signals"] = dict({k: t for k, _, t in sigs}, **{s: nxt})
        self._signal_picker(i)
        return f"{sigs[i][1]}: {self._target(nxt)} (S to save)"

    def _remove(self, p, item):
        if item.endswith(LEARNED):
            exe = item[:-len(LEARNED)]
            self.draft.setdefault("learn", {}).setdefault("never", []).append(exe)
            return f"{exe} forgotten, not learned again (S to save)"
        import pcopt_proposal as pr
        pr.remove_app(self.draft, p, item)
        return f"{item} removed (S to save)"

    def ask_quit(self):
        """True if the console may close now: with unsaved changes the first Q only warns."""
        if self.dirty and not self.quit_armed:
            self.quit_armed = True
            return False
        return True

