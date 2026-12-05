"""What changed on the PC: programs installed or removed, services added / removed / set to start with Windows,
startup entries added or enabled, scheduled tasks added / disabled / enabled, services whose start type changed
(also Windows' own, without a notification: it is the history of what you changed).
Event driven: Windows signals the agent when a watched registry key or startup folder changes
(RegNotifyChangeKeyValue / FindFirstChangeNotification: no cost while nothing changes); a minute later (installers
write in bursts) a fresh inventory is compared with the previous one. Once a day also for what sends no signal
(scheduled tasks, read with Get-ScheduledTask), and every 10 minutes a light check of the rest (≈ 30 ms; the file
is written only when something changed). Something new that runs in the background gets a
Windows notification. Results in inventory.json: the inventory and the changes of the last 14 days (at most 30);
the Health tab shows them, I there hides them (inventory_seen.json, written by the console only)."""
import ctypes
import os
import re
import subprocess
import threading
import time
import winreg
from ctypes import wintypes as wt

import pcopt_core as core

FILE = os.path.join(core.HERE, "inventory.json")
SEEN = os.path.join(core.HERE, "inventory_seen.json")
SETTLE_S, LIGHT_S, DAILY_S, KEEP_S, KEEP_N = 60, 600, 86400, 14 * 86400, 30
HKLM, HKCU = winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER
UNINSTALL = [(HKLM, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
             (HKLM, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
             (HKCU, r"Software\Microsoft\Windows\CurrentVersion\Uninstall")]
SERVICES = (HKLM, r"SYSTEM\CurrentControlSet\Services")
RUN = [(HKCU, r"Software\Microsoft\Windows\CurrentVersion\Run"),
       (HKLM, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"),
       (HKLM, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run")]
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
FOLDERS = [os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup"),
           os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs\StartUp")]
START = {0: "boot", 1: "system", 2: "auto", 3: "manual", 4: "disabled"}


# ---------------- inventory ----------------
def _subkeys(k):
    i = 0
    while True:
        try:
            yield winreg.EnumKey(k, i)
        except OSError:
            return
        i += 1


def _values(k):
    i = 0
    while True:
        try:
            yield winreg.EnumValue(k, i)
        except OSError:
            return
        i += 1


def _get(k, name, default=None):
    try:
        return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return default


def _text(s):
    """Resolves '@%SystemRoot%\\...dll,-123' display names."""
    if not isinstance(s, str) or not s.startswith("@"):
        return s.strip() if isinstance(s, str) else s
    buf = ctypes.create_unicode_buffer(256)
    if ctypes.windll.shlwapi.SHLoadIndirectString(s, buf, 256, None) == 0:
        return buf.value.strip()
    return s.rsplit(";", 1)[-1].strip() if ";" in s else s  # "@oem14.inf,%Name%;Fallback name"


def programs() -> dict:
    out = {}
    for root, path in UNINSTALL:
        try:
            k = winreg.OpenKey(root, path)
        except OSError:
            continue
        with k:
            for sub in _subkeys(k):
                try:
                    with winreg.OpenKey(k, sub) as s:
                        name = _get(s, "DisplayName")
                        if not name or _get(s, "SystemComponent") == 1 or _get(s, "ParentKeyName") or \
                                _get(s, "ReleaseType") in ("Update", "Hotfix", "Security Update"):
                            continue
                        out[str(name)] = str(_get(s, "DisplayVersion", ""))
                except OSError:
                    continue
    return out


def services() -> dict:
    """name -> [display name, start type, exe file name, part of Windows]."""
    out = {}
    with winreg.OpenKey(*SERVICES) as k:
        for name in _subkeys(k):
            try:
                with winreg.OpenKey(k, name) as s:
                    ty = _get(s, "Type", 0)
                    if not ty & 0x30 or ty & 0x80:  # drivers; per-user instances (name_1a2b3) come and go
                        continue
                    start = START.get(_get(s, "Start", 3), "?")
                    if start == "auto" and _get(s, "DelayedAutostart") == 1:
                        start = "auto (delayed)"
                    img = os.path.expandvars(str(_get(s, "ImagePath", ""))).strip().lower()
                    m = re.match(r'"([^"]+)"|(.+?\.exe)\b|(\S+)', img)
                    exe = os.path.basename(next((g for g in m.groups() if g), "")) if m else ""
                    # versioned names (GoogleUpdaterService159.0.8140.0) would look new at every update
                    out[re.sub(r"\d+(\.\d+)+$", "", name)] = [_get(s, "DisplayName", name) or name, start, exe,
                                                              "\\windows\\" in img or img.startswith("system32")]
            except OSError:
                continue
    return out


def _approved(root, sub):
    try:
        with winreg.OpenKey(root, APPROVED + "\\" + sub) as k:
            return {n: not (bytes(v)[:1] and bytes(v)[0] % 2) for n, v, _ in _values(k)}
    except OSError:
        return {}


def startup() -> dict:
    """name -> [where, enabled]."""
    out = {}
    ok = {**_approved(HKLM, "Run"), **_approved(HKCU, "Run")}
    for root, path in RUN:
        try:
            with winreg.OpenKey(root, path) as k:
                for n, _, _ in _values(k):
                    out[n] = ["HKCU Run" if root == HKCU else "HKLM Run", ok.get(n, True)]
        except OSError:
            continue
    okf = {**_approved(HKLM, "StartupFolder"), **_approved(HKCU, "StartupFolder")}
    for i, d in enumerate(FOLDERS):
        try:
            for f in os.listdir(d):
                if f.lower() != "desktop.ini":
                    out[f] = ["Startup folder" + (" (all users)" if i else ""), okf.get(f, True)]
        except OSError:
            continue
    return out


_PS_TASKS = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-ScheduledTask | "
             "ForEach-Object { $_.TaskPath + $_.TaskName + [char]9 + $_.State }")


def tasks() -> dict:
    """{task path: enabled} of the scheduled tasks this user can see (Microsoft's own included), or None."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_TASKS],
                           capture_output=True, text=True, timeout=120, creationflags=core.NO_WINDOW,
                           encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = {}
    for line in r.stdout.splitlines():
        name, _, state = line.rpartition("\t")
        if name.startswith("\\"):
            out[name] = state.strip() != "Disabled"
    return out or None


def _ms(task: str) -> bool:
    return task.lower().startswith("\\microsoft\\")


def _tasks_of(inv) -> dict:
    t = (inv or {}).get("tasks")
    return {n: True for n in t} if isinstance(t, list) else (t or {})  # older inventories: a plain list


def snapshot(old=None, with_tasks=True) -> dict:
    t = tasks() if with_tasks or not old else None
    return {"programs": programs(), "services": services(), "startup": startup(),
            "tasks": t if t is not None else _tasks_of(old)}


# ---------------- audio services on demand ----------------
SVC_FILE = r"C:\ProgramData\PcOpt\services.json"           # admin-write; the monitor (SYSTEM) applies it
SVC_SCRIPT = r"C:\Program Files\PcOpt\audio_services.ps1"    # admin-only copy, run with UAC
OLD_SVC_SCRIPT = r"C:\Program Files\PcOpt\servizi_audio.ps1"  # its name in a monitor installed before 2026-12-05
AUDIO_VENDORS = re.compile(r"\\(pace[^\\]*|ilok[^\\]*|native instruments|universal audio|softube|ujam|waves|arturia|"
                           r"izotope|steinberg|spitfire[^\\]*|plugin alliance)\\")


def audio_services(svc=None) -> dict:
    """{"listed": [names in services.json], "new": [(name, display name)] audio-vendor services that start with
    Windows and are not listed, "missing": [listed names no longer installed]}; empty when services.json is absent
    (on-demand services not set up). Reads the registry only (≈ 20 ms)."""
    svc = svc if svc is not None else core.read_json(SVC_FILE)
    if not svc:
        return {}
    listed = list(svc.get("services", {}))
    out = {"listed": listed, "new": [], "missing": []}
    with winreg.OpenKey(*SERVICES) as k:
        for name in listed:
            try:
                winreg.OpenKey(k, name).Close()
            except OSError:
                out["missing"].append(name)
        low = {n.lower() for n in listed}
        for name in _subkeys(k):
            if name.lower() in low:
                continue
            try:
                with winreg.OpenKey(k, name) as s:
                    if not _get(s, "Type", 0) & 0x30 or _get(s, "Start") != 2:
                        continue
                    img = os.path.expandvars(str(_get(s, "ImagePath", ""))).lower()
                    if AUDIO_VENDORS.search(img) and "\\windows\\" not in img:
                        out["new"].append((name, _text(_get(s, "DisplayName", name)) or name))
            except OSError:
                continue
    return out


def apply_audio_services(add, remove) -> str:
    """Runs the admin copy of audio_services.ps1 with UAC to add / remove services; returns the message to show."""
    script = next((x for x in (SVC_SCRIPT, OLD_SVC_SCRIPT) if os.path.exists(x)), None)
    if not script:
        return "Install the monitor again (scripts\\monitor_install.ps1, admin): it brings the service script"
    args = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{script}"'
    if add:
        args += f' -Add "{",".join(add)}"'
    if remove:
        args += f' -Remove "{",".join(remove)}"'
    r = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", args, None, 0)
    return "Approve the Windows prompt: the list updates in a few seconds" if r > 32 else "Cancelled"


# ---------------- changes ----------------
def diff(a: dict, b: dict, ts: str) -> list:
    """Changes from inventory a to b: [{ts, kind, name, what, detail, bg}] (bg: it runs in the background)."""
    out = []

    def add(kind, name, what, detail="", bg=False):
        out.append({"ts": ts, "kind": kind, "name": _text(name), "what": what, "detail": detail, "bg": bg})
    pa, pb = a.get("programs", {}), b["programs"]
    for n in sorted(pb.keys() - pa.keys()):
        add("program", n, "installed", pb[n])
    for n in sorted(pa.keys() - pb.keys()):
        add("program", n, "removed")
    sa, sb = a.get("services", {}), b["services"]
    for n in sorted(sb.keys() - sa.keys()):
        disp, start, exe, win = sb[n]
        if not win or start.startswith("auto"):
            add("service", disp, "added", f"{exe}, start {start}", start.startswith("auto"))
    for n in sorted(sa.keys() - sb.keys()):
        if not sa[n][3]:
            add("service", sa[n][0], "removed")
    for n in sorted(sa.keys() & sb.keys()):
        (_, s0, _, _), (disp, s1, exe, win) = sa[n], sb[n]
        if s0 != s1:
            auto = s1.startswith("auto")
            add("service", disp, f"start {s0} → {s1}", exe, auto and not win)
    ua, ub = a.get("startup", {}), b["startup"]
    for n in sorted(ub.keys() - ua.keys()):
        add("startup", n, "added to startup" if ub[n][1] else "added to startup (disabled)", ub[n][0], ub[n][1])
    for n in sorted(ua.keys() & ub.keys()):
        if ub[n][1] != ua[n][1]:
            add("startup", n, "enabled at startup" if ub[n][1] else "disabled at startup", ub[n][0], ub[n][1])
    for n in sorted(ua.keys() - ub.keys()):
        add("startup", n, "removed from startup")
    ta, tb = _tasks_of(a), _tasks_of(b)
    if ta:
        for n in sorted(tb.keys() - ta.keys()):
            if not _ms(n):
                add("task", n, "new scheduled task" if tb[n] else "new scheduled task (disabled)", "", tb[n])
        for n in sorted(ta.keys() - tb.keys()):
            if not _ms(n):
                add("task", n, "scheduled task removed")
        for n in sorted(ta.keys() & tb.keys()) if not isinstance(a.get("tasks"), list) else ():  # old: no state
            if ta[n] != tb[n]:
                add("task", n, "task enabled" if tb[n] else "task disabled", "", tb[n] and not _ms(n))
    return out


def key(c) -> str:
    return f"{c['kind']}|{c['name']}|{c['what']}"


def visible(st=None, seen=None) -> list:
    """Changes to show, newest first, minus the ones hidden with I."""
    st = st if st is not None else core.read_json(FILE) or {}
    hidden = set((seen if seen is not None else core.read_json(SEEN) or {}).get("hidden", []))
    return [c for c in reversed(st.get("changes", [])) if key(c) not in hidden]


# ---------------- watcher ----------------
_A32, _K32 = ctypes.windll.advapi32, ctypes.windll.kernel32
_A32.RegNotifyChangeKeyValue.argtypes = [ctypes.c_void_p, wt.BOOL, wt.DWORD, ctypes.c_void_p, wt.BOOL]
_K32.CreateEventW.restype = ctypes.c_void_p
_K32.FindFirstChangeNotificationW.restype = ctypes.c_void_p
_K32.FindNextChangeNotification.argtypes = [ctypes.c_void_p]
_K32.WaitForMultipleObjects.argtypes = [wt.DWORD, ctypes.c_void_p, wt.BOOL, wt.DWORD]
NAME, LAST_SET = 0x1, 0x4


class Inventory:
    def __init__(self, notify=None, snap=snapshot):
        self.notify, self.snap = notify, snap
        self.st = core.read_json(FILE) or {}

    def check(self, with_tasks: bool) -> list:
        """One comparison; returns the new changes (the first run only takes the inventory)."""
        now = time.time()
        old = self.st.get("inv")
        new = self.snap(old, with_tasks)
        if old and not with_tasks and (new["programs"].keys() != old["programs"].keys() or
                                       new["services"].keys() != old["services"].keys()):
            new = self.snap(old, True)  # something was installed / removed: its tasks too
        ch = diff(old, new, time.strftime("%Y-%m-%d %H:%M")) if old else []
        if old and not ch and not with_tasks and new == old:
            return []  # light check, nothing new: no write
        keep = [c for c in self.st.get("changes", []) if now - time.mktime(time.strptime(c["ts"], "%Y-%m-%d %H:%M"))
                < KEEP_S]
        self.st = {"inv": new, "changes": (keep + ch)[-KEEP_N:], "checked": time.strftime("%Y-%m-%d %H:%M"),
                   "full": now if with_tasks else self.st.get("full", 0)}
        core.write_json(FILE, self.st)
        hidden = set((core.read_json(SEEN) or {}).get("hidden", []))
        bg = [c for c in ch if c["bg"] and key(c) not in hidden]
        if bg and self.notify:
            self.notify("CRASHOUT: new in the background" if len(bg) == 1 else f"CRASHOUT: {len(bg)} new in the background",
                        "; ".join(f"{c['name']} ({c['what']})" for c in bg[:4]) + ". Details in the Health tab.")
        return ch

    def _arm(self):
        """Event handles for the watched keys / folders, plus a function that re-arms handle i."""
        hs, rearm, self._keys = [], [], []
        for root, path, sub, flt in ([(r, p, False, NAME) for r, p in UNINSTALL + [SERVICES]] +
                                     [(r, p, False, NAME | LAST_SET) for r, p in RUN] +
                                     [(r, APPROVED + "\\" + s, False, NAME | LAST_SET)
                                      for r in (HKCU, HKLM) for s in ("Run", "StartupFolder")]):
            try:
                k = winreg.OpenKey(root, path)
            except OSError:
                continue
            ev = _K32.CreateEventW(None, False, False, None)
            arm = (lambda k=k, ev=ev, sub=sub, flt=flt:
                   _A32.RegNotifyChangeKeyValue(ctypes.c_void_p(int(k)), sub, flt | 0x10000000, ev, True))
            if arm() == 0:  # 0x10000000: REG_NOTIFY_THREAD_AGNOSTIC
                self._keys.append(k)
                hs.append(ev)
                rearm.append(arm)
        for d in FOLDERS:
            h = _K32.FindFirstChangeNotificationW(d, False, 0x1) if os.path.isdir(d) else None
            if h and h != ctypes.c_void_p(-1).value:
                hs.append(h)
                rearm.append(lambda h=h: _K32.FindNextChangeNotification(h))
        return hs, rearm

    def run(self):
        """Watcher thread body: waits for a signal, settles, compares; daily full check."""
        hs, rearm = self._arm()
        arr = (ctypes.c_void_p * len(hs))(*hs)
        due = time.time() + SETTLE_S  # first comparison a minute after start, with the tasks
        first, light = True, time.time() + LIGHT_S
        while True:
            full_due = self.st.get("full", 0) + DAILY_S
            wait = max(0.0, min(due or full_due, full_due, light) - time.time())
            r = _K32.WaitForMultipleObjects(len(hs), arr, False, int(min(wait, 3600) * 1000)) if hs else \
                time.sleep(min(wait, 3600)) or 0x102
            if r < len(hs):
                rearm[r]()
                due = time.time() + SETTLE_S
                continue
            now = time.time()
            if (due and now >= due) or now >= full_due or now >= light:
                try:
                    self.check(with_tasks=first or now >= full_due or not self.st.get("inv"))
                except Exception:  # noqa: BLE001  (next signal / next day tries again)
                    self.st["full"] = now
                due, first, light = None, False, now + LIGHT_S

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
        return self
