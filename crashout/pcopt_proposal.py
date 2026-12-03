"""AI proposals: a list of changes an assistant suggests after reading the export (Report ▸ E), reviewed in the AI tab
and applied only to what the user selects. Nothing in a proposal runs: every change is one of the operations
below, applied to a copy of the config and checked with core.check_config after each step, so a change that
would make the config invalid is refused alone (with the reason) and the rest still applies.

Format (JSON, also inside a ```json block of a longer answer):
  {"crashout_proposal": 1, "summary": "...", "changes": [{"op": "...", ..., "why": "..."}, ...]}
Operations: add_profile, set_profile, remove_profile, add_rule, remove_app, set_signal, calm_app, set_setting,
note (text or a script for the user to read: never run), admin (an action from the administrator catalog, applied
by the monitor after one UAC prompt: pcopt_admin).
Where it comes from: a file named crashout-proposal*.json / .txt / .md in the Downloads folder (found by the
console on its own), or the clipboard (I in the AI tab). State in proposal.json; every import / apply / discard
in logs/proposals.jsonl."""
import copy
import ctypes
import glob
import json
import os
import re
import time

import pcopt_core as core

FORMAT = 1
FILE = os.path.join(core.HERE, "proposal.json")
LOG = os.path.join(core.LOGDIR, "proposals.jsonl")
MAX_BYTES = 1 << 20
MAX_CHANGES = 2000
NAME_GLOB = "crashout-proposal*"
OPS = ("add_profile", "set_profile", "remove_profile", "add_rule", "remove_app", "set_signal", "calm_app",
       "set_setting", "note", "admin")
PROFILE_FIELDS = ("label", "priority", "plan", "calm")
CALM_LISTS = ("always", "never", "auto")
APPLY_OPS = OPS[:8]  # the ones that change config.json


# ---------------- reading ----------------
def parse_text(text: str) -> dict:
    """The proposal in an AI answer: the whole text as JSON, else the first ```json block (or bare {...}) that has
    "crashout_proposal". Raises ValueError saying what is missing."""
    if len(text.encode("utf-8", "replace")) > MAX_BYTES:
        raise ValueError("the proposal is larger than 1 MB")
    cands = [text.strip()]
    cands += re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    i = text.find("{")
    if i >= 0:
        cands.append(text[i:text.rfind("}") + 1])
    for c in cands:
        try:
            obj = json.loads(c)
        except ValueError:
            continue
        if isinstance(obj, dict) and "crashout_proposal" in obj:
            return normalize(obj)
    raise ValueError('no CRASHOUT proposal found (a JSON object with "crashout_proposal")')


def normalize(obj: dict) -> dict:
    if obj.get("crashout_proposal") != FORMAT:
        raise ValueError(f"proposal format {obj.get('crashout_proposal')!r}: this CRASHOUT reads format {FORMAT}")
    ch = obj.get("changes")
    if not isinstance(ch, list) or not ch:
        raise ValueError("the proposal has no changes")
    if len(ch) > MAX_CHANGES:
        raise ValueError(f"the proposal has {len(ch)} changes, at most {MAX_CHANGES} are read")
    summary = obj.get("summary")
    return {"summary": clean(summary[:2000]) if isinstance(summary, str) else "",
            "changes": [c if isinstance(c, dict) else {"op": "?", "raw": c} for c in ch]}


# ---------------- applying ----------------
def _prof(cfg, p, new=False):
    if not isinstance(p, str) or not core.PROFILE_RE.match(p):
        raise ValueError(f"profile name {p!r}: 1-20 lower-case letters or _")
    if new and p in cfg["profiles"]:
        raise ValueError(f"profile {p!r} exists already")
    if not new and p not in cfg["profiles"]:
        raise ValueError(f"no profile {p!r}")
    return p


def _list(v, what):
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise ValueError(f"{what} must be a list of texts")
    return [x.strip() for x in v]


