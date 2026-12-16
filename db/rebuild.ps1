# Drop and recreate the auction database from the files in db/.
#
# Usage (PowerShell, from the project folder):
#   .\db\rebuild.ps1                      # builds auction_db with demo data
#   .\db\rebuild.ps1 -RunTests            # also runs the smoke test
#   .\db\rebuild.ps1 -SkipSeed            # empty tables
#   .\db\rebuild.ps1 -DbName test_db -User postgres -Port 5432
#
# psql must be on PATH (e.g. C:\Program Files\PostgreSQL\16\bin).
# Set $env:PGPASSWORD first, or psql asks for the password each time.
# If PowerShell blocks the script:  Set-ExecutionPolicy -Scope Process Bypass
param(
    [string]$DbName = "auction_db",
    [string]$User = "postgres",
    [string]$HostName = "localhost",
    [int]$Port = 5432,
    [switch]$SkipSeed,
    [switch]$RunTests
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$conn = @("-h", $HostName, "-p", $Port, "-U", $User, "-v", "ON_ERROR_STOP=1")

function Invoke-Psql([string[]]$Arguments) {
    & psql @conn @Arguments
    if ($LASTEXITCODE -ne 0) { throw "psql failed (exit code $LASTEXITCODE)" }
}

Invoke-Psql @("-d", "postgres", "-q", "-c", "DROP DATABASE IF EXISTS `"$DbName`" WITH (FORCE);")
Invoke-Psql @("-d", "postgres", "-q", "-c", "CREATE DATABASE `"$DbName`";")

$build = @("-d", $DbName, "-f", (Join-Path $here "rebuild.sql"))
if ($SkipSeed) { $build = @("-v", "skip_seed=1") + $build }
Invoke-Psql $build

if ($RunTests) {
    Invoke-Psql @("-d", $DbName, "-f", (Join-Path $here "tests\01_smoke_test.sql"))
}
Write-Host "Rebuilt database $DbName" -ForegroundColor Green
