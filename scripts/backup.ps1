# Back up both databases into backups\<timestamp>\  (Chapter 16: backup & restore)
#   .\scripts\backup.ps1
# Restore:
#   psql $env:DATABASE_URL -f backups\<ts>\kent_eats.sql
#   mongorestore --uri $env:MONGODB_URI --drop backups\<ts>\mongo
$DatabaseUrl = if ($env:DATABASE_URL) { $env:DATABASE_URL } else { "postgresql://postgres:postgres@localhost:5432/kent_eats" }
$MongoUri = if ($env:MONGODB_URI) { $env:MONGODB_URI } else { "mongodb://localhost:27017" }
$Dir = Join-Path "backups" (Get-Date -Format "yyyyMMdd-HHmmss")
New-Item -ItemType Directory -Force $Dir | Out-Null
pg_dump --clean --if-exists $DatabaseUrl --file (Join-Path $Dir "kent_eats.sql")
mongodump --uri $MongoUri --db kent_eats --out (Join-Path $Dir "mongo")
Write-Output "Backup written to $Dir"