def remove_profile(cfg: dict, p: str) -> None:
    """Removes a profile and everything that points at it (rules, signals, its monitor interval). The default and
    the away profile cannot be removed."""
    if p in (cfg["default_profile"], cfg["away_profile"]):
        raise ValueError(f"{p!r} is the default or the away profile: choose another one first")
    del cfg["profiles"][p]
    cfg["rules"] = [r for r in cfg["rules"] if r.get("profile") != p]
    sig = cfg.get("signals")
    if isinstance(sig, dict):
        for s, t in list(sig.items()):
            if t == p:
                sig[s] = None
    ip = cfg.get("monitor", {}).get("interval_s_by_profile")
    if isinstance(ip, dict):
        ip.pop(p, None)


def remove_app(cfg: dict, p: str, app) -> bool:
    """Removes an app or folder from the rules of profile p; True if it was there. A rule left without apps is
    dropped, also one with hours / days: alone those would start the profile by time, which it did not do before."""
    found, keep = False, []
    for r in cfg["rules"]:
        if r.get("profile") == p and any(app in r.get(k, []) for k in ("prefix", "path")):
            found = True
            for k in ("prefix", "path"):
                if app in r.get(k, []):
                    r[k] = [x for x in r[k] if x != app]
                    if not r[k]:
                        del r[k]
            if not r.get("prefix") and not r.get("path"):
                continue
        keep.append(r)
    cfg["rules"] = keep
    return found


def setting_paths() -> dict:
    """{"poll_s": ("poll_s",), "monitor.interval_s": (...), ...}: the settings a proposal may change (the
    Settings tab fields)."""
    import pcopt_settings as cs
    return {".".join(f[0]): f[0] for f in cs.FIELDS}


def apply_one(cfg: dict, c: dict) -> None:
    """Applies one change to cfg in place; ValueError if it cannot be applied (cfg may be half changed: the caller
    works on a copy)."""
    op = c.get("op")
    if op == "add_profile":
        p = _prof(cfg, c.get("profile"), new=True)
        if p == core.STAY:
            raise ValueError(f"{core.STAY!r} cannot be a profile name")
        prof = {"label": c.get("label") or p.replace("_", " ").capitalize(), "priority": c.get("priority", 15)}
        if c.get("plan"):
            prof["plan"] = c["plan"]
        if c.get("calm"):
            prof["calm"] = c["calm"]
        cfg["profiles"][p] = prof
    elif op == "set_profile":
        p = _prof(cfg, c.get("profile"))
        f = c.get("fields")
        if not isinstance(f, dict) or not f or set(f) - set(PROFILE_FIELDS):
            raise ValueError(f"fields must set some of {', '.join(PROFILE_FIELDS)}")
        for k, v in f.items():
            if k == "plan" and v is None:
                cfg["profiles"][p].pop("plan", None)
            else:
                cfg["profiles"][p][k] = v
    elif op == "remove_profile":
        remove_profile(cfg, _prof(cfg, c.get("profile")))
    elif op == "add_rule":
        p = _prof(cfg, c.get("profile"))
        r = {"profile": p}
        for k in ("prefix", "path", "hours", "days"):
            v = _list(c.get(k), k)
            if v:
                r[k] = [x.lower() for x in v] if k in ("prefix", "days") else v
        if len(r) == 1:
            raise ValueError("a rule needs prefix, path, hours or days")
        taken = {x for q in cfg["rules"] for x in q.get("prefix", [])}
        dup = [x for x in r.get("prefix", []) if x in taken]
        if dup:
            raise ValueError(f"already in a rule: {', '.join(dup)}")
        cfg["rules"].append(r)
    elif op == "remove_app":
        p, app = _prof(cfg, c.get("profile")), c.get("app")
        if not remove_app(cfg, p, app):
            raise ValueError(f"{app!r} is not an app of {p!r}")
    elif op == "set_signal":
        s = c.get("signal")
        if s not in core.SIGNALS + core.LIVE:
            raise ValueError(f"unknown signal {s!r}")
        cfg.setdefault("signals", {})[s] = c.get("target")
    elif op == "calm_app":
        app, lst = c.get("app"), c.get("list")
        if not isinstance(app, str) or not app.strip() or lst not in CALM_LISTS:
            raise ValueError(f"calm_app needs an app and list = {' / '.join(CALM_LISTS)}")
        app = app.strip().lower()
        cm = cfg.setdefault("calm", {})
        for k in ("apps", "never"):
            cm.setdefault(k, [])
            if app in cm[k]:
                cm[k].remove(app)
        if lst != "auto":
            cm["apps" if lst == "always" else "never"].append(app)
    elif op == "set_setting":
        paths, key = setting_paths(), c.get("key")
        by = "monitor.interval_s_by_profile."
        if isinstance(key, str) and key.startswith(by):  # any profile, as the schema says
            _prof(cfg, key[len(by):])
            path = tuple(key.split("."))
        elif key in paths:
            path = paths[key]
        else:
            raise ValueError(f"setting {key!r} cannot be changed by a proposal")
        import pcopt_settings as cs
        cs.put(cfg, path, c.get("value"))
    else:
        raise ValueError("not a config change" if op in OPS else f"unknown change {op!r}")


