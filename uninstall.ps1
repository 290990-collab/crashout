# CRASHOUT uninstaller:
#   powershell -ExecutionPolicy Bypass -File uninstall.ps1             remove CRASHOUT, keep the data
#   powershell -ExecutionPolicy Bypass -File uninstall.ps1 -DeleteData  remove the data too (logs, monitor files, config)
# Asks for administrator rights (UAC). Audio services set to Manual by CRASHOUT get their original start type back.
param([switch]$DeleteData, [switch]$Elevated)
$ErrorActionPreference = 'Stop'
$repo = $PSScriptRoot
$dst = 'C:\Tools\pc-opt\pcopt'
$data = 'C:\ProgramData\PcOpt'

if (-not $Elevated) {
    $args_ = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Elevated')
    if ($DeleteData) { $args_ += '-DeleteData' }
    $p = Start-Process powershell -Verb RunAs -Wait -PassThru -ArgumentList $args_
    $lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'CRASHOUT.lnk'
    if ($p.ExitCode -eq 0 -and (Test-Path $lnk)) { Remove-Item $lnk }
    if ($p.ExitCode -eq 0) { Write-Host 'CRASHOUT removed.' -ForegroundColor Green }
    else { Write-Host "Something failed (exit $($p.ExitCode)), see $env:TEMP\crashout-uninstall.log" -ForegroundColor Red }
    exit $p.ExitCode
}

Start-Transcript -Path "$env:TEMP\crashout-uninstall.log" -Force | Out-Null
$code = 0
try {
    Stop-ScheduledTask -TaskName PcOptAgent -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName PcOptAgent -Confirm:$false -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.CommandLine -like '*pcopt_agent.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    'agent removed'
    if (Test-Path "$data\services.json") { & (Join-Path $repo 'scripts\audio_services.ps1') -Restore; 'audio services restored' }
    if (Get-ScheduledTask -TaskName PcOptMonitor -ErrorAction SilentlyContinue) { & (Join-Path $repo 'scripts\monitor_remove.ps1') }
    if ($DeleteData) {
        Remove-Item $dst, $data -Recurse -Force -ErrorAction SilentlyContinue
        'program and data deleted'
    } else {
        # the program goes, your config, logs and monitor files stay
        Get-ChildItem $dst -File -Include *.py, *.cmd, *.pyc, config.example.json -Recurse -ErrorAction SilentlyContinue | Remove-Item -Force
        Remove-Item "$dst\__pycache__", "$dst\assets", "$dst\monitor" -Recurse -Force -ErrorAction SilentlyContinue
        "program removed, data kept in $dst and $data"
    }
} catch {
    'ERROR: ' + $_
    $code = 1
} finally {
    Stop-Transcript | Out-Null
}
exit $code
