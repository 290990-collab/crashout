# Installa PcOptMonitor (da amministratore). Copia il sorgente in C:\Program Files\PcOpt (scrivibile solo da admin),
# lo compila lì con il csc.exe di Windows, prepara C:\ProgramData\PcOpt (admin scrive, utenti leggono) e registra
# l'attività "PcOptMonitor" come SYSTEM all'avvio. Disinstallazione: monitor_rimuovi.ps1.
$ErrorActionPreference = 'Stop'
$src = 'C:\Tools\pc-opt\pcopt\monitor\PcOptMonitor.cs'
$bin = 'C:\Program Files\PcOpt'
$data = 'C:\ProgramData\PcOpt'
$csc = 'C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if ((Get-AuthenticodeSignature $csc).Status -ne 'Valid') { throw "firma di csc.exe non valida" }

Stop-ScheduledTask -TaskName PcOptMonitor -ErrorAction SilentlyContinue
Get-Process PcOptMonitor -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
New-Item -ItemType Directory -Force $bin | Out-Null
Copy-Item $src "$bin\PcOptMonitor.cs" -Force
# the service script CRASHOUT runs with UAC (Health ▸ A) must sit where only an admin can change it
Copy-Item (Join-Path (Split-Path $src) 'servizi_audio.ps1') "$bin\servizi_audio.ps1" -Force
# the script that hands approved administrator actions to the monitor (AI tab ▸ S), also run by CRASHOUT with UAC
Copy-Item (Join-Path (Split-Path $src) 'admin_queue.ps1') "$bin\admin_queue.ps1" -Force
"SHA256 sorgente compilato: " + (Get-FileHash "$bin\PcOptMonitor.cs").Hash
& $csc /nologo /optimize+ /platform:x64 /target:winexe /r:System.Web.Extensions.dll /r:System.ServiceProcess.dll "/out:$bin\PcOptMonitor.exe" "$bin\PcOptMonitor.cs"
if ($LASTEXITCODE -ne 0) { throw "compilazione fallita ($LASTEXITCODE)" }

New-Item -ItemType Directory -Force "$data\monitor" | Out-Null
# files in an older column layout cannot be mixed with the current one: the header line says which is which
$header = 'ts,profile,name,pid,cpu_avg,cpu_max,peak_ts,ws_mb,io_read_kbs,io_write_kbs,dt_s'
Get-ChildItem "$data\monitor\????-??-??.csv" -ErrorAction SilentlyContinue | Where-Object { (Get-Content $_.FullName -TotalCount 1) -ne $header } |
  ForEach-Object { "formato vecchio, rimosso: $($_.Name) ($([math]::Round($_.Length/1MB,1)) MB)"; Remove-Item $_.FullName }
# permissions on the folder only, then the existing files inherit them: "/inheritance:r ... /T" would also strip the
# inherited entries of the files already there and leave them with an empty ACL (nobody, not even SYSTEM, can write)
& icacls $data /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-32-545:(OI)(CI)RX" /Q
if ($LASTEXITCODE -ne 0) { throw "icacls fallito ($LASTEXITCODE)" }
& icacls "$data\*" /reset /T /Q
if ($LASTEXITCODE -ne 0) { throw "icacls /reset fallito ($LASTEXITCODE)" }

$a = New-ScheduledTaskAction -Execute "$bin\PcOptMonitor.exe"
$t = New-ScheduledTaskTrigger -AtStartup
$p = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 `
     -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName PcOptMonitor -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null
Start-ScheduledTask -TaskName PcOptMonitor
"installato e avviato"