def apply(cfg: dict, changes: list, selected: list) -> tuple:
    """(new config, {index: reason} for the selected changes that were refused). Each selected config change is
    tried on its own, in order, and kept only if the config is still valid after it."""
    out, errors = copy.deepcopy(cfg), {}
    for i, c in enumerate(changes):
        if not selected[i] or c.get("op") not in APPLY_OPS:
            continue
        trial = copy.deepcopy(out)
        try:
            apply_one(trial, c)
            core.check_config(trial)
        except ValueError as e:
            errors[i] = str(e).removeprefix("config: ")
            continue
        except (TypeError, KeyError, AttributeError) as e:  # a field of the wrong kind (a list where a name goes)
            errors[i] = f"malformed change ({type(e).__name__})"
            continue
        out = trial
    return out, errors


# ---------------- what the review shows ----------------
def new_labels(changes: list) -> dict:
    """{profile: label} of the profiles the proposal adds (their rules are grouped under the same name)."""
    return {c["profile"]: c.get("label") if isinstance(c.get("label"), str) else c["profile"]
            for c in changes if c.get("op") == "add_profile" and isinstance(c.get("profile"), str)}


def group_of(cfg: dict, c: dict, labels: dict | None = None) -> str:
    op = c.get("op")
    if op in ("add_profile", "set_profile", "remove_profile", "add_rule", "remove_app"):
        p = c.get("profile")
        if not isinstance(p, str):
            return "Profiles"
        lab = (labels or {}).get(p) or cfg["profiles"].get(p, {}).get("label")
        return f"Profile {lab if isinstance(lab, str) else p}"
    return {"set_signal": "Signals", "calm_app": "Calm", "set_setting": "Settings",
            "note": "Suggestions (shown, never applied)", "admin": "Needs administrator"}.get(op, "Not understood")


def clean(s, keep_lines=False) -> str:
    """Text from a proposal made safe to print: control characters (an escape sequence could drive the terminal)
    become "?"; newlines are kept only where asked (a script)."""
    s = str(s)
    return "".join(ch if ch.isprintable() or (keep_lines and ch == "\n") else "?" for ch in s)


def describe(c: dict) -> str:
    """One line for the change, plain text (shown with rich Text: no markup from the proposal is interpreted).
    A field of the wrong kind gives "malformed", never an error."""
    try:
        return clean(_describe(c))
    except (TypeError, KeyError, AttributeError, ValueError):
        return clean(f"malformed {c.get('op')}: {json.dumps(c, ensure_ascii=False, default=str)[:200]}")


