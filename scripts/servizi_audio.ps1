# Servizi di terzi a richiesta (da amministratore). Scrive C:\ProgramData\PcOpt\services.json, che il monitor
# (PcOptMonitor, SYSTEM) legge: ogni servizio parte quando scatta uno dei suoi attivatori ("@audio" = profilo
# Audio attivo, "x.exe" = quel programma aperto) e si ferma 60 s dopo l'ultimo; il monitor ferma solo quello che ha
# avviato lui e rimette in Manuale un servizio della lista che un aggiornamento ha rimesso in automatico.
# Mette i servizi in avvio Manuale dopo aver salvato il tipo di avvio originale (services.backup.json) e ferma subito
# quelli che ora non servono (non se il profilo Audio è attivo).
# monitor_installa.ps1 lo copia in C:\Program Files\PcOpt: CRASHOUT (Health ▸ A) lancia quella copia con la UAC.
#   servizi_audio.ps1                        applica (tiene i servizi già in lista, aggiunge quelli audio trovati)
#   servizi_audio.ps1 -Add A,B -Remove C     aggiunge A e B (attivatore @audio), toglie C (non più installato)
#   servizi_audio.ps1 -Restore               rimette i tipi di avvio originali e toglie services.json
# Senza -Add / -Remove aggiunge i servizi di produttori audio che partono con Windows (programma in una cartella di
# un produttore noto, la stessa regola di AUDIO_VENDORS in pcopt_inventory.py, confrontata da un test), con
# attivatore "@audio". Attivatori diversi (il programma che usa il servizio) si scrivono a mano in services.json:
# restano a ogni nuova esecuzione.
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
    if (-not (Test-Path $bak)) { throw "nessun backup in $bak" }
    $b = Read-Json $bak
    foreach ($n in $b.Keys) { & sc.exe config $n start= $b[$n] | Out-Null; "${n}: $($b[$n])" }
    Remove-Item $cfg -ErrorAction SilentlyContinue
    "ripristinato; services.json tolto"
    return
}

$cur = Read-Json $cfg
$rules = [ordered]@{}
if ($cur.Contains('services')) { foreach ($p in $cur['services'].PSObject.Properties) { $rules[$p.Name] = @($p.Value) } }
$hold = if ($cur.Contains('hold_s')) { $cur['hold_s'] } else { 60 }
$touch = @()
if ($Add -or $Remove) {
    foreach ($n in ($Add -split ',') | Where-Object { $_ }) {
        if (-not (Test-ThirdParty $n)) { "${n}: rifiutato (non installato o parte di Windows)"; continue }
        if (-not $rules.Contains($n)) { $rules[$n] = @('@audio') }
        $touch += $n
    }
    foreach ($n in ($Remove -split ',') | Where-Object { $_ }) {
        if (Get-Start $n) { "${n}: ancora installato, lasciato in lista"; continue }
        if ($rules.Contains($n)) { $rules.Remove($n); "${n}: tolto dalla lista" }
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
"scritto $cfg"

$prof = try { (Get-Content 'C:\Tools\pc-opt\pcopt\state.json' -Raw | ConvertFrom-Json).profile } catch { '' }
foreach ($n in $touch) {
    if (-not (Get-Start $n)) { "${n}: non installato, saltato"; continue }
    & sc.exe config $n start= demand | Out-Null
    $s = Get-Service $n
    $now = if ($s.Status -eq 'Running' -and $prof -ne 'audio') { Stop-Service $n -Force; 'fermato' } else { "$($s.Status)" }
    "${n}: manuale, $now"
}
