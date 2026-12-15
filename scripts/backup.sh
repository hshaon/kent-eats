#!/usr/bin/env bash
# Back up both databases into backups/<timestamp>/  (Chapter 16: backup & restore)
#   ./scripts/backup.sh
# Restore:
#   psql "$DATABASE_URL" -f backups/<ts>/kent_eats.sql
#   mongorestore --uri "$MONGODB_URI" --drop backups/<ts>/mongo
set -euo pipefail
DATABASE_URL="${DATABASE_URL:-postgresql://postgres:postgres@localhost:5432/kent_eats}"
MONGODB_URI="${MONGODB_URI:-mongodb://localhost:27017}"
TS=$(date +%Y%m%d-%H%M%S)
DIR="backups/$TS"
mkdir -p "$DIR"
pg_dump --clean --if-exists "$DATABASE_URL" > "$DIR/kent_eats.sql"
mongodump --uri "$MONGODB_URI" --db kent_eats --out "$DIR/mongo"
echo "Backup written to $DIR"
