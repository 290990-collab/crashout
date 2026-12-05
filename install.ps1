# CRASHOUT installer. Run it from the folder of the repository:
#   powershell -ExecutionPolicy Bypass -File install.ps1               install, or update an existing install
#   powershell -ExecutionPolicy Bypass -File install.ps1 -AudioServices  also start audio plugin services on demand
# Safe to run again: it keeps your config.json and your data. It asks for administrator rights once (UAC), only for
# the monitor (runs as SYSTEM) and the scheduled tasks; everything else runs with your normal rights.
param([switch]$AudioServices, [switch]$Elevated, [string]$User = '', [string]$Pythonw = '')
$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot
$dst = 'C:\Tools\pc-opt\pcopt'

function Step($t) { Write-Host "`n== $t" -ForegroundColor Yellow }

if (-not $Elevated) {
    # ---------- part 1, as you ----------
    Step 'Python'
    $py = $null
    foreach ($c in @('py', 'python')) {
        $cmd = Get-Command $c -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike '*\WindowsApps\*') { $py = $cmd.Source; break }  # skip the Store stub
    }
    if (-not $py) { throw 'Python 3.10 or newer not found. Install it from python.org (tick "Add to PATH") and run this again.' }
    $exe = & $py -c "import sys; print(sys.executable)"
    $ver = & $exe -c "import sys; print(sys.version_info >= (3, 10))"
    if ($ver -ne 'True') { throw "Python at $exe is older than 3.10." }
    $pyw = Join-Path (Split-Path $exe) 'pythonw.exe'
    if (-not (Test-Path $pyw)) { throw "pythonw.exe not found next to $exe." }
    "using $exe"

    Step 'Python package (rich)'
    & $exe -c "import rich" 2>$null
    if ($LASTEXITCODE -eq 0) { 'already installed' }
    else {
        $req = Join-Path $repo 'requirements.txt'
        & $exe -m pip install --quiet --disable-pip-version-check --user -r $req
        if ($LASTEXITCODE -ne 0) { & $exe -m pip install --quiet --disable-pip-version-check -r $req }  # a venv: no --user
        if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }
    }

    Step "Program files in $dst (tests first)"
    New-Item -ItemType Directory -Force $dst | Out-Null
    & $exe -B (Join-Path $repo 'scripts\deploy.py')
    if ($LASTEXITCODE -ne 0) { throw 'deploy failed: nothing was installed.' }

    Step 'Configuration'
    if (Test-Path "$dst\config.json") { 'config.json already there: kept' }
    else { Copy-Item "$repo\crashout\config.example.json" "$dst\config.json"; 'config.json created from the example' }
    if ($AudioServices) {  # the services start with the profile named "audio": without one they would never start
        $prof = (Get-Content "$dst\config.json" -Raw | ConvertFrom-Json).profiles
        if (-not ($prof.PSObject.Properties.Name -contains 'audio')) {
            Write-Host 'No profile named "audio" in config.json: -AudioServices skipped. Add the profile (Profiles > +), then run this again with -AudioServices.' -ForegroundColor Yellow
            $AudioServices = $false
        }
    }

    Step 'Desktop shortcut'
    $lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'CRASHOUT.lnk'
    if (Test-Path $lnk) { 'already there: kept' }
    else {
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $s.TargetPath = "$env:WINDIR\System32\conhost.exe"   # classic console: pcopt.cmd sizes the window
        $s.Arguments = "`"$dst\pcopt.cmd`""
        $s.WorkingDirectory = $dst
        $s.IconLocation = "$dst\assets\crashout-face.ico,0"
        $s.Save()
        'created'
    }

    Step 'Monitor and scheduled tasks (administrator, a UAC prompt appears)'
    $args_ = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Elevated',
               '-User', "`"$env:USERDOMAIN\$env:USERNAME`"", '-Pythonw', "`"$pyw`"")
    if ($AudioServices) { $args_ += '-AudioServices' }
    $p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList $args_
    if ($p.ExitCode -ne 0) { throw "the administrator part failed (exit $($p.ExitCode)): see C:\ProgramData\PcOpt\install.log" }
    Get-Content 'C:\ProgramData\PcOpt\install.log' -ErrorAction SilentlyContinue | Select-String -Pattern '^(ERROR|agent|monitor|services)' | ForEach-Object { $_.Line }
    Write-Host "`nCRASHOUT is installed. Open it with the CRASHOUT icon on the desktop." -ForegroundColor Green
    exit 0
}

# ---------- part 2, as administrator ----------
New-Item -ItemType Directory -Force 'C:\ProgramData\PcOpt' | Out-Null
Start-Transcript -Path 'C:\ProgramData\PcOpt\install.log' -Force | Out-Null
$code = 0
try {
    & (Join-Path $repo 'scripts\monitor_install.ps1')
    'monitor: installed and running'
    if ($AudioServices) { & (Join-Path $repo 'scripts\audio_services.ps1'); 'services: audio services on demand' }

    $a = New-ScheduledTaskAction -Execute $Pythonw -Argument "-B `"$dst\pcopt_agent.py`"" -WorkingDirectory $dst
    $t = New-ScheduledTaskTrigger -AtLogOn -User $User
    $pr = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive -RunLevel Limited
    $st = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries `
          -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName PcOptAgent -Action $a -Trigger $t -Principal $pr -Settings $st -Force | Out-Null
    Start-ScheduledTask -TaskName PcOptAgent
    'agent: scheduled at logon and started'
} catch {
    'ERROR: ' + $_
    $code = 1
} finally {
    Stop-Transcript | Out-Null
}
exit $code
