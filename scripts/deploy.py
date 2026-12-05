"""Copies the CRASHOUT code from this repository to the installed copy and restarts the agent.
  python scripts\\deploy.py            (normal user rights)
Runs the tests first; copies only code and assets (never config.json, state, logs); prints what changed.
The monitor (C#, runs as SYSTEM) is only copied next to the code: if it changed, compile and install it with
scripts\\monitor_install.ps1 from an elevated PowerShell."""
import filecmp
import glob
import hashlib
import os
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "crashout")
DST = r"C:\Tools\pc-opt\pcopt"
MONITOR_DIR = r"C:\Program Files\PcOpt"
NO_WINDOW = 0x08000000


def sha(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def main() -> int:
    t = subprocess.run([sys.executable, "-B", "-m", "unittest", "-q", "test_pcopt"], cwd=SRC,
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if t.returncode:
        print(t.stderr[-3000:])
        print("tests failed: nothing copied")
        return 1
    print(t.stderr.strip().splitlines()[-1])
    files = glob.glob(os.path.join(SRC, "*.py")) + [os.path.join(SRC, "pcopt.cmd"), os.path.join(SRC, "config.example.json")] + \
        glob.glob(os.path.join(SRC, "assets", "*"))
    changed = []
    for f in files:
        rel = os.path.relpath(f, SRC)
        dst = os.path.join(DST, rel)
        if not os.path.exists(dst) or not filecmp.cmp(f, dst, shallow=False):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(f, dst)
            changed.append(rel)
    stale = False  # the monitor and the service script it brings, compared with the admin-only installed copies
    for src, name in ((os.path.join(REPO, "monitor", "PcOptMonitor.cs"), "PcOptMonitor.cs"),
                      (os.path.join(REPO, "scripts", "audio_services.ps1"), "audio_services.ps1"),
                      (os.path.join(REPO, "scripts", "admin_queue.ps1"), "admin_queue.ps1")):
        dst = os.path.join(DST, "monitor", name)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if not os.path.exists(dst) or not filecmp.cmp(src, dst, shallow=False):
            shutil.copy2(src, dst)
            changed.append("monitor/" + name)
        inst = os.path.join(MONITOR_DIR, name)
        stale = stale or (os.path.isdir(MONITOR_DIR) and (not os.path.exists(inst) or sha(src) != sha(inst)))
    old = os.path.join(DST, "monitor", "servizi_audio.ps1")  # audio_services.ps1 before 2026-12-05
    if os.path.exists(old):
        os.remove(old)
    print("copied: " + (", ".join(changed) if changed else "nothing, already up to date"))
    if stale:
        print("the monitor or its service script differs from the installed one: "
              "run scripts\\monitor_install.ps1 as admin")
    if any(c.endswith(".py") and c != "pcopt.py" and not c.startswith("test_") for c in changed):
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | "
              "Where-Object { $_.CommandLine -like '*pcopt_agent.py*' } | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=NO_WINDOW)
        subprocess.run(["schtasks", "/run", "/tn", "PcOptAgent"], capture_output=True, creationflags=NO_WINDOW)
        print("agent restarted")
    if changed:
        print("reopen CRASHOUT to load the new console code")
    return 0


if __name__ == "__main__":
    sys.exit(main())
