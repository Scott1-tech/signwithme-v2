# Back up SignWithMe: the database and the stored files, together.
#   powershell -ExecutionPolicy Bypass -File scripts\windows\backup.ps1
# Writes backups\<date-time>\ (contracts.dump + storage\). Copy that folder to
# another disk or cloud drive: a backup on the same PC is lost with the PC.
#
# The encryption key (.env) is deliberately NOT copied here: a backup holding
# both the encrypted SSNs and their key is plain text. Keep .env elsewhere.
#
# Uses the Compose project of Start-SignWithMe.cmd (signwithme-local). For an
# installation started another way: -Project <its project name>.
# Plain ASCII on purpose (Windows PowerShell 5.1).
param(
    [string]$Project = 'signwithme-local'
)

$ErrorActionPreference = 'Stop'
Set-Location (Resolve-Path (Join-Path $PSScriptRoot '..\..'))

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backups = Join-Path (Get-Location) 'backups'
$target = Join-Path $backups $stamp
New-Item -ItemType Directory -Force -Path $target | Out-Null

Write-Host '== Database' -ForegroundColor Cyan
# Written INSIDE the container and copied out: PowerShell's ">" re-encodes
# what passes through it and corrupts the binary dump.
docker compose -p $Project exec -T postgres pg_dump -U contract_app -d contracts --format=custom -f /tmp/contracts.dump
if ($LASTEXITCODE -ne 0) { throw 'pg_dump failed. Is SignWithMe running? (Start-SignWithMe.cmd)' }
docker compose -p $Project cp postgres:/tmp/contracts.dump (Join-Path $target 'contracts.dump')
if ($LASTEXITCODE -ne 0) { throw 'Copying the database dump out of the container failed.' }
docker compose -p $Project exec -T postgres rm -f /tmp/contracts.dump | Out-Null

Write-Host '== Files' -ForegroundColor Cyan
docker compose -p $Project cp backend:/data/storage (Join-Path $target 'storage')
if ($LASTEXITCODE -ne 0) { throw 'Copying the files failed.' }

$restore = @(
    'Restoring (on a fresh install started with Start-SignWithMe.cmd and the SAME .env):',
    '',
    ('  docker compose -p ' + $Project + ' cp contracts.dump postgres:/tmp/contracts.dump'),
    ('  docker compose -p ' + $Project + ' exec -T postgres pg_restore -U contract_app -d contracts --clean --if-exists /tmp/contracts.dump'),
    ('  docker compose -p ' + $Project + ' cp storage\. backend:/data/storage'),
    ('  docker compose -p ' + $Project + ' restart backend worker'),
    '',
    'The .env file (the encryption key) is NOT in this backup: keep it somewhere else.'
)
$restore | Set-Content -Path (Join-Path $target 'RESTORE.txt') -Encoding ASCII

# Keep the newest 14 backups (the folder names sort by date).
Get-ChildItem $backups -Directory |
    Where-Object { $_.Name -match '^\d{8}-\d{6}$' } |
    Sort-Object Name -Descending |
    Select-Object -Skip 14 |
    Remove-Item -Recurse -Force

Write-Host "Backup written to $target" -ForegroundColor Green
Write-Host 'Copy that folder to another disk. It does not contain .env.'
