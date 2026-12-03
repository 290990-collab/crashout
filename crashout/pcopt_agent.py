"""PC optimizer agent: picks a profile (audio / game / ai / normal / server) from the running processes and user
presence, and switches the Windows power plan on profile changes only (edge-triggered: a plan chosen by hand stays
until the next change). Runs at logon as the scheduled task "PcOptAgent" (pythonw, no window, normal user rights).
On top of that:
- pcopt_learn: learns the profile of new apps from what they do (ASIO driver, fullscreen + GPU, GPU compute);
- pcopt_live: live signals (call, recording, render, media, download, remote, battery) start a profile or keep the
  away profile off ("stay") while they hold;
- pcopt_calm: calm background apps while a calm profile runs;
- pcopt_alerts: every hour, serious errors in the event log -> Windows notification;
- pcopt_inventory: programs / services / startup entries / tasks added or removed (event driven, own thread).
Observe mode (config "mode": "observe"): the profile is still recognised, logged and shown, but no plan, calm or
service is changed; each switch logs what act mode would have done. Back to act: the current profile's plan is set
at once. A profile without "plan" leaves the plan alone in either mode.
A missing power plan falls back to Balanced (one notification), it is not retried every poll.
State for the TUI in state.json; manual override from the TUI in override.json; transitions in logs/ (with the
apps calmed during the profile that ends), config changes in logs/settings.jsonl (every edit the agent loads, from
the console or by hand, so the report can say when the monitor thresholds changed)."""
import ctypes
import json
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcopt_core as core  # noqa: E402
import pcopt_calm as calm  # noqa: E402
import pcopt_alerts as alerts  # noqa: E402
import pcopt_learn as learn  # noqa: E402
import pcopt_live as live  # noqa: E402
import pcopt_inventory as inventory  # noqa: E402

ERRLOG = os.path.join(core.LOGDIR, "agent.err")
SETTINGS_LOG = os.path.join(core.LOGDIR, "settings.jsonl")
BALANCED = "381b4222-f694-41f0-9685-ff5bb260df2e"
_last_err: dict = {}


def _log_error(where: str) -> None:
    """Appends the traceback; the same error is written at most once an hour (a stuck one cannot grow the file)."""
    tb = traceback.format_exc()
    now = time.time()
    if now - _last_err.get((where, tb), 0) < 3600:
        return
    _last_err[(where, tb)] = now
    os.makedirs(core.LOGDIR, exist_ok=True)
    with open(ERRLOG, "a", encoding="utf-8") as f:
        f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {where}\n{tb}\n")


def _log_note(where: str, text: str) -> None:
    """One line in agent.err, at most once an hour for the same text (no traceback: not an exception)."""
    now = time.time()
    if now - _last_err.get((where, text), 0) < 3600:
        return
    _last_err[(where, text)] = now
    os.makedirs(core.LOGDIR, exist_ok=True)
    with open(ERRLOG, "a", encoding="utf-8") as f:
        f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} {where}\n{text}\n\n")


def _single_instance() -> None:
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\PcOptAgent")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        sys.exit("PcOptAgent already running")


_missing: set = set()


def _toast(title: str, body: str) -> None:
    """Notification without blocking the loop (PowerShell needs about a second)."""
    threading.Thread(target=alerts.toast, args=(title, body), daemon=True).start()


def apply_plan(want: str, label: str) -> str:
    """Sets the plan; if it no longer exists, Balanced instead and one notification. Returns the active plan."""
    try:
        core.set_plan(want)
        return want
    except RuntimeError:
        _log_error(f"plan for {label}")
        if want not in core.plan_names():
            if want not in _missing:
                _missing.add(want)
                _toast("CRASHOUT: power plan missing",
                             f"The plan of the {label} profile no longer exists: Balanced is used. "
                             "Choose another one in Profiles (P).")
            try:
                core.set_plan(BALANCED)
            except RuntimeError:
                pass
        return core.active_plan()


def plan_decision(cfg: dict, prev, target: str, cur_plan: str) -> tuple:
    """(applied, plan to set or None) on a switch from prev to target. Not applied in observe mode or for a profile
    without a plan. prev None = first pass after start: only a plan this agent would have set for a higher profile
    (left behind by a crash / reboot) is fixed; a plan picked by hand is left alone."""
    want = core.plan_of(cfg, target)
    if not core.acting(cfg) or want is None:
        return False, None
    if prev is None:
        base = cfg["profiles"][cfg["default_profile"]]["priority"]
        ours = {core.plan_of(cfg, p) for p, v in cfg["profiles"].items() if v["priority"] > base} - {None}
        if not (cfg["profiles"][target]["priority"] > base or cur_plan in ours):
            return False, None
    return True, (want if want != cur_plan else None)


def _flat(d: dict, pre: str = "") -> dict:
    """{"monitor.interval_s": 10, ...}: dicts are walked, any other value (lists included) is one leaf."""
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flat(v, pre + k + "."))
        else:
            out[pre + k] = v
    return out


def config_changes(old: dict, new: dict) -> list:
    """[[key, old value, new value]] between two configs, notes left out (free text, not settings)."""
    a, b = _flat({k: v for k, v in old.items() if k != "notes"}), _flat({k: v for k, v in new.items() if k != "notes"})
    return [[k, a.get(k), b.get(k)] for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]


