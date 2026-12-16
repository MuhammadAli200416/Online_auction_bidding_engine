#!/usr/bin/env bash
# Drop and recreate the auction database from the files in db/.
# Usage: db/rebuild.sh [dbname]        (default: auction_db)
#   Connection settings come from the usual PGHOST / PGPORT / PGUSER / PGPASSWORD.
#   SKIP_SEED=1 db/rebuild.sh   builds without demo data.
#   RUN_TESTS=1 db/rebuild.sh   also runs db/tests/01_smoke_test.sql.
set -euo pipefail
DB="${1:-auction_db}"
HERE="$(cd "$(dirname "$0")" && pwd)"

psql -v ON_ERROR_STOP=1 -d postgres -q -c "DROP DATABASE IF EXISTS \"$DB\" WITH (FORCE);"
psql -v ON_ERROR_STOP=1 -d postgres -q -c "CREATE DATABASE \"$DB\";"

EXTRA=()
[[ "${SKIP_SEED:-}" == "1" ]] && EXTRA+=(-v skip_seed=1)
psql -v ON_ERROR_STOP=1 "${EXTRA[@]}" -d "$DB" -f "$HERE/rebuild.sql"

if [[ "${RUN_TESTS:-}" == "1" ]]; then
  psql -v ON_ERROR_STOP=1 -d "$DB" -f "$HERE/tests/01_smoke_test.sql"
fi
echo "Rebuilt database $DB"
