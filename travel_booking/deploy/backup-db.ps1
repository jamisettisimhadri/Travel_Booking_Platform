# Tripway DB backup (Windows dev / staging)
# Usage: .\deploy\backup-db.ps1 -OutDir "C:\backups"
param(
  [string]$OutDir = "$env:USERPROFILE\tripway_backups",
  [string]$EnvFile = ".\.env"
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Path $OutDir | Out-Null }

# Parse .env (simple)
$envMap = @{}
Get-Content $EnvFile | Where-Object { $_ -match '^\s*[^#\s=].*=' } | ForEach-Object {
  $k, $v = $_.Split('=', 2)
  $envMap[$k.Trim()] = $v.Trim().Trim('"').Trim("'")
}
$dbName = $envMap['DB_NAME']; if (-not $dbName) { $dbName = 'travel_booking' }
$dbUser = $envMap['DB_USER']; if (-not $dbUser) { $dbUser = 'root' }
$dbPass = $envMap['DB_PASSWORD']; if (-not $dbPass) { $dbPass = '123456789' }
$dbHost = $envMap['DB_HOST']; if (-not $dbHost) { $dbHost = 'localhost' }
$dbPort = $envMap['DB_PORT']; if (-not $dbPort) { $dbPort = '3307' }

$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$out = Join-Path $OutDir "tripway_${stamp}.sql.gz"

$env:MYSQL_PWD = $dbPass
try {
  & mysqldump -h $dbHost -P $dbPort -u $dbUser $dbName | gzip -c > $out
  Write-Host "Backup written: $out"
} finally {
  Remove-Item Env:MYSQL_PWD -ErrorAction SilentlyContinue
}