def log_settings(changes: list) -> None:
    os.makedirs(core.LOGDIR, exist_ok=True)
    if os.path.exists(SETTINGS_LOG) and os.path.getsize(SETTINGS_LOG) > 1 << 20:
        os.replace(SETTINGS_LOG, SETTINGS_LOG + ".1")
    with open(SETTINGS_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "changes": changes}, ensure_ascii=False) + "\n")


def first_config() -> tuple:
    """(config, mtime); a missing or invalid config.json is retried every 30 s instead of ending the agent."""
    while True:
        try:
            m = os.path.getmtime(core.CONFIG)
            return core.load_config(), m
        except Exception:  # noqa: BLE001
            _log_error("config at start rejected, retry in 30 s")
            time.sleep(30)


def main() -> None:
    _single_instance()
    cfg, cfg_mtime = first_config()
    replan = False          # the plan of the active profile was changed in the config: apply it now
    last_seen: dict = {}
    profile = None          # None until the first decision
    since = core.now_s()
    calmer, alerter, learner, calmed = calm.Calmer(), alerts.Alerts(), learn.Learner(), 0
    sensor, on, stay = live.Live(), {}, False
    inventory.Inventory(notify=alerts.toast).start()
    last_st, last_write = None, 0.0
    while True:
        try:
            m = os.path.getmtime(core.CONFIG)
            if m != cfg_mtime:
                cfg_mtime = m
                try:
                    new = core.load_config()
                except Exception:  # noqa: BLE001  (bad edit: keep the previous config, say why)
                    new = None
                    _log_error("config reload rejected, previous config kept")
                if new is not None:
                    changes = config_changes(cfg, new)
                    if changes:
                        log_settings(changes)
                    if profile in new["profiles"] and (core.plan_of(new, profile) != core.plan_of(cfg, profile) or
                                                       core.acting(new) and not core.acting(cfg)):
                        replan = True  # its plan changed, or back from observe to act
                    cfg = new
            now = core.now_s()
            names, paths = core.process_snapshot(core.needs_paths(cfg))
            eff, eff_all = cfg, cfg
            try:
                for exe, prof, sig in learner.step(cfg, core.LAST_PROCS, now):
                    _toast("CRASHOUT learned an app",
                           f"{exe.removesuffix('.exe')} → {cfg['profiles'][prof]['label']}: {learn.WHY[sig]}. "
                           "Profiles ▸ X forgets it.")
                eff_all = dict(cfg, rules=cfg["rules"] + learner.rules(cfg))        # never calmed
                eff = dict(cfg, rules=cfg["rules"] + learner.active_rules(cfg, core.LAST_PROCS))  # pick the profile
            except Exception:  # noqa: BLE001
                _log_error("learn")
            matched = core.match_profiles(eff, names, paths)
            try:
                on = sensor.step(cfg, now, getattr(learner, "g", None) if getattr(learner, "gpu", None) else None)
                for name in sensor.errors:
                    _log_note("live", f"reader {name} failed: its signal is off until it works again")
                matched, stay = live.apply(cfg, on, matched)
            except Exception:  # noqa: BLE001
                on, stay = {}, False
                _log_error("live")
            idle = core.idle_seconds()
            away = idle >= cfg["away_after_s"] and not stay
            ov = core.read_json(core.OVERRIDE)
            override = ov.get("profile") if ov else None
            if override is not None and override not in cfg["profiles"]:  # profile gone from the config: auto
                override = None
            target = core.decide(cfg, set(matched), last_seen, now, away, override)
            cur_plan = core.active_plan()
            act = core.acting(cfg)
            if target != profile:
                apply, want = plan_decision(cfg, profile, target, cur_plan)
                if want:
                    cur_plan = apply_plan(want, cfg["profiles"][target]["label"])
                entry = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": profile, "to": target,
                         "why": matched.get(target) or (["override"] if override else ["away"] if away else []),
                         "plan": cur_plan, "applied": apply}
                if not act:  # what act mode would have done
                    entry["observe"] = True
                    entry["would"] = {"plan": core.plan_of(cfg, target), "calm": calm.wanted(cfg, target)}
                done = calmer.take_period()
                if done:
                    entry["calmed"] = done  # apps calmed while the profile that ends ("from") ran
                core.log_transition(entry)
                profile, since, replan = target, now, False
            elif replan:
                replan = False
                want = core.plan_of(cfg, profile)
                if act and want and want != cur_plan:
                    cur_plan = apply_plan(want, cfg["profiles"][profile]["label"])
                    core.log_transition({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "from": profile, "to": profile,
                                         "why": ["plan changed"], "plan": cur_plan, "applied": True})
            try:
                calmed = calmer.step(eff_all, profile if act else None, core.LAST_PROCS,  # observe: all put back
                                     core.LAST_PARENTS)
            except Exception:  # noqa: BLE001
                _log_error("calm")
            alerter.tick(cfg, now)
            st = {"profile": profile, "since": since, "override": override, "matched": matched, "away": away,
                  "plan": cur_plan, "pid": os.getpid(), "calmed": calmed,
                  "mode": "act" if act else "observe", "live": on, "stay": stay}
            if st != last_st or now - last_write >= 5:  # a change at once, else a heartbeat every 5 s
                core.write_json(core.STATE, dict(st, idle_s=round(idle), updated=now))
                last_st, last_write = st, now
        except Exception:  # noqa: BLE001  (keep running; every failure is written to logs/agent.err)
            _log_error("loop")
        time.sleep(cfg["poll_s"])


if __name__ == "__main__":
    main()
