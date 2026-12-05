"""CRASHOUT, the PC optimizer console. Tabs: Overview, Health (event logs, disks, sensors, Tailscale), Profiles
(switch and edit), History (profile switches), Report (PcOptMonitor data, export for AI), Settings (config values with their estimated
cost); every tab scrolls.
Keys: Tab / Left-Right / mouse click = tab; Up-Down / PgUp-PgDn / Home / wheel = scroll; Q = quit.
Kept light: GPU polled every 5 s, top processes 10 s, disks and Tailscale 30 s."""
import ctypes
import json
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes as wt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcopt_core as core  # noqa: E402
import pcopt_report as rep  # noqa: E402
import pcopt_edit as ed  # noqa: E402
import pcopt_health as hl  # noqa: E402
import pcopt_export as ex  # noqa: E402
import pcopt_inventory as inv  # noqa: E402
import pcopt_review as rv  # noqa: E402
import pcopt_theme as th  # noqa: E402
from rich.console import Console, Group  # noqa: E402
from rich.live import Live  # noqa: E402
from rich.padding import Padding  # noqa: E402
from rich.segment import Segment  # noqa: E402
from rich.table import Table  # noqa: E402
from rich.text import Text  # noqa: E402

TAILSCALE = r"C:\Program Files\Tailscale\tailscale.exe"


# ---------------- data sources ----------------
class _FT(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.DWORD)]


def _ft(x):
    return (x.hi << 32) | x.lo


class CpuMeter:
    def __init__(self):
        self.prev = self._read()

    @staticmethod
    def _read():
        i, k, u = _FT(), _FT(), _FT()
        ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u))
        return _ft(i), _ft(k) + _ft(u)  # kernel time includes idle

    def percent(self):
        cur = self._read()
        di, dt = cur[0] - self.prev[0], cur[1] - self.prev[1]
        self.prev = cur
        return 0.0 if dt <= 0 else max(0.0, 100.0 * (1 - di / dt))


class _MS(ctypes.Structure):
    _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def ram():
    m = _MS(ctypes.sizeof(_MS))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return (m.ullTotalPhys - m.ullAvailPhys) / 2**30, m.ullTotalPhys / 2**30


def gpu() -> dict:
    """{"util", "temp", "power", "limit", "mem", "memtot", "clock", "pstate"} or {"error": text}."""
    q = "utilization.gpu,temperature.gpu,power.draw,power.limit,memory.used,memory.total,clocks.gr,pstate"
    try:
        r = subprocess.run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"], capture_output=True,
                           text=True, timeout=3, creationflags=core.NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": f"nvidia-smi not available: {e}"}
    if r.returncode != 0:
        return {"error": f"nvidia-smi error: {r.stderr.strip()}"}
    v = [x.strip() for x in r.stdout.strip().split(",")]
    num = lambda s: float(s) if s.replace(".", "", 1).isdigit() else None  # noqa: E731  ("[N/A]" -> None)
    return {"util": num(v[0]), "temp": num(v[1]), "power": num(v[2]), "limit": num(v[3]), "mem": num(v[4]),
            "memtot": num(v[5]), "clock": num(v[6]), "pstate": v[7]}


def disks() -> list:
    """[(letter, free GB, total GB)] for fixed and removable drives that are ready."""
    k = ctypes.windll.kernel32
    out, mask = [], k.GetLogicalDrives()
    for i in range(26):
        if not mask >> i & 1:
            continue
        root = f"{chr(65 + i)}:\\"
        if k.GetDriveTypeW(root) not in (2, 3):  # removable, fixed
            continue
        free, total = ctypes.c_ulonglong(), ctypes.c_ulonglong()
        if k.GetDiskFreeSpaceExW(root, None, ctypes.byref(total), ctypes.byref(free)):
            out.append((root[0], free.value / 1e9, total.value / 1e9))
    return out


def tailscale() -> tuple:
    """(ok: bool | None, text). None = state unknown (tool missing / failed)."""
    if not os.path.exists(TAILSCALE):
        return None, "not installed"
    try:
        r = subprocess.run([TAILSCALE, "status", "--json", "--peers=false"], capture_output=True, text=True,
                           timeout=3, creationflags=core.NO_WINDOW, encoding="utf-8", errors="replace")
        state = json.loads(r.stdout).get("BackendState", "?")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return None, f"state not readable ({type(e).__name__})"
    return state == "Running", "connected" if state == "Running" else state


class Cached:
    """Value refreshed by fn at most every `every` seconds."""
    def __init__(self, fn, every):
        self.fn, self.every, self.t, self.v = fn, every, -1e9, None

    def get(self):
        if time.monotonic() - self.t >= self.every:
            self.v, self.t = self.fn(), time.monotonic()
        return self.v


# ---------------- console input (keys + mouse wheel) ----------------
class _KEY(ctypes.Structure):
    _fields_ = [("bKeyDown", wt.BOOL), ("wRepeatCount", wt.WORD), ("wVirtualKeyCode", wt.WORD),
                ("wVirtualScanCode", wt.WORD), ("uChar", wt.WCHAR), ("dwControlKeyState", wt.DWORD)]


