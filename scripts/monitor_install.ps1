# Installs PcOptMonitor (as administrator). Copies the source to C:\Program Files\PcOpt (only an admin can write
# there), compiles it there with Windows' own csc.exe, prepares C:\ProgramData\PcOpt (admins write, users read) and
# registers the task "PcOptMonitor" to run as SYSTEM at startup. Uninstall: monitor_remove.ps1.
$ErrorActionPreference = 'Stop'
$src = 'C:\Tools\pc-opt\pcopt\monitor\PcOptMonitor.cs'
$bin = 'C:\Program Files\PcOpt'
$data = 'C:\ProgramData\PcOpt'
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if ((Get-AuthenticodeSignature $csc).Status -ne 'Valid') { throw "csc.exe signature not valid" }

Stop-ScheduledTask -TaskName PcOptMonitor -ErrorAction SilentlyContinue
Get-Process PcOptMonitor -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
New-Item -ItemType Directory -Force $bin | Out-Null
Copy-Item $src "$bin\PcOptMonitor.cs" -Force
# the service script CRASHOUT runs with UAC (Health ▸ A) must sit where only an admin can change it
Copy-Item (Join-Path (Split-Path $src) 'audio_services.ps1') "$bin\audio_services.ps1" -Force
Remove-Item "$bin\servizi_audio.ps1" -ErrorAction SilentlyContinue  # its name before 2026-12-05
# the script that hands approved administrator actions to the monitor (AI tab ▸ S), also run by CRASHOUT with UAC
Copy-Item (Join-Path (Split-Path $src) 'admin_queue.ps1') "$bin\admin_queue.ps1" -Force
"SHA256 of the compiled source: " + (Get-FileHash "$bin\PcOptMonitor.cs").Hash
& $csc /nologo /optimize+ /platform:x64 /target:winexe /r:System.Web.Extensions.dll /r:System.ServiceProcess.dll "/out:$bin\PcOptMonitor.exe" "$bin\PcOptMonitor.cs"
if ($LASTEXITCODE -ne 0) { throw "compile failed ($LASTEXITCODE)" }

New-Item -ItemType Directory -Force "$data\monitor" | Out-Null
# files in an older column layout cannot be mixed with the current one: the header line says which is which
$header = 'ts,profile,name,pid,cpu_avg,cpu_max,peak_ts,ws_mb,io_read_kbs,io_write_kbs,dt_s'
Get-ChildItem "$data\monitor\????-??-??.csv" -ErrorAction SilentlyContinue | Where-Object { (Get-Content $_.FullName -TotalCount 1) -ne $header } |
  ForEach-Object { "old format, removed: $($_.Name) ($([math]::Round($_.Length/1MB,1)) MB)"; Remove-Item $_.FullName }
# permissions on the folder only, then the existing files inherit them: "/inheritance:r ... /T" would also strip the
# inherited entries of the files already there and leave them with an empty ACL (nobody, not even SYSTEM, can write)
& icacls $data /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-32-545:(OI)(CI)RX" /Q
if ($LASTEXITCODE -ne 0) { throw "icacls failed ($LASTEXITCODE)" }
& icacls "$data\*" /reset /T /Q
if ($LASTEXITCODE -ne 0) { throw "icacls /reset failed ($LASTEXITCODE)" }

$a = New-ScheduledTaskAction -Execute "$bin\PcOptMonitor.exe"
$t = New-ScheduledTaskTrigger -AtStartup
$p = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
     -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName PcOptMonitor -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null
Start-ScheduledTask -TaskName PcOptMonitor
"installed and started"
