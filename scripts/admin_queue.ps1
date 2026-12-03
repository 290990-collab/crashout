# Hands administrator actions approved in the CRASHOUT AI tab to the monitor (run elevated, through the UAC prompt
# the console shows). monitor_installa.ps1 copies it to C:\Program Files\PcOpt, where only an administrator can
# change it; the console runs that copy.
#   admin_queue.ps1 -Request <file> -Sha256 <hash>
# The request was written by the console in the user's CRASHOUT folder; the console passes the SHA-256 of the
# bytes the user reviewed, so a file changed after the review is refused. The bytes that were checked are the ones
# written to C:\ProgramData\PcOpt\admin_queue.json (admin-write, users-read). This script runs nothing from the
# request: the monitor (SYSTEM) checks every action against its catalog, applies it and keeps the undo data.
param([Parameter(Mandatory)][string]$Request, [Parameter(Mandatory)][string]$Sha256)
$ErrorActionPreference = 'Stop'
$data = 'C:\ProgramData\PcOpt'
$log = "$data\admin.log"
function Note($msg) { Add-Content -Path $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss ') + $msg) -Encoding UTF8 }
try {
    $bytes = [IO.File]::ReadAllBytes($Request)
    if ($bytes.Length -gt 262144) { throw "request larger than 256 KB" }
    $hash = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes)).Replace('-', '')
    if ($hash -ne $Sha256.ToUpper()) { throw "the request changed after it was reviewed: refused" }
    $obj = [Text.Encoding]::UTF8.GetString($bytes) | ConvertFrom-Json
    $keys = @($obj.PSObject.Properties.Name)
    if ($keys | Where-Object { $_ -notin @('actions', 'undo') }) { throw "unexpected keys: $($keys -join ', ')" }
    if (-not (Test-Path $data)) { throw "$data is missing: install the monitor first" }
    $tmp = "$data\admin_queue.json.tmp"
    [IO.File]::WriteAllBytes($tmp, $bytes)
    Move-Item -Force $tmp "$data\admin_queue.json"
    Note "request accepted ($($bytes.Length) bytes, sha256 $($hash.Substring(0, 12)))"
} catch {
    Note "request refused: $($_.Exception.Message)"
    exit 1
}
