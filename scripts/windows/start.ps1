# SignWithMe on a Windows PC. Run by Start-SignWithMe.cmd (double-click);
# you do not need to start this file yourself.
#
#   -Prepare    before the app starts: create .env on the very first run
#               (random secrets, the office address of this PC), and open
#               port 3000 in Windows Firewall for the office network.
#   -Addresses  after the app started: print the addresses to open.
#
# Running it again is safe: an existing .env is never changed.
# Plain ASCII on purpose: Windows PowerShell 5.1 reads a script without a
# byte-order mark as ANSI.
param(
    [switch]$Prepare,
    [switch]$Addresses
)

$ErrorActionPreference = 'Stop'
$Project = 'signwithme-local'
$Port = 3000
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Set-Location $Root
$EnvPath = Join-Path $Root '.env'

# The address other office computers use to reach this PC: the first IPv4
# that is not loopback (127.*), not self-assigned (169.254.*) and not a
# virtual adapter (Hyper-V vEthernet, WSL, Docker).
function Get-LanIPv4 {
    try {
        $found = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop |
            Where-Object {
                $_.IPAddress -notlike '127.*' -and
                $_.IPAddress -notlike '169.254.*' -and
                $_.InterfaceAlias -notmatch 'vEthernet|WSL|Docker|Loopback'
            } |
            Select-Object -First 1
        if ($found) { return [string]$found.IPAddress }
    } catch {
        # No such cmdlet (very old Windows) or no network: this PC only.
    }
    return $null
}

# NAME=value in the text of an .env file: replaced where it is, added if missing.
function Set-EnvValue([string]$text, [string]$name, [string]$value) {
    $line = $name + '=' + $value
    $pattern = '(?m)^' + [regex]::Escape($name) + '=[^\r\n]*'
    if ([regex]::IsMatch($text, $pattern)) {
        # A "$" in the value must not be read as a group reference.
        return [regex]::Replace($text, $pattern, $line.Replace('$', '$$'))
    }
    return $text.TrimEnd("`r", "`n") + "`n" + $line + "`n"
}

function Get-EnvValue([string]$name) {
    if (-not (Test-Path $EnvPath)) { return $null }
    $prefix = $name + '='
    $line = Get-Content $EnvPath | Where-Object { $_.StartsWith($prefix) } | Select-Object -First 1
    if ($line) { return $line.Substring($prefix.Length).Trim() }
    return $null
}

function New-EnvFile([string]$lanIp) {
    $existing = docker volume ls -q --filter "label=com.docker.compose.project=$Project"
    if ($LASTEXITCODE -ne 0) { throw 'Docker did not answer. Start Docker Desktop and try again.' }
    if ($existing) { throw 'Existing local installation found. Restore its original .env file before starting.' }

    $cfg = [IO.File]::ReadAllText((Join-Path $Root '.env.example'))
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        foreach ($name in @('DB_PASSWORD', 'MINIO_PASSWORD', 'JWT_SECRET', 'PII_ENCRYPTION_KEY', 'SEED_ADMIN_PASSWORD')) {
            $bytes = New-Object byte[] 40
            $rng.GetBytes($bytes)
            $secret = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
            $cfg = Set-EnvValue $cfg $name $secret
        }
    } finally {
        $rng.Dispose()
    }

    $local = 'http://localhost:' + $Port
    if ($lanIp) {
        $office = 'http://' + $lanIp + ':' + $Port
        # 0.0.0.0 = the other computers in the office can open the app.
        $cfg = Set-EnvValue $cfg 'FRONTEND_BIND' '0.0.0.0'
        # The address put into share links: one the other computers can open.
        $cfg = Set-EnvValue $cfg 'SHARE_BASE_URL' $office
        $cfg = Set-EnvValue $cfg 'CORS_ORIGINS' ($local + ',' + $office)
    } else {
        # No office network found: this PC only.
        $cfg = Set-EnvValue $cfg 'SHARE_BASE_URL' $local
        $cfg = Set-EnvValue $cfg 'CORS_ORIGINS' $local
    }
    # Nobody signs up on their own: the administrator creates every account.
    $cfg = Set-EnvValue $cfg 'ALLOW_SELF_REGISTRATION' 'false'

    # Written whole or not at all, UTF-8 WITHOUT a byte-order mark (Docker
    # reads a BOM as part of the first name).
    $temp = Join-Path $Root ('.env.' + [guid]::NewGuid() + '.tmp')
    try {
        [IO.File]::WriteAllText($temp, $cfg, (New-Object Text.UTF8Encoding($false)))
        [IO.File]::Move($temp, $EnvPath)
    } finally {
        if ([IO.File]::Exists($temp)) { [IO.File]::Delete($temp) }
    }
    Write-Host '.env created (keep this file private, and keep a copy somewhere safe).'
}

