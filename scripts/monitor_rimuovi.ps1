# Rimuove PcOptMonitor (da amministratore): attività, programma. I dati in C:\ProgramData\PcOpt restano
# (si cancellano a mano se non servono più).
$ErrorActionPreference = 'Stop'
Stop-ScheduledTask -TaskName PcOptMonitor -ErrorAction SilentlyContinue
Get-Process PcOptMonitor -ErrorAction SilentlyContinue | Stop-Process -Force
Unregister-ScheduledTask -TaskName PcOptMonitor -Confirm:$false
Remove-Item 'C:\Program Files\PcOpt' -Recurse -Force
"rimosso (dati lasciati in C:\ProgramData\PcOpt)"
