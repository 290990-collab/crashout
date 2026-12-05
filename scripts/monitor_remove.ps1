# Removes PcOptMonitor (as administrator): the scheduled task and the program. The data in C:\ProgramData\PcOpt
# stays (delete it by hand if you no longer need it).
$ErrorActionPreference = 'Stop'
Stop-ScheduledTask -TaskName PcOptMonitor -ErrorAction SilentlyContinue
Get-Process PcOptMonitor -ErrorAction SilentlyContinue | Stop-Process -Force
Unregister-ScheduledTask -TaskName PcOptMonitor -Confirm:$false
Remove-Item 'C:\Program Files\PcOpt' -Recurse -Force
"removed (data left in C:\ProgramData\PcOpt)"