def _describe(c: dict) -> str:
    op = c.get("op")
    s = lambda v: json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v  # noqa: E731
    if op == "add_profile":
        extra = [f"priority {c.get('priority', 15)}"] + (["calm"] if c.get("calm") else []) + \
                ([f"plan {str(c['plan'])[:8]}"] if c.get("plan") else ["plan not changed"])
        return f"new profile {c.get('profile')} ({', '.join(extra)})"
    if op == "set_profile":
        return "set " + ", ".join(f"{k} = {s(v)}" for k, v in (c.get("fields") or {}).items())
    if op == "remove_profile":
        return f"remove the profile {c.get('profile')}"
    if op == "add_rule":
        parts = [f"{k} {', '.join(_safe_list(c.get(k)))}" for k in ("prefix", "path", "hours", "days") if c.get(k)]
        return "starts with " + "; ".join(parts) if parts else "empty rule"
    if op == "remove_app":
        return f"remove {c.get('app')}"
    if op == "set_signal":
        return f"{c.get('signal')} → {c.get('target') or 'off'}"
    if op == "calm_app":
        return f"{c.get('app')}: {c.get('list')}"
    if op == "set_setting":
        return f"{c.get('key')} = {s(c.get('value'))}"
    if op == "note":
        return str(c.get("text") or "")[:500] + ("   (has a script: read it in proposal.json)" if c.get("script") else "")
    if op == "admin":
        import pcopt_admin as adm
        return adm.describe(c)
    return f"not understood: {json.dumps(c, ensure_ascii=False)[:200]}"


def _safe_list(v):
    return [str(x) for x in v] if isinstance(v, list) else [str(v)]


def default_selected(changes: list) -> list:
    """Config changes start selected, administrator actions do not (each one is opted into)."""
    return [c.get("op") in APPLY_OPS for c in changes]


# ---------------- what the AI is told ----------------
EXAMPLE = {"crashout_proposal": FORMAT, "summary": "Streaming gets its own profile; Discord is never slowed down.",
           "changes": [
               {"op": "add_profile", "profile": "streaming", "label": "Streaming", "priority": 27, "calm": True,
                "why": "OBS runs 2 h a day next to games"},
               {"op": "add_rule", "profile": "streaming", "prefix": ["obs64.exe"], "why": "starts it"},
               {"op": "calm_app", "app": "discord.exe", "list": "never", "why": "voice chat while playing"},
               {"op": "set_signal", "signal": "recording", "target": "streaming", "why": "any recorder counts"},
               {"op": "admin", "action": "service_start", "service": "SomeVendorUpdater", "start": "manual",
                "why": "0.4 %/core all day, only needed to update"},
               {"op": "note", "text": "Turn off the overlay in the app's settings: it costs 1 %/core in games.",
                "why": "not something CRASHOUT can change"}]}


