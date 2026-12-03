"""CRASHOUT "export for AI": one small Markdown file (≈ 20 KB) with what a language model needs to give tuning
advice: the machine with driver / BIOS versions, what was already done and what the user does not want
(config "notes", so the same advice is not given again), the profiles and their plans, the agent's own choices
(learned apps, calm apps), the background inventory with the measured cost of each third-party service, the recent
changes, the health findings and the usage report. No raw CSV and no user / computer name.
Written to export/crashout-<date>.md (the 5 newest are kept) and shown in Explorer, ready to drop in any AI chat.
Nothing is sent anywhere by this module."""
import glob
import os
import platform
import re
import subprocess
import time
import winreg

import pcopt_calm as calm
import pcopt_core as core
import pcopt_edit as ed
import pcopt_health as hl
import pcopt_inventory as inv
import pcopt_learn as learn
import pcopt_live as live
import pcopt_proposal as pr_
import pcopt_report as rep
import pcopt_settings as cs

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "export")
SVC_FILE = r"C:\ProgramData\PcOpt\services.json"
KEEP = 5

PROMPT = """You are helping tune a Windows desktop for low background load and the best performance in each use.
The data below comes from CRASHOUT, a local tool that switches the Windows power plan by activity (profiles) and
logs per-process CPU / RAM / disk I/O every minute. CPU figures are % of ONE core (100 % = 1 core busy).
Please:
1. Name the background processes that cost the most in each profile and say, for each, whether it is needed,
   can be trimmed (setting inside the app, startup entry, service start type) or is normal Windows work.
2. Point out anything abnormal in the health section and the likely cause.
3. Say whether each profile's plan fits its use.
4. Go through the third-party services and startup entries: which ones can start on demand instead.
Give concrete, reversible steps, the expected gain (use the measured numbers), and the risk. Respect the sections
"Already done" and "The user does not want". Do not suggest disabling security features (Defender, memory
integrity, UAC, Windows Update) or running scripts downloaded from the internet.
5. End with a CRASHOUT proposal as described in the last section, "How to answer", so the user can apply the
   changes that CRASHOUT itself can make with one key."""


def _cpu_name():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
    except OSError:
        return platform.processor()


def _bios():
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS") as k:
            v = lambda n: str(winreg.QueryValueEx(k, n)[0]).strip()  # noqa: E731
            return f"{v('BaseBoardManufacturer')} {v('BaseBoardProduct')}, BIOS {v('BIOSVersion')} ({v('BIOSReleaseDate')})"
    except OSError:
        return "?"


def _gpu_name():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=5, creationflags=core.NO_WINDOW)
        return r.stdout.strip() or "?"
    except (OSError, subprocess.TimeoutExpired):
        return "?"


def _ram_gb():
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                    ("avail", ctypes.c_ulonglong), ("a", ctypes.c_ulonglong), ("b", ctypes.c_ulonglong),
                    ("c", ctypes.c_ulonglong), ("d", ctypes.c_ulonglong), ("e", ctypes.c_ulonglong)]
    m = MS()
    m.len = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.total / 2**30