class _MOUSE(ctypes.Structure):
    _fields_ = [("x", wt.SHORT), ("y", wt.SHORT), ("dwButtonState", wt.DWORD), ("dwControlKeyState", wt.DWORD),
                ("dwEventFlags", wt.DWORD)]


class _EV(ctypes.Union):
    _fields_ = [("key", _KEY), ("mouse", _MOUSE)]


class _REC(ctypes.Structure):
    _fields_ = [("EventType", wt.WORD), ("Event", _EV)]


class ConsoleInput:
    """Reads key and mouse-wheel events with ReadConsoleInputW. Turns QuickEdit off while open (otherwise the console
    keeps the mouse for text selection) and restores the previous mode on exit."""
    KEYS = {0x08: "backspace", 0x2E: "delete", 0x09: "tab", 0x0D: "enter", 0x1B: "esc", 0x21: "pgup", 0x22: "pgdn", 0x24: "home", 0x25: "left", 0x26: "up",
            0x27: "right", 0x28: "down"}

    def __enter__(self):
        self.k = ctypes.windll.kernel32
        self.h = self.k.GetStdHandle(-10)  # STD_INPUT_HANDLE
        self.old = wt.DWORD()
        if not self.k.GetConsoleMode(self.h, ctypes.byref(self.old)):
            raise OSError("GetConsoleMode failed: not running in a console window")
        mode = (self.old.value | 0x10 | 0x80) & ~0x40  # + MOUSE_INPUT + EXTENDED_FLAGS, - QUICK_EDIT
        self.k.SetConsoleMode(self.h, mode)
        return self

    def __exit__(self, *exc):
        self.k.SetConsoleMode(self.h, self.old.value)

    def events(self, timeout_ms):
        """Waits up to timeout_ms; returns a list of "tab"/"left"/.../"wheel_up"/"wheel_down" or single characters."""
        if self.k.WaitForSingleObject(self.h, timeout_ms) != 0:
            return []
        n = wt.DWORD()
        self.k.GetNumberOfConsoleInputEvents(self.h, ctypes.byref(n))
        if not n.value:
            return []
        buf = (_REC * n.value)()
        read = wt.DWORD()
        self.k.ReadConsoleInputW(self.h, buf, n.value, ctypes.byref(read))
        out = []
        for r in buf[:read.value]:
            if r.EventType == 1 and r.Event.key.bKeyDown:  # KEY_EVENT
                vk = r.Event.key.wVirtualKeyCode
                if vk in self.KEYS:
                    out.append(self.KEYS[vk])
                elif r.Event.key.uChar and r.Event.key.uChar >= " ":
                    out.append(r.Event.key.uChar.lower())
            elif r.EventType == 2:  # MOUSE_EVENT
                m = r.Event.mouse
                if m.dwEventFlags & 0x4:  # MOUSE_WHEELED
                    out.append("wheel_up" if ctypes.c_short(m.dwButtonState >> 16).value > 0 else "wheel_down")
                elif m.dwEventFlags == 0 and m.dwButtonState & 0x1:  # left button pressed
                    out.append(("click", m.x, m.y))
        return out


# ---------------- drawing helpers ----------------
class Lines:
    """Pre-rendered lines (list of segment lists) as a renderable, so a tab can be scrolled by slicing."""
    def __init__(self, lines, margin=0):
        self.lines, self.margin = lines, margin

    def __rich_console__(self, console, options):
        pad = Segment(" " * self.margin)
        for line in self.lines:
            yield pad
            yield from line
            yield Segment.line()


def hm(ts_epoch):
    return time.strftime("%H:%M", time.localtime(ts_epoch))


def rows(t, *pairs):
    """Label / value rows; a list value becomes one line per item, the label only on the first."""
    for label, value in pairs:
        items = value if isinstance(value, list) else [value]
        for i, v in enumerate(items or [th.dim("none")]):
            t.add_row(th.dim(label) if i == 0 else "", v)
    return t


# ---------------- tabs ----------------
# One column grid per tab (proportions): every section of the tab is drawn on it.
HL = [31, 12, 15, 42]              # subject | count / size | time / kind | meaning
PR = [5, 15, 27, 7, 16]           # key | profile | plan | apps | state
HI = [13, 10, 10, 30, 22]         # when | from | to | why | plan
RP = [24, 12, 12, 16, 8, 9, 9]    # process | avg | max | peak at | seen | I/O | RAM
ST = [42, 10, 11, 25]             # setting | value | unit | saved value / with changes