def schema_text(cfg: dict, plans: dict) -> str:
    """The "How to answer" section of the export (and docs/config-schema.md with cfg=None): everything an AI that
    has never heard of CRASHOUT needs to write a proposal this version reads. Built from the code's own lists and
    bounds, so it cannot drift from what is checked."""
    import pcopt_admin as adm
    import pcopt_learn as learn
    import pcopt_live as live
    import pcopt_settings as cs
    bounds = {k: (lo, hi) for k, lo, hi, _ in core.BOUNDS}
    L = ["## How to answer: a CRASHOUT proposal", "",
         "After your explanation, end the answer with ONE JSON code block in exactly this format (also offer it as a",
         "file named `crashout-proposal.json` if you can create files). The user imports it into CRASHOUT, sees every",
         "change with your reason, and picks what to apply. Nothing in it runs by itself.", "",
         "Rules:",
         "- Use only the operations listed here; anything else (an app setting, a BIOS option, a command) goes in a",
         "  `note`, with an optional `script` text the user may read and run by hand.",
         "- Give each change a short `why` with the measured number when there is one.",
         "- Do not propose what the sections \"Already done\" or \"The user does not want\" list.",
         "- Profile names: 1-20 lower-case letters or `_` (not `stay`). Exe names are lower case, matched as prefixes.",
         f"- At most {MAX_CHANGES} changes; changes are applied in order (add a profile before its rules).", "",
         "### Operations", "",
         "| op | fields | does |", "|---|---|---|",
         "| `add_profile` | `profile`, `label`, `priority` (-1000..1000, higher wins), `plan` (GUID, optional), "
         "`calm` (bool) | a new profile |",
         "| `set_profile` | `profile`, `fields` {label, priority, plan (null: leave the plan alone), calm} | changes one |",
         "| `remove_profile` | `profile` | removes it, its rules and signals (not the default or away profile) |",
         "| `add_rule` | `profile` + any of `prefix` [exe names], `path` [folders], `hours` [\"HH:MM-HH:MM\"], "
         "`days` [mon..sun] | the profile starts while one of the apps runs, within the hours / days if given; "
         "hours alone start it by time |",
         "| `remove_app` | `profile`, `app` | removes an app or folder from its rules |",
         "| `set_signal` | `signal`, `target` (profile, `stay` for live signals, or null = off) | see Signals |",
         "| `calm_app` | `app`, `list` (always / never / auto) | background app slowed down in calm profiles |",
         "| `set_setting` | `key`, `value` | see Settings |",
         "| `note` | `text`, `script` (optional) | shown to the user, never applied |",
         "| `admin` | `action` + its fields | needs administrator rights, see Administrator actions |", "",
         "### Signals", "",
         "Learned (an app doing this is learned into the target profile): "
         + "; ".join(f"`{s}` = {learn.WHY[s]}" for s in core.SIGNALS) + ".",
         "Live (while it holds: the target profile competes, `stay` keeps the PC from the away profile): "
         + "; ".join(f"`{s}` = {live.WHY[s]}" for s in core.LIVE) + ".", "",
         "### Settings (`set_setting` keys)", "", "| key | meaning | allowed |", "|---|---|---|"]
    num = lambda x: f"{int(x)}" if float(x).is_integer() else f"{x:g}"  # noqa: E731
    for path, label, unit, ch in cs.FIELDS:
        k, label = ".".join(path), label.strip()
        if path[:2] == ("monitor", "interval_s_by_profile"):
            k, label, lo_hi = "monitor.interval_s_by_profile.<profile>", "Monitor sample interval in that profile", (1, 600)
        elif path == ("away_after_s",):
            label, unit, lo_hi = "Seconds without input before the away profile", "s", bounds[path]
        else:
            lo_hi = bounds.get(path)
        allowed = (f"{num(lo_hi[0])}..{num(lo_hi[1])}" if lo_hi else " / ".join(map(str, ch))) + (f" {unit}" if unit else "")
        L.append(f"| `{k}` | {label} | {allowed} |")
    L += ["", "### Administrator actions (`admin`)", "",
          "Applied only after the user accepts them one by one and confirms an administrator prompt; reversible. "
          "Core Windows services (security, update, network, audio, the scheduler) are refused.", ""]
    L += [f"- `{a}`: {d}" for a, d in adm.CATALOG.items()]
    L += [f"- power plan settings: {', '.join(f'`{k}` ({v[2]}..{v[3]}{(' ' + v[4]) if v[4] else ''})' for k, v in adm.PLAN_SETTINGS.items())}"]
    if cfg is not None:
        L += ["", "### This PC", "", "Power plans (GUID: name): " + "; ".join(f"`{g}`: {n}" for g, n in plans.items()),
              "Profiles now: " + "; ".join(f"`{p}` ({v['label']}, priority {v['priority']})"
                                           for p, v in cfg["profiles"].items()),
              f"Default profile `{cfg['default_profile']}`, away profile `{cfg['away_profile']}`, "
              f"mode `{cfg.get('mode', 'act')}`."]
    ex = json.dumps({k: v for k, v in EXAMPLE.items() if k != "changes"}, ensure_ascii=False)[:-1]
    L += ["", "### Example", "", "```json", ex + ', "changes": [']
    L += [" " + json.dumps(c, ensure_ascii=False) + ("," if i < len(EXAMPLE["changes"]) - 1 else "")
          for i, c in enumerate(EXAMPLE["changes"])]
    L += ["]}", "```"]
    return "\n".join(L)