function Test-Shared {
    return ((Get-EnvValue 'FRONTEND_BIND') -eq '0.0.0.0')
}

# Port 3000 for the office network only (Private and Domain, never Public).
function Open-OfficeFirewall {
    $name = 'SignWithMe ' + $Port
    try {
        if (Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue) {
            Write-Host ('Windows Firewall: the rule "' + $name + '" is already there.')
            return
        }
    } catch {
        # Cannot read the rules: try to add it below.
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $isAdmin = (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $isAdmin) {
        Write-Warning ('Not run as administrator: port ' + $Port + ' was not opened in Windows Firewall, so other PCs may not connect.')
        Write-Warning 'To fix it once: right-click Start-SignWithMe.cmd and choose "Run as administrator".'
        return
    }
    try {
        New-NetFirewallRule -DisplayName $name -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private,Domain | Out-Null
        Write-Host ('Windows Firewall: port ' + $Port + ' is open for the office network (Private and Domain).')
    } catch {
        Write-Warning ('The firewall rule could not be added, so other PCs may not connect: ' + $_.Exception.Message)
    }
}

if ($Prepare) {
    if (-not (Test-Path $EnvPath)) {
        New-EnvFile (Get-LanIPv4)
    }
    if (Test-Shared) {
        Open-OfficeFirewall
    }
}

if ($Addresses) {
    Write-Host ''
    Write-Host 'Open SignWithMe when the services are ready:'
    Write-Host ('  On this PC:              http://localhost:' + $Port)
    $lanIp = Get-LanIPv4
    if (Test-Shared) {
        if ($lanIp) {
            Write-Host ('  From other office PCs:   http://' + $lanIp + ':' + $Port)
            $share = Get-EnvValue 'SHARE_BASE_URL'
            $expected = 'http://' + $lanIp + ':' + $Port
            if ($share -and ($share -ne $expected) -and ($share -like 'http://*:3000')) {
                Write-Warning ('The address of this PC changed. Share links still use ' + $share + '.')
                Write-Warning ('Set SHARE_BASE_URL and CORS_ORIGINS in .env to ' + $expected + ' and run this again.')
            }
            Write-Host '  (If another PC cannot connect: the network must be "Private" in Windows on this PC.)'
        } else {
            Write-Warning 'No office network address was found on this PC, so other PCs cannot connect yet.'
        }
    } else {
        Write-Host '  Other PCs cannot open it: FRONTEND_BIND in .env is not 0.0.0.0.'
        if ($lanIp) {
            Write-Host '  To share it in the office, set these in .env and run this again:'
            Write-Host '    FRONTEND_BIND=0.0.0.0'
            Write-Host ('    SHARE_BASE_URL=http://' + $lanIp + ':' + $Port)
            Write-Host ('    CORS_ORIGINS=http://localhost:' + $Port + ',http://' + $lanIp + ':' + $Port)
        }
    }
    Write-Host ''
    Write-Host 'For a fresh installation, the sign-in values are SEED_ADMIN_EMAIL and SEED_ADMIN_PASSWORD in .env.'
    Write-Host 'Back up regularly: powershell -ExecutionPolicy Bypass -File scripts\windows\backup.ps1'
}