def build(cfg, health=None, sensors=None, days=14):
    """Text of the export."""
    plans = core.plan_names()
    L = [f"# CRASHOUT export, {time.strftime('%Y-%m-%d %H:%M')}", "", "## Request", "", PROMPT, "",
         "## Machine", "",
         f"- CPU: {_cpu_name()} ({os.cpu_count()} logical processors)",
         f"- RAM: {_ram_gb():.0f} GB",
         f"- GPU (name, VRAM, driver): {_gpu_name()}",
         f"- Board: {_bios()}",
         f"- Windows: {platform.version()}", ""]
    notes = cfg.get("notes", {})
    for title, k in (("Already done (do not suggest again)", "done"), ("The user does not want", "refused")):
        if notes.get(k):
            L += [f"## {title}", ""] + [f"- {x}" for x in notes[k]] + [""]
    L += ["## Profiles (highest priority first; the active profile sets the power plan)", "",
          "- Mode: " + ("act (plans, calm and services are applied)" if core.acting(cfg) else
                        "observe (profiles are only recognised and logged, nothing on the PC is changed)"), ""]
    rules = {}
    for r in cfg["rules"]:
        rules.setdefault(r["profile"], []).extend(r.get("prefix", []) + [os.path.basename(x) for x in r.get("path", [])])
    for p in sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]):
        pr = cfg["profiles"][p]
        g = core.plan_of(cfg, p)
        L.append(f"- **{pr['label']}** ({p}): " + ("plan not changed by this profile" if g is None else
                                                   f"plan \"{plans.get(g, g)}\": {ed.plan_summary(g)}"))
        L.append(f"  - starts when running: {', '.join(rules.get(p, [])) or '(none: default / no input)'}")
    lst = core.read_json(learn.FILE) or {}
    never = cfg.get("learn", {}).get("never", [])
    got = [f"{x} → {learn.profile_of(cfg, a) or 'off'} ({learn.WHY.get(learn.signal_of(a), a.get('why', '?'))})"
           for x, a in lst.get("apps", {}).items() if x not in never]
    smap = learn.signal_map(cfg)
    c, cst = cfg.get("calm", {}), core.read_json(calm.FILE) or {}
    L += ["", "## Agent choices", "",
          "- Signals (how new apps are learned): " + "; ".join(f"{s} ({learn.WHY[s]}) → {p or 'off'}"
                                                                 for s, p in smap.items()),
          "- Live signals (while they hold: start a profile, or \"stay\" = no away profile): "
          + "; ".join(f"{s} ({live.WHY[s]}) → {t or 'off'}" for s, t in live.targets(cfg).items()),
          "- Apps learned by behaviour: " + (", ".join(got) or "none yet"),
          "- Calm profiles (background apps at below-normal priority + EcoQoS): "
          + (", ".join(cfg["profiles"][p]["label"] for p in cfg["profiles"] if cfg["profiles"][p].get("calm")) or "none"),
          "  - always: " + (", ".join(c.get("apps", [])) or "-"),
          "  - chosen from usage: " + (", ".join(f"{a} ({cst.get('scores', {}).get(a, 0):.2f} %/core)"
                                                  for a in cst.get("auto", [])) or "-"),
          "  - never: " + (", ".join(c.get("never", [])) or "-")]
    st = core.read_json(inv.FILE) or {}
    it = st.get("inv")
    if it:
        use = rep.usage(14)
        cost = lambda exe: use.get(exe.removesuffix(".exe")) or use.get(exe)  # noqa: E731
        L += ["", "## Background inventory", "",
              "Third-party services (start type; measured average CPU % of one core / RAM MB over 14 days):", ""]
        for name, (disp, start, exe, win) in sorted(it["services"].items(), key=lambda x: x[1][1]):
            u = cost(exe) if not win else None
            if not win and (start.startswith("auto") or u):  # manual ones only if they ran in these 14 days
                L.append(f"- {inv._text(disp)} ({exe}): {start}" + (f"; {u[0]:.2f} % / {u[1]:.0f} MB" if u else ""))
        auto_win = sorted(inv._text(d) for d, s, _, w in it["services"].values() if w and s.startswith("auto"))
        L += ["", f"Windows services that start with Windows: {', '.join(auto_win)}"]
        on = [n for n, (_, e) in it["startup"].items() if e]
        off = [n for n, (_, e) in it["startup"].items() if not e]
        tk = inv._tasks_of(it)
        L += ["", f"Startup entries enabled: {', '.join(on) or '-'}", f"Startup entries disabled: {', '.join(off) or '-'}",
              "Third-party scheduled tasks: " + (", ".join(f"{n}{'' if e else ' (disabled)'}"
                                                         for n, e in sorted(tk.items()) if not inv._ms(n)) or "-"),
              "Microsoft scheduled tasks disabled: " + (", ".join(n for n, e in sorted(tk.items())
                                                                  if inv._ms(n) and not e) or "-")]
        svc = core.read_json(SVC_FILE)
        if svc:
            L += ["", "Third-party services started on demand by CRASHOUT (start type manual; started while a trigger "
                      f"holds, stopped {svc.get('hold_s', 60)} s after; @<profile> = while that profile is active):"]
            L += [f"- {n}: {', '.join(t) or 'never started by CRASHOUT'}" for n, t in svc.get("services", {}).items()]
        ch = inv.visible(st, {})
        if ch:
            L += ["", "Changes in the last 14 days:"] + [f"- {x['ts']}: {x['kind']} {x['name']}: {x['what']}"
                                                         + (f" ({x['detail']})" if x['detail'] else "") for x in ch]
    L += ["", f"Away ({cfg['profiles'][cfg['away_profile']]['label']} profile) after {cfg['away_after_s'] / 60:g} min without input; agent checks every "
          f"{cfg['poll_s']} s; a profile is kept {cfg['hold_s']} s after its app closes.", "",
          "## Monitor settings", ""]
    for path, label, unit, _ in cs.fields(cfg):
        if path[0] == "monitor":
            L.append(f"- {label}: {cs.shown(path, cs.get(cfg, path))} {unit}")
    L += ["", f"## Health (Windows event logs, last {hl.DAYS} days)", ""]
    if health is not None:
        for ok, label, n, last, what, eid in health.findings() or [(None, "not checked yet", 0, "", "", None)]:
            L.append(f"- [{'ok' if ok else 'ERROR' if ok is False else 'warning'}] {label}: {what}"
                     + (f", {n}x, last {last}" if n else "") + (f", event id {eid}" if eid else ""))
        d = health.data or {}
        for x in d.get("disks", []):
            L.append(f"- Disk {x['id']}: {x['name']} ({x['bus']}, {x['media']}, {x['gb']} GB): {x['health']} / {x['status']}")
        for x in d.get("crash", []):
            L.append(f"- App crash: {x['app']} ×{x['n']}, last {x.get('last', '?')}, module {x.get('module', '?')}, "
                     f"exception {x.get('code', '?')}")
        for dev, _, how in health.ts or []:
            L.append(f"- Tailscale peer {dev}: {how or 'idle'}")
    for what, val, detail in sensors or []:
        L.append(f"- {what}: {val} ({detail})")
    L += ["", f"## Usage, last {days} days", "", "```"] + rep.report_lines(days) + ["```", ""]
    L += [pr_.schema_text(cfg, plans), ""]
    text = "\n".join(L)
    for secret in {os.environ.get("USERNAME"), os.environ.get("COMPUTERNAME")} - {None, ""}:
        text = text.replace(secret, "<redacted>")
    return re.sub(r"S-1-5-21(-\d+){3,4}", "<SID>", text)  # the Windows account id inside some task names


def export(cfg, health=None, sensors=None, days=14):
    """Writes the file, keeps the newest KEEP, opens Explorer on it; returns the path."""
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"crashout-{time.strftime('%Y-%m-%d_%H%M')}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(build(cfg, health, sensors, days))
    for old in sorted(glob.glob(os.path.join(OUT, "crashout-*.md")))[:-KEEP]:
        os.remove(old)
    subprocess.Popen(["explorer", "/select,", path])
    return path