def tab_overview(cfg, st, plans, cpu, g, consumi, dsk, ts, cw):
    hw = th.half(cw)
    left, right = th.Cols(hw, [22, 36, 16, 26]), th.Cols(hw, [27, 17, 15, 19, 22])
    agent_ok = bool(st) and time.time() - st["updated"] < 3 * cfg["poll_s"] + 5
    t = left.table("left", "left", span=[1, 3])
    if st:
        p = st["profile"]
        label = cfg["profiles"].get(p, {}).get("label", p)  # a profile just removed from the config: no crash
        trig = [n for v in st["matched"].values() for n in v]
        rows(t, ("Active", Text(label, style=f"bold {th.profile_color(p)}")),
             ("Mode", th.segments(["auto", "manual"], "manual" if st["override"] else "auto")),
             ("Plan", plans.get(st["plan"], "?")), ("Since", hm(st["since"])))
        if trig:
            rows(t, ("Started by", trig))
        lv = st.get("live") or {}
        if lv:  # live signals holding now
            rows(t, ("Signals", [Text(f"{s}: {d}") for s, d in sorted(lv.items())]))
    else:
        rows(t, ("Active", Text("agent not running", style=th.BAD)))

    want = core.plan_of(cfg, st["profile"]) if agent_ok else None
    observe = bool(st) and st.get("mode") == "observe"
    plan_ok = None if observe or not want else st["plan"] == want
    mon_ts = consumi[0]
    mon_ok = mon_ts is not None and time.time() - time.mktime(time.strptime(mon_ts, "%Y-%m-%d %H:%M:%S")) < 150
    s = right.table("left", "left", span=[1, 4])
    plan_txt = ("matches profile" if plan_ok else "changed by hand" if plan_ok is False else
                "not changed" if observe else "not set by the profile" if agent_ok and not want else "unknown")
    rows(s, ("Agent", th.lit(agent_ok, "running" if agent_ok else "stopped")),
         ("Actions", th.lit(None, "observe only") if observe else
          th.lit(True, "on") if agent_ok else th.lit(None, "unknown")),
         ("Monitor", th.lit(mon_ok, "logging" if mon_ok else "no data")),
         ("Plan", th.lit(plan_ok, plan_txt)))
    if ts[1] != "not installed":
        rows(s, ("Tailscale", th.lit(ts[0], ts[1])))
    if st and st.get("calmed"):
        rows(s, ("Calmed", f"{st['calmed']} processes"))

    used, tot = ram()
    b = left.table("left", "left", "right", "left")
    b.add_row("CPU", th.Bar(cpu), f"{cpu:.0f}", th.dim("%"))
    b.add_row("RAM", th.Bar(used / tot * 100), f"{used:.1f}", th.dim(f"of {tot:.0f} GB"))
    if "error" in g:
        b.add_row("GPU", Text("not readable", style=th.WARN), "", "")
    else:
        if g["util"] is not None:
            b.add_row("GPU", th.Bar(g["util"]), f"{g['util']:.0f}", th.dim("%"))
        if g["mem"] is not None and g["memtot"]:
            pct = g["mem"] / g["memtot"] * 100
            b.add_row("VRAM", th.Bar(pct, th.level(pct, 80, 95)), f"{g['mem'] / 1024:.1f}",
                      th.dim(f"of {g['memtot'] / 1024:.0f} GB"))
        if g["temp"] is not None:
            b.add_row("GPU temp", th.Bar(g["temp"], th.level(g["temp"], 70, 83)), f"{g['temp']:.0f}", th.dim("°C"))

    ts_c, procs = consumi
    pr = right.table("left", "left", "right", "left", "right")
    for n, cpu_p, ws, _io in procs[:5]:
        pr.add_row(n.removesuffix(".exe"), th.Bar(min(cpu_p, 100), th.DIM), f"{cpu_p:.1f}", th.dim("%/core"),
                   th.dim(f"{ws:.0f} MB"))

    # disks: one column each, side by side across the whole width
    dk = Table(box=None, padding=(0, th.GAP, 0, 0), show_header=False, show_edge=False, pad_edge=False)
    n_d = max(len(dsk), 1)
    for _ in dsk:
        dk.add_column(width=max(cw // n_d - th.GAP, 8), no_wrap=True)
    if dsk:
        dk.add_row(*[Text(f"{x[0]}:", style=f"bold {th.FG}") for x in dsk])
        dk.add_row(*[th.Bar((1 - f / t_) * 100 if t_ else 0, th.level((1 - f / t_) * 100 if t_ else 0, 80, 90))
                     for _, f, t_ in dsk])
        dk.add_row(*[Text(f"{f:.0f}", style=th.FG) + th.dim(" GB free") for _, f, t_ in dsk])
    return Group(th.pair(th.section("Profile", t), th.section("Status", s), cw),
                 th.pair(th.section("System", b),
                         th.section("Top processes", pr if ts_c else Text("no monitor data", style=th.WARN),
                                    f"at {ts_c[11:16]}" if ts_c else ""), cw),
                 th.section("Disks", dk))


def tab_profiles(editor, st, plans, order, cw):
    c = th.Cols(cw, PR, mins=[6, 12, 16, 7, 12])
    cfg = editor.draft  # unsaved edits show at once
    m = c.table("left", "left", span=[2, 3])
    rows(m, ("Mode", th.segments(["auto", "manual"], "manual" if st and st["override"] else "auto")))
    t = c.table("left", "left", "left", "right", "left", head=["key", "profile", "plan", "apps", ""])
    for i, p in enumerate(order, 1):
        g = core.plan_of(cfg, p)
        n = sum(len(r.get("prefix", [])) + len(r.get("path", [])) for r in cfg["rules"] if r["profile"] == p)
        sel = i - 1 == editor.sel["Profiles"]
        color = th.profile_color(p)
        t.add_row(Text(("▸ " if sel else "  ") + str(i), style=th.ACCENT if sel else th.FG),
                  Text(cfg["profiles"][p]["label"], style=f"bold {color}" if sel else color),
                  th.dim("not changed") if g is None else plans.get(g) or Text(f"missing {g[:8]}", style=th.BAD),
                  str(n) if n else th.dim("-"),
                  th.lit(True, "active") if st and st["profile"] == p else "")
    return Group(th.section("Profiles", Group(m, Text(""), t)), editor.profiles_extra(c))


def tab_history(plans, cw, cfg=None):
    c = th.Cols(cw, HI, mins=[14, 9, 9, 12, 14])
    t = c.table("left", "left", "left", "left", "left", head=["when", "from", "to", "why", "plan"])
    rows_ = [e for e in reversed(core.recent_transitions(200)) if e["from"]][:40]  # an agent start is no switch
    for e in rows_:
        t.add_row(th.dim(e["ts"][5:16]), Text(cfg_label(e["from"], cfg), style=th.profile_color(e["from"])),
                  Text(cfg_label(e["to"], cfg), style=th.profile_color(e["to"])),
                  ", ".join("manual" if w == "override" else w for w in e["why"]) or th.dim("-"),
                  plans.get(e["plan"], str(e["plan"])[:8]) +
                  (" (observe)" if e.get("observe") else "" if e["applied"] else " (kept)"))
        if e.get("calmed"):  # apps calmed while the "from" profile ran
            t.add_row("", "", "", th.dim("calmed: " + ", ".join(x.removesuffix(".exe") for x in e["calmed"])), "")
    return th.section("Profile switches", t if rows_ else th.dim("none yet"))


CRASH = {"c0000005": "memory access violation", "c0000374": "heap corruption", "c0000409": "security check failed",
         "c00000fd": "stack overflow", "80000003": "breakpoint", "e0434352": ".NET exception",
         "e06d7363": "C++ exception", "c0000602": "fail fast", "c0000194": "deadlock"}


def tab_health(cfg, health, changes, audio, cw):
    c = th.Cols(cw, HL, mins=[20, 10, 14, 18])
    parts = []
    found = health.findings()
    t = c.table("left", "right", "left", "left")
    for ok, label, n, last, what, _id in found:
        t.add_row(th.lit(ok, label), f"{n}×" if n else "", th.dim(last), th.state_text(ok, what))
    parts.append(th.section("Events", t if found else th.dim("reading the event logs"),
                            f"last {hl.DAYS} days at {health.at}" if health.data is not None else ""))
    if audio.get("new") or audio.get("missing"):
        s = c.table("left", "right", "left", "left")
        for name, disp in audio.get("new", []):
            s.add_row(th.lit(None, disp), "", th.dim("new"),
                      th.dim(f"starts with Windows → start with {cfg_label('audio', cfg)}"))
        for name in audio.get("missing", []):
            s.add_row(th.lit(None, name), "", th.dim("removed"), th.dim("not installed → drop from the list"))
        parts.append(th.section("Audio services", s))
    if changes:
        ch = c.table("left", "right", "left", "left")
        for x in changes:
            name = re.sub(r"-S-1-5-21[-\d]*", "", x["name"]).lstrip("\\")  # task names carry the account id
            ch.add_row(Text(name, style=th.FG), "", th.dim(x["ts"][5:]),
                       Text(x["what"], style=th.WARN if x["bg"] else th.DIM))
        parts.append(th.section("Changes", ch))
    d = health.data or {}
    if d.get("disks"):
        k = c.table("left", "right", "left", "left")
        for x in sorted(d["disks"], key=lambda x: x["id"]):
            ok = x["health"] == "Healthy" if x["health"] else None
            k.add_row(th.lit(ok, x["name"]), f"{x['gb']} GB", th.dim(x["bus"]),
                      th.state_text(ok, (x["health"] or "?").lower()))
        parts.append(th.section("Disks", k))
    if d.get("crash"):
        a = c.table("left", "right", "left", "left")
        for x in d["crash"]:
            why = CRASH.get(str(x.get("code", "")).lower(), x.get("code", ""))
            a.add_row(Text(x["app"].removesuffix(".exe"), style=th.FG), f"{x['n']}×", th.dim(x.get("last", "")[5:]),
                      th.dim(f"{x.get('module') or '?'}: {why}" if why else x.get("module") or ""))
        parts.append(th.section("App crashes", a))
    if not os.path.exists(hl.TAILSCALE):  # not every PC has Tailscale: no section for it
        return Group(*parts)
    n = c.table("left", "right", "left", "left")
    if health.ts is None:
        n.add_row(th.lit(None, "Tailscale"), "", "", Text("not running" if health.data is not None else "",
                                                          style=th.WARN))
    for dev, _, how in health.ts or []:
        ok = True if how in ("direct", "") else None
        n.add_row(th.lit(ok, dev), "", th.dim("Tailscale"), th.state_text(ok, how or "idle"))
    parts.append(th.section("Network", n))
    return Group(*parts)


PERIODS = [("1", 1, "1 day"), ("7", 7, "7 days"), ("t", 14, "2 weeks"), ("m", 30, "1 month"), ("y", 90, "3 months")]


def tab_report(data, days, cw, cfg=None):
    wide = cw >= 96
    c = th.Cols(cw, RP if wide else [34, 22, 22, 22])
    n = len(c.w)
    per = c.table("left", "left", span=[1, n - 1])
    label = next((lb for _, d, lb in PERIODS if d == days), f"{days} days")
    rows(per, ("Period", th.segments([lb for _, _, lb in PERIODS], label)),
         ("Range", f"{data[0][5:]} → {data[1][5:]}" if data else th.dim("no data")))
    for ts, what in (rep.monitor_changes(data[0], data[1]) if data else []):
        rows(per, ("Changed", Text(f"{ts[5:16]}  {what}", style=th.WARN)))
    if data and rep.monitor_changes(data[0], data[1]):
        rows(per, ("", th.dim("monitor settings changed in this period: totals are exact, process lists differ")))
    parts = [th.section("Usage", per)]
    if not data:
        return Group(*parts)
    blank = [""] * (n - 2)
    for p in data[2]:
        if wide:
            t = c.table("left", "right", "right", "left", "right", "right", "right",
                        head=["process", "avg %/core", "max %/core", "peak at", "seen", "I/O MB", "RAM MB"])
        else:
            t = c.table("left", "right", "right", "right", head=["process", "avg %/core", "max %/core", "RAM MB"])
        for name, avg, mx, peak, seen, io, ws in p["rows"]:
            cells = [name, f"{avg:.2f}", f"{mx:.1f}"] + \
                ([th.dim(peak[5:16]), f"{seen:.0f} %", f"{io:.0f}"] if wide else []) + [f"{ws:.0f}"]
            t.add_row(*cells)
        t.add_row(th.dim("other processes"), th.dim(f"{p['other']:.2f}"), *blank)
        for name, cc, w in p["idle"]:
            t.add_row(th.dim("  " + name), th.dim(f"{cc:.2f}"), *blank[:-1], th.dim(f"{w:.0f}"))
        t.add_row(th.dim("kernel and drivers"), th.dim(f"{p['kernel']:.2f}"), *blank)
        note = f"{p['hours']:.1f} h   CPU {p['busy']:.1f} %   RAM {p['ram_gb']:.1f} GB   {p['n']} processes"
        parts.append(th.section(cfg_label(p["name"], cfg), t, note))
    return Group(*parts)


def cfg_label(p, cfg=None):
    """A profile as every tab names it: its label (a profile no longer in the config, or the monitor's own names
    for "agent stopped" / "unknown", by name)."""
    if cfg and p in cfg["profiles"]:
        return cfg["profiles"][p]["label"]
    return rep.MONITOR_NAMES.get(p, p)


TABS = ["Overview", "Health", "Profiles", "History", "Report", "AI", "Settings"]


def tab_bar(cur, cw):
    """(Text, [(x_start, x_end)] per tab, relative to the content column): the ranges make the tabs clickable.
    Tab / Q sit at the right end of the same row when there is room."""
    t, spans, x = Text(), [], 0
    for i, name in enumerate(TABS):
        label = f" {name.upper()} "
        t.append(label, style=f"bold {th.INK} on {th.ACCENT}" if i == cur else th.DIM)
        spans.append((x, x + len(label)))
        t.append("  ")
        x += len(label) + 2
    right = th._keys([("Tab", "next"), ("Q", "quit")])
    if t.cell_len + right.cell_len + 4 <= cw:
        t.append(" " * (cw - t.cell_len - right.cell_len))
        t.append_text(right)
    return t, spans


KEYS = {"Overview": [("1-5", "force a profile"), ("A", "automatic"), ("↑↓", "scroll")],
        "Health": [("R", "check again"), ("I", "mark changes seen"), ("A", "update audio services"),
                   ("↑↓", "scroll")],
        "Profiles": [("↑↓", "select"), ("1-5", "force a profile"), ("A", "automatic"), ("P", "power plan"),
                     ("N", "add app"), ("X", "remove app"), ("C", "calm on / off"), ("L", "calm apps"),
                     ("G", "signals"), ("+", "new profile"), ("Del", "remove profile"), None,  # None: next column
                     ("S", "save"), ("U", "undo")],
        "History": [("↑↓", "scroll")],
        "Report": [("1 7 T M Y", "period"), ("E", "export for AI"), ("↑↓", "scroll")],
        "AI": [("↑↓", "select"), ("PgUp PgDn", "page"), ("Space", "toggle"), ("A", "all / none"),
               ("S", "apply selected"), ("D", "discard"), ("I", "paste from clipboard"), ("Z", "undo admin action")],
        "Settings": [("↑↓", "select"), ("+ −", "change"), ("S", "save"), ("U", "undo")],
        # the views opened inside a tab show their own keys, not the tab's
        "prompt": [("a-z _", "type"), ("Backspace", "delete"), ("Enter", "create"), ("Esc", "cancel")],
        "undo": [("↑↓", "select"), ("Enter", "put the previous value back"), ("Esc", "cancel")]}
EDIT_TABS = ("Profiles", "Settings")  # ↑↓ select there instead of scrolling
REPORT_DAYS = {k: d for k, d, _ in PERIODS}


def footer_items(name, audio_pending=False, editor=None, review=None):
    """The keys of what is on screen: the tab's, or those of a list, prompt or undo list open in it."""
    if editor is not None and name in EDIT_TABS and editor.prompt:
        return KEYS["prompt"]
    if editor is not None and name in EDIT_TABS and editor.picker:
        return [("↑↓", "select"), ("a-z", "find"), ("Enter", editor.picker_enter), ("Esc", "close")]
    if review is not None and name == "AI" and review.undoing is not None:
        return KEYS["undo"]
    n = min(len(editor.order), 9) if editor is not None else 5  # the digits that force a profile: as many as there are
    return [(f"1-{n}" if n > 1 else "1", x[1]) if x and x[0] == "1-5" else x
            for x in KEYS[name] if audio_pending or not (name == "Health" and x[0] == "A")]


def footer(name, more="", audio_pending=False, width=108, editor=None, review=None):
    """footer_items in an aligned grid (more: unused, the scroll position sits on the line above)."""
    return th.keys_grid(footer_items(name, audio_pending, editor, review), width)


MSG_S = 15  # seconds a message stays on its line


def message_line(msg, pad=""):
    """The last message, under the keys and apart from them: a marker in the accent colour, then the text."""
    if not msg:
        return Text("")
    return Text(pad) + Text("› ", style=f"bold {th.ACCENT}") + Text(msg, style=th.FG)


# ---------------- title ----------------
LOGO = [  # "ANSI shadow" block letters: █ is the face, the box lines are the 3D shadow
    " ██████╗██████╗  █████╗ ███████╗██╗  ██╗ ██████╗ ██╗   ██╗████████╗",
    "██╔════╝██╔══██╗██╔══██╗██╔════╝██║  ██║██╔═══██╗██║   ██║╚══██╔══╝",
    "██║     ██████╔╝███████║███████╗███████║██║   ██║██║   ██║   ██║   ",
    "██║     ██╔══██╗██╔══██║╚════██║██╔══██║██║   ██║██║   ██║   ██║   ",
    "╚██████╗██║  ██║██║  ██║███████║██║  ██║╚██████╔╝╚██████╔╝   ██║   ",
    " ╚═════╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝╚═╝  ╚═╝ ╚═════╝  ╚═════╝    ╚═╝   ",
]
LOGO_RAMP = ["#fff35c", "#ffd23f", "#ffa62b", "#ff7a1f", "#ff4b3e", "#e8336d"]  # arcade sunset, top to bottom
LOGO_SHADOW = "#5b2a86"


def logo(width, height):
    """CRASHOUT header for every tab; one compact line when the window is too small for the big one."""
    if width < len(LOGO[0]) + 4 or height < 30:
        t = Text(" ")
        for i, ch in enumerate("C R A S H O U T"):
            t += Text(ch, style=f"bold {LOGO_RAMP[i * len(LOGO_RAMP) // 15]}")
        return t
    out = Text()
    for row, colour in zip(LOGO, LOGO_RAMP):
        out.append(" ")
        for ch in row:
            out += Text(ch, style=f"bold {colour}" if ch == "█" else LOGO_SHADOW)
        out += Text("\n")
    out.rstrip()
    return out


def enable_vt() -> bool:
    """Turn on ANSI/VT processing for this console's output; False if the console refuses (very old Windows)."""
    k32 = ctypes.windll.kernel32
    k32.GetStdHandle.restype = ctypes.c_void_p
    h, mode = k32.GetStdHandle(-11), wt.DWORD()  # STD_OUTPUT_HANDLE
    if not k32.GetConsoleMode(ctypes.c_void_p(h), ctypes.byref(mode)):
        return False
    return bool(k32.SetConsoleMode(ctypes.c_void_p(h), mode.value | 0x0004))  # ENABLE_VIRTUAL_TERMINAL_PROCESSING


ICON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "crashout-face.ico")


def window_identity():
    """Window title and icon. The icon reaches the window and taskbar in a classic console (conhost, which the
    desktop shortcut opens); Windows Terminal ignores WM_SETICON, harmless there."""
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.SetConsoleTitleW("CRASHOUT")
    k32.GetConsoleWindow.restype = ctypes.c_void_p
    u32.LoadImageW.restype = ctypes.c_void_p
    u32.LoadImageW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
    u32.SendMessageW.argtypes = [ctypes.c_void_p, wt.UINT, ctypes.c_void_p, ctypes.c_void_p]
    hwnd = k32.GetConsoleWindow()
    if not hwnd or not os.path.exists(ICON):
        return
    for kind, size in ((0, 16), (1, 32)):  # ICON_SMALL, ICON_BIG
        h = u32.LoadImageW(None, ICON, 1, size, size, 0x10)  # IMAGE_ICON, LR_LOADFROMFILE
        if h:
            u32.SendMessageW(hwnd, 0x80, kind, h)  # WM_SETICON


# ---------------- main loop ----------------
def main():
    cfg = core.load_config()
    order = sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"])
    plans, cpu = core.plan_names(), CpuMeter()
    g_c, cons_c = Cached(gpu, 5), Cached(rep.last_minute, 10)
    dsk_c, ts_c = Cached(disks, 30), Cached(tailscale, 30)
    tab, offsets, msg = 0, [0] * len(TABS), ""
    msg_was, msg_at = "", 0.0
    report = (None, 7)
    # Without VT mode rich falls back to the legacy Win32 renderer in conhost: 16 colours and a visible
    # repaint of every segment on each refresh (the screen "ticks" once a second).
    console = Console(legacy_windows=False, color_system="truecolor") if enable_vt() else Console()
    window_identity()
    last_frame = None
    editor = ed.Editor(cfg, order)
    review, next_scan = rv.Review(), 0.0
    health = hl.Health()
    inv_c = Cached(lambda: inv.visible()[:5], 5)
    svc_c, svc_mtime = Cached(inv.audio_services, 30), None  # registry scan ≈ 10 ms, only on Health / Profiles
    editor.audio = svc_c.get
    with ConsoleInput() as inp, Live(console=console, auto_refresh=False, screen=True) as live:
        while True:
            name = TABS[tab]
            w, h = console.size
            cw = th.content_width(w)
            margin = (w - cw) // 2  # the whole interface is one centred column
            audio = {}
            if time.monotonic() >= next_scan:  # a crashout-proposal* file saved in Downloads
                next_scan = time.monotonic() + 5
                scan_msg = review.poll()
                if scan_msg:
                    msg = scan_msg
            sync_msg = editor.sync()  # config.json edited outside the console
            if sync_msg:
                msg, cfg = sync_msg, editor.saved
            try:  # a broken data file shows up in its tab instead of closing the console
                st = core.read_json(core.STATE)
                if name in ("Health", "Profiles"):
                    m = os.path.getmtime(inv.SVC_FILE) if os.path.exists(inv.SVC_FILE) else None
                    if m != svc_mtime:  # services.json rewritten (the UAC prompt was approved): look again now
                        svc_mtime, svc_c.t = m, -1e9
                audio = (svc_c.get() or {}) if name == "Health" else {}
                if editor.prompt and name in EDIT_TABS:
                    body = editor.prompt_view(cw)
                elif editor.picker and name in EDIT_TABS:
                    body = editor.picker_view(cw)
                elif name == "AI":
                    body = review.view(editor.saved, cw)
                elif name == "Settings":
                    body = editor.settings_view(cw)
                elif name == "Overview":
                    body = tab_overview(cfg, st, plans, cpu.percent(), g_c.get(), cons_c.get(), dsk_c.get(),
                                        ts_c.get(), cw)
                elif name == "Health":
                    health.refresh()
                    body = tab_health(cfg, health, inv_c.get(), audio, cw)
                elif name == "Profiles":
                    body = tab_profiles(editor, st, plans, order, cw)
                elif name == "History":
                    body = tab_history(plans, cw, cfg)
                else:
                    if report[0] is None:
                        report = (rep.report_data(report[1]), report[1])
                    body = tab_report(*report, cw, cfg)
            except Exception as e:  # noqa: BLE001
                body = th.section(name, Text(f"Cannot show this tab: {type(e).__name__}: {e}", style=th.BAD))
            lines = console.render_lines(Padding(body, (1, 0, 0, 0)), console.options.update(width=cw, height=None),
                                         pad=False)
            head = logo(cw, h)
            bar_row = len(head.split()) + 2  # blank line, title, blank line, tab bar
            pending = bool(audio.get("new") or audio.get("missing"))
            foot = footer(name, "", pending, cw, editor, review)
            foot_h = len(console.render_lines(foot, console.options.update(width=cw), pad=False))
            if msg != msg_was:  # a message stays MSG_S seconds, then the line is empty again
                msg_was, msg_at = msg, time.monotonic()
            shown = msg if msg and time.monotonic() - msg_at < MSG_S else ""
            # rows: title block, tab bar, rule, [tab], rule with the scroll position, keys, blank, message
            view_h = max(h - bar_row - 5 - foot_h, 3)
            editor.view_h = view_h  # an open list fits its rows to it (from the next frame)
            offsets[tab] = min(offsets[tab], max(len(lines) - view_h, 0))
            off = offsets[tab]
            more = f"{off + 1}-{min(off + view_h, len(lines))} of {len(lines)}" if len(lines) > view_h else ""
            bar_text, spans = tab_bar(tab, cw)
            frame = (w, h, tab, off, more, shown, pending, tuple(footer_items(name, pending, editor, review)),
                     tuple(tuple((s.text, str(s.style)) for s in ln) for ln in lines[off:off + view_h]))
            if frame != last_frame:  # redraw only when something on screen changed
                last_frame = frame
                pad = " " * margin
                top = Text(pad + "─" * cw, style=th.FAINT)
                bottom = Text(pad + "─" * (cw - len(more) - 1 if more else cw), style=th.FAINT)
                if more:
                    bottom.append(" " + more, style=th.DIM)
                vis = lines[off:off + view_h]
                live.update(Group(Padding(head, (1, 0, 1, margin)), Text(pad) + bar_text, top,
                                  Lines(vis + [[]] * (view_h - len(vis)), margin), bottom,
                                  Padding(foot, (0, 0, 0, margin)), Text(""), message_line(shown, pad)),
                            refresh=True)
            end = time.monotonic() + 1.0
            while time.monotonic() < end:
                evs = inp.events(int(max(end - time.monotonic(), 0) * 1000))
                if not evs:
                    continue
                for k in evs:
                    if isinstance(k, tuple):  # ("click", x, y); the tab bar is screen row bar_row
                        _, x, y = k
                        hit = [i for i, (a, b) in enumerate(spans) if a <= x - margin < b]
                        if abs(y - bar_row) <= 1 and hit:
                            tab = hit[0]
                        continue
                    try:  # a failing key action shows its error instead of closing the console
                        quit_, msg, tab, inv_c, report = on_key(k, name, tab, msg, cfg, order, plans, editor, review,
                                                                health, inv_c, audio, pending, report, offsets, view_h)
                    except Exception as e:  # noqa: BLE001
                        quit_, msg = False, f"{type(e).__name__}: {e}"
                    if msg:
                        msg_was = None  # the same message again (S twice) shows for its full time again
                    cfg = editor.saved
                    if quit_:
                        return
                break


def on_key(k, name, tab, msg, cfg, order, plans, editor, review, health, inv_c, audio, pending, report, offsets,
           view_h):
    """One key on tab `name`; returns (quit, message, tab, inv_c, report). The message is the one of this key
    ("" for a key that says nothing: the previous message is not shown again)."""
    used, msg = False, ""
    if name == "AI" and (review.undoing is not None or k not in ("left", "right", "tab", "q", "esc")):
        used, m = review.key(k, editor)  # Esc in the undo list cancels it, elsewhere it quits
        msg = m or msg
    elif name in EDIT_TABS and (editor.prompt or editor.picker or k not in ("left", "right", "tab", "q")):
        # an open list or name prompt takes every key: Q / Tab do not act behind it (Esc closes it)
        used, m = editor.key(k, name, plans)
        msg = m or msg
    if used:
        pass
    elif k in ("left", "right", "tab"):
        tab = (tab + (-1 if k == "left" else 1)) % len(TABS)
    elif k in SCROLL:
        offsets[tab] = max(offsets[tab] + SCROLL[k](view_h), 0)
    elif k in ("q", "esc"):
        if editor.ask_quit():
            return True, msg, tab, inv_c, report
        msg = "Unsaved changes: S saves, Q again quits without saving"
    else:
        msg = handle_key(k, name, cfg, order, msg)
        if name == "Health" and k == "i" and inv_c.get():
            seen = core.read_json(inv.SEEN) or {}
            seen["hidden"] = (seen.get("hidden", []) + [inv.key(x) for x in inv_c.get()])[-500:]
            core.write_json(inv.SEEN, seen)
            inv_c = Cached(lambda: inv.visible()[:5], 5)
            msg = "Changes marked as seen"
        if name == "Health" and k == "a" and pending:
            msg = inv.apply_audio_services([n for n, _ in audio["new"]], audio["missing"])
        if name == "Health" and k == "r":
            health.refresh(force=True)
            msg = "Checking"
        if name == "Report" and k == "e":
            health.refresh()
            path = ex.export(cfg, health, hl.sensors_summary(hl.hwinfo()), report[1] if report[1] >= 7 else 14)
            msg = f"Saved {os.path.basename(path)}, {os.path.getsize(path) / 1024:.0f} KB. Read it before sharing"
        if name == "Report" and k in REPORT_DAYS:
            report = (None, REPORT_DAYS[k])
            offsets[tab] = 0
    return False, msg, tab, inv_c, report


SCROLL = {"up": lambda h: -1, "down": lambda h: 1, "wheel_up": lambda h: -3, "wheel_down": lambda h: 3,
          "pgup": lambda h: -h, "pgdn": lambda h: h, "home": lambda h: -10**6}


def handle_key(k, name, cfg, order, msg):
    """Tab-specific keys; returns the status message. Profile mode: on Overview and Profiles."""
    if name in ("Profiles", "Overview") and k == "a":
        if os.path.exists(core.OVERRIDE):
            os.remove(core.OVERRIDE)
        return "Mode auto"
    if name in ("Profiles", "Overview") and k.isdigit() and 1 <= int(k) <= len(order):
        p = order[int(k) - 1]
        if p not in cfg["profiles"]:  # added in the Profiles tab and not saved yet: the agent does not know it
            return f"Profile {p} is not saved yet: S saves it, then it can be forced"
        core.write_json(core.OVERRIDE, {"profile": p})
        return f"Mode manual: {cfg['profiles'][p]['label']}"
    return msg


if __name__ == "__main__":
    main()
