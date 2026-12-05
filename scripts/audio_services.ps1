# Third-party services on demand (as administrator). Writes C:\ProgramData\PcOpt\services.json, which the monitor
# (PcOptMonitor, SYSTEM) reads: each service starts when one of its triggers fires ("@audio" = the Audio profile is
# active, "x.exe" = that program is open) and stops 60 s after the last one; the monitor stops only what it started
# itself and sets back to Manual a listed service that an update set to automatic again.
# Sets the services to Manual start after saving their original start type (services.backup.json) and stops at once
# those not needed now (not while the Audio profile is active).
# monitor_install.ps1 copies it to C:\Program Files\PcOpt: CRASHOUT (Health ▸ A) runs that copy with UAC.
#   audio_services.ps1                        apply (keeps the services already listed, adds the audio ones found)
#   audio_services.ps1 -Add A,B -Remove C     adds A and B (trigger @audio), removes C (no longer installed)
#   audio_services.ps1 -Restore               puts the original start types back and removes services.json
# Without -Add / -Remove it adds the audio-vendor services that start with Windows (program in the folder of a known
# vendor, the same rule as AUDIO_VENDORS in pcopt_inventory.py, compared by a test), with trigger "@audio". Other
# triggers (the program that uses the service) are written by hand in services.json: they stay at every new run.
# Needs a profile named "audio" (install.ps1 -AudioServices checks it): without one, "@audio" never fires.
param([switch]$Restore, [string]$Add = '', [string]$Remove = '')
$ErrorActionPreference = 'Stop'
$data = 'C:\ProgramData\PcOpt'
$cfg = "$data\services.json"
$bak = "$data\services.backup.json"
# AUDIO-VENDORS-BEGIN
$vendors = '\\(pace[^\\]*|ilok[^\\]*|native instruments|universal audio|softube|ujam|waves|arturia|izotope|steinberg|spitfire[^\\]*|plugin alliance)\\'
# AUDIO-VENDORS-END

# audio-vendor services that start with Windows (automatic or delayed), by registry name
function Find-AudioServices {
    $out = [ordered]@{}
    foreach ($k in Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Services' -ErrorAction SilentlyContinue) {
        $p = Get-ItemProperty $k.PSPath -ErrorAction SilentlyContinue
        if (-not $p -or $p.Start -ne 2 -or -not ($p.Type -band 0x30)) { continue }
        $img = [Environment]::ExpandEnvironmentVariables([string]$p.ImagePath).ToLower()
        if ($img -match $vendors -and -not $img.Contains('\windows\')) { $out[$k.PSChildName] = @('@audio') }
    }
    return $out
}

function Get-Start($name) {
    $p = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\$name" -ErrorAction SilentlyContinue
    if (-not $p) { return $null }
    switch ($p.Start) { 2 { if ($p.DelayedAutostart -eq 1) { 'delayed-auto' } else { 'auto' } } 3 { 'demand' } 4 { 'disabled' } default { "$($p.Start)" } }
}

# a service this script may manage: a valid name, a Win32 service (not a driver) whose program is outside Windows
function Test-ThirdParty($name) {
    if ($name -notmatch '^[A-Za-z0-9 ._\-]{1,80}$') { return $false }
    $p = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Services\$name" -ErrorAction SilentlyContinue
    if (-not $p -or -not ($p.Type -band 0x30)) { return $false }
    $img = [Environment]::ExpandEnvironmentVariables([string]$p.ImagePath).ToLower()
    return $img -and -not $img.Contains('\windows\') -and -not $img.StartsWith('system32')
}

function Read-Json($path) {
    $o = [ordered]@{}
    if (Test-Path $path) {
        $j = Get-Content $path -Raw | ConvertFrom-Json
        foreach ($p in $j.PSObject.Properties) { $o[$p.Name] = $p.Value }
    }
    return $o
}

function Write-Json($path, $obj) {
    [IO.File]::WriteAllText($path, ($obj | ConvertTo-Json -Depth 4), (New-Object Text.UTF8Encoding $false))
}

if ($Restore) {
    if (-not (Test-Path $bak)) { throw "no backup in $bak" }
    $b = Read-Json $bak
    foreach ($n in $b.Keys) { & sc.exe config $n start= $b[$n] | Out-Null; "${n}: $($b[$n])" }
    Remove-Item $cfg -ErrorAction SilentlyContinue
    "restored; services.json removed"
    return
}

$cur = Read-Json $cfg
$rules = [ordered]@{}
if ($cur.Contains('services')) { foreach ($p in $cur['services'].PSObject.Properties) { $rules[$p.Name] = @($p.Value) } }
$hold = if ($cur.Contains('hold_s')) { $cur['hold_s'] } else { 60 }
$touch = @()
if ($Add -or $Remove) {
    foreach ($n in ($Add -split ',') | Where-Object { $_ }) {
        if (-not (Test-ThirdParty $n)) { "${n}: refused (not installed or part of Windows)"; continue }
        if (-not $rules.Contains($n)) { $rules[$n] = @('@audio') }
        $touch += $n
    }
    foreach ($n in ($Remove -split ',') | Where-Object { $_ }) {
        if (Get-Start $n) { "${n}: still installed, kept in the list"; continue }
        if ($rules.Contains($n)) { $rules.Remove($n); "${n}: removed from the list" }
    }
} else {
    $found = Find-AudioServices
    foreach ($n in $found.Keys) { if (-not $rules.Contains($n) -and (Test-ThirdParty $n)) { $rules[$n] = $found[$n] } }
    $touch = @($rules.Keys)
}

# original start types, only for services seen for the first time; removed services leave the backup too
$b = Read-Json $bak
foreach ($n in $touch) { if (-not $b.Contains($n)) { $s = Get-Start $n; if ($s) { $b[$n] = $s } } }
foreach ($n in @($b.Keys)) { if (-not $rules.Contains($n)) { $b.Remove($n) } }
Write-Json $bak $b
Write-Json $cfg ([ordered]@{ hold_s = $hold; services = $rules })
"written $cfg"

$prof = try { (Get-Content 'C:\Tools\pc-opt\pcopt\state.json' -Raw | ConvertFrom-Json).profile } catch { '' }
foreach ($n in $touch) {
    if (-not (Get-Start $n)) { "${n}: not installed, skipped"; continue }
    & sc.exe config $n start= demand | Out-Null
    $s = Get-Service $n
    $now = if ($s.Status -eq 'Running' -and $prof -ne 'audio') { Stop-Service $n -Force; 'stopped' } else { "$($s.Status)" }
    "${n}: manual, $now"
}
