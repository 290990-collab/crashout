"""Live signals: what the user is doing right now, read every agent poll. Unlike the learned signals (pcopt_learn,
which teach an app to a profile) a live signal holds while its condition holds, and the config sends it to:
- a profile: that profile competes like one started by an app (priority, hold_s);
- "stay": the PC is not treated as unattended, so the away profile does not start while the signal holds;
- null (or absent): off, not even measured.
Signals (thresholds with hysteresis, so a short dip does not switch back and forth):
- call:      an app uses the microphone or the webcam (Windows' privacy records);
- recording: the GPU's video encoder works (OBS, ShadowPlay, a game capture), ≥ 2 % on, < 1 % off;
- render:    the whole CPU is ≥ 60 % busy on average over a minute (render, compile, encode), < 40 % off;
- media:     an app keeps Windows awake: video playing (display on) or an audio stream (music, a call);
- download:  ≥ 2 MB/s received on average over a minute, < 0.5 MB/s off;
- remote:    a Remote Desktop session;
- battery:   the PC runs on battery.
Readers are passed in, so the tests drive them; a reader that fails turns its signal off (logged once by the agent).
"""
import pcopt_core as core

WHY = {"call": "an app uses the microphone or the webcam", "recording": "the GPU video encoder is recording",
       "render": "the CPU is busy for minutes (render, compile)", "media": "video or audio is playing",
       "download": "a large download is running", "remote": "you are connected with Remote Desktop",
       "battery": "the PC runs on battery"}
WINDOW = 60.0                       # seconds averaged for render / download
RENDER_ON, RENDER_OFF = 60.0, 40.0  # % of the whole CPU
DL_ON, DL_OFF = 2 * 2**20, 0.5 * 2**20  # bytes per second
ENC_ON, ENC_OFF = 2.0, 1.0          # % of the video encode engine
MEDIA_HOLD = 30.0                   # an audio stream paused for a moment still counts
CAPTURE_EVERY = 10.0                # the microphone records are read every 10 s


def targets(cfg) -> dict:
    """{live signal: profile, "stay" or None}. Absent from cfg["signals"] = off, so a config written before live
    signals behaves as before; a profile removed from the config turns its signal off."""
    own = cfg.get("signals") or {}
    out = {}
    for s in core.LIVE:
        t = own.get(s)
        out[s] = t if t == core.STAY or t in cfg["profiles"] else None
    return out


class _Avg:
    """Time-weighted mean of a rate over the last WINDOW seconds; None until the window is almost full."""
    def __init__(self):
        self.pts = []  # (t, value)

    def add(self, t, v):
        self.pts.append((t, v))
        self.pts = [p for p in self.pts if t - p[0] <= WINDOW]

    def mean(self):
        if len(self.pts) < 2 or self.pts[-1][0] - self.pts[0][0] < WINDOW * 0.8:
            return None
        return sum(v for _, v in self.pts) / len(self.pts)


class Live:
    def __init__(self, readers=None):
        """readers: {"capture", "power", "cpu", "net", "remote", "battery"} -> callables (default: pcopt_win)."""
        if readers is None:
            import pcopt_win as win
            net = None
            try:
                net = win.Net()
            except OSError:
                pass
            readers = {"capture": win.capture_in_use, "power": win.power_requests, "cpu": win.cpu_times,
                       "net": net.rate if net else (lambda: None), "remote": win.remote_session,
                       "battery": win.on_battery}
        self.r = readers
        self.on = {}            # signal -> detail text, the signals holding now
        self.cpu_prev = None
        self.cpu_avg, self.net_avg = _Avg(), _Avg()
        self.media_seen, self.media_kind = -1e9, "audio"
        self.next_capture, self.capture = 0.0, []
        self.errors = []        # reader names that failed in the last step (the agent logs them)

    def _read(self, name, default):
        try:
            return self.r[name]()
        except Exception:  # noqa: BLE001  (a missing counter must not stop the agent)
            self.errors.append(name)
            return default

    def step(self, cfg, now, gpu=None) -> dict:
        """{signal: detail} of the signals that hold now and have a target. gpu: {pid: [3d, compute, mem, encode]}
        from the learner's last collect (None: no GPU counters, recording off)."""
        want = {s for s, t in targets(cfg).items() if t}
        self.errors, on = [], {}
        if "call" in want:
            if now >= self.next_capture:
                self.next_capture, self.capture = now + CAPTURE_EVERY, self._read("capture", [])
            if self.capture:
                on["call"] = ", ".join(self.capture)
        if "recording" in want and gpu:
            enc = sum(row[3] for row in gpu.values() if len(row) > 3)
            if enc >= (ENC_OFF if "recording" in self.on else ENC_ON):
                on["recording"] = f"encoder {enc:.0f} %"
        if "render" in want:
            t = self._read("cpu", None)
            if t is not None:
                if self.cpu_prev is not None and t[1] > self.cpu_prev[1]:
                    self.cpu_avg.add(now, (t[0] - self.cpu_prev[0]) / (t[1] - self.cpu_prev[1]) * 100)
                self.cpu_prev = t
            m = self.cpu_avg.mean()
            if m is not None and m >= (RENDER_OFF if "render" in self.on else RENDER_ON):
                on["render"] = f"CPU {m:.0f} % for a minute"
        else:
            self.cpu_prev, self.cpu_avg = None, _Avg()
        if "media" in want:
            f = self._read("power", 0)
            if f:
                self.media_seen = now
                self.media_kind = "video" if f & 2 else "audio"
            if now - self.media_seen <= MEDIA_HOLD:
                on["media"] = self.media_kind
        if "download" in want:
            v = self._read("net", None)
            if v is not None:
                self.net_avg.add(now, v)
            m = self.net_avg.mean()
            if m is not None and m >= (DL_OFF if "download" in self.on else DL_ON):
                on["download"] = f"{m / 2**20:.1f} MB/s"
        else:
            self.net_avg = _Avg()
        if "remote" in want and self._read("remote", False):
            on["remote"] = "Remote Desktop"
        if "battery" in want and self._read("battery", False):
            on["battery"] = "on battery"
        self.on = on
        return on


def apply(cfg, on: dict, matched: dict) -> tuple:
    """(matched with the profiles the live signals start, True if a "stay" signal holds). matched: profile ->
    [reasons], as core.match_profiles gives it; a signal adds itself as the reason."""
    out = {p: list(v) for p, v in matched.items()}
    stay = False
    for s, t in targets(cfg).items():
        if s not in on or not t:
            continue
        if t == core.STAY:
            stay = True
        else:
            out.setdefault(t, []).append(s)
    return out, stay