DOC = os.path.join(core.HERE, "..", "docs", "config-schema.md")


def schema_doc() -> str:
    """docs/config-schema.md: the same text the export gives an AI, for people reading the repository."""
    return ("# CRASHOUT proposal format\n\n"
            "This file is generated from the code (`pcopt_proposal.schema_text`); the export (Report ▸ E) ends with "
            "the same text plus the power plans and profiles of the PC. A test fails if the two drift apart.\n\n"
            + schema_text(None, {}) + "\n")


def write_doc() -> None:
    os.makedirs(os.path.dirname(DOC), exist_ok=True)
    with open(DOC, "w", encoding="utf-8", newline="\n") as f:
        f.write(schema_doc())


# ---------------- state, import ----------------
def _log(event: str, **kw) -> None:
    os.makedirs(core.LOGDIR, exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(dict({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "event": event}, **kw),
                           ensure_ascii=False) + "\n")


def load_state() -> dict:
    st = core.read_json(FILE) if os.path.exists(FILE) else None
    return st if isinstance(st, dict) else {"current": None, "seen": {}}


def save_state(st: dict) -> None:
    core.write_json(FILE, st)


def take(st: dict, text: str, source: str) -> dict:
    """Makes `text` the current proposal (replaces the one there); returns it. ValueError if it is no proposal."""
    p = parse_text(text)
    p.update(source=source, imported=time.strftime("%Y-%m-%d %H:%M:%S"),
             selected=default_selected(p["changes"]))
    st["current"] = p
    save_state(st)
    _log("imported", source=source, changes=len(p["changes"]))
    return p


def close(st: dict, event: str, **kw) -> None:
    """The current proposal is applied or discarded: logged, and gone from the review."""
    cur = st.get("current") or {}
    _log(event, source=cur.get("source"), **kw)
    st["current"] = None
    save_state(st)


def downloads_dir() -> str:
    """The user's Downloads folder (it can be moved, so asked to Windows), else ~/Downloads."""
    try:
        guid = (ctypes.c_ubyte * 16).from_buffer_copy(
            bytes.fromhex("90e24d373f126545916439c4925e467b"))  # FOLDERID_Downloads 374DE290-123F-4565-9164-39C4925E467B
        ptr = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr)) == 0:
            path = ptr.value
            ctypes.windll.ole32.CoTaskMemFree(ptr)
            return path
    except (OSError, AttributeError):
        pass
    return os.path.join(os.path.expanduser("~"), "Downloads")


def scan(st: dict, folder: str | None = None):
    """The newest crashout-proposal* file in Downloads not seen yet, as (path, text), or None. Seen files are
    remembered by name and time, so a file is offered once; a file that is no proposal is remembered too."""
    folder = folder or downloads_dir()
    seen = st.setdefault("seen", {})
    files = []
    for f in glob.glob(os.path.join(folder, NAME_GLOB)):
        if os.path.splitext(f)[1].lower() not in (".json", ".txt", ".md"):
            continue
        try:
            m, size = os.path.getmtime(f), os.path.getsize(f)
        except OSError:
            continue
        if seen.get(os.path.basename(f)) != m and size <= MAX_BYTES:
            files.append((m, f))
    if not files:
        return None
    m, f = max(files)
    for mm, ff in files:
        seen[os.path.basename(ff)] = mm
    if len(seen) > 200:
        st["seen"] = dict(sorted(seen.items(), key=lambda kv: kv[1])[-200:])
    try:
        with open(f, encoding="utf-8", errors="replace") as fh:
            return f, fh.read()
    except OSError:
        return None


def clipboard_text() -> str:
    """Unicode text on the clipboard, "" if there is none."""
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.GetClipboardData.restype = ctypes.c_void_p
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not u32.OpenClipboard(None):
        return ""
    try:
        h = u32.GetClipboardData(13)  # CF_UNICODETEXT
        if not h:
            return ""
        p = k32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else ""
        finally:
            k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()

