#!/usr/bin/env bash
# Applies supabase/migrations/*.sql that are not yet in supabase_migrations.schema_migrations,
# using only the Supabase Management API (SUPABASE_ACCESS_TOKEN) — no database password.
# Versions listed in supabase/migrations/BASELINE are recorded as applied without running.
# Already-applied versions (from any repo, the dashboard or the CLI) are skipped.
set -euo pipefail
: "${SUPABASE_ACCESS_TOKEN:?}" "${SUPABASE_PROJECT_REF:?}"
DIR=${MIGRATIONS_DIR:-supabase/migrations}
API="https://api.supabase.com/v1/projects/$SUPABASE_PROJECT_REF/database/query"

sql() { # $1 = query; prints body, fails on HTTP error
  local body code
  body=$(mktemp)
  code=$(curl -sS -o "$body" -w '%{http_code}' -X POST "$API" \
    -H "Authorization: Bearer $SUPABASE_ACCESS_TOKEN" -H 'Content-Type: application/json' \
    --data "$(jq -n --arg q "$1" '{query:$q}')")
  if [[ "$code" != 2* ]]; then echo "::error::SQL failed (HTTP $code): $(head -c 800 "$body")" >&2; rm -f "$body"; return 1; fi
  cat "$body"; rm -f "$body"
}
record() { # version name statements
  local tag='$mig_'"$1"'$'
  sql "create schema if not exists supabase_migrations;
       create table if not exists supabase_migrations.schema_migrations(version text primary key, statements text[], name text);
       insert into supabase_migrations.schema_migrations(version,name,statements)
       values ('$1', $tag$2$tag, array[$tag$3$tag]) on conflict (version) do nothing" >/dev/null
}

applied=$(sql "select coalesce(json_agg(version),'[]') as v from supabase_migrations.schema_migrations" 2>/dev/null | jq -r '.[0].v[]?' || true)
is_applied() { grep -qx "$1" <<<"$applied"; }

if [[ -f "$DIR/BASELINE" ]]; then
  for v in $(grep -Eo '^[0-9]+' "$DIR/BASELINE"); do
    is_applied "$v" && continue
    f=$(ls "$DIR/${v}"_*.sql 2>/dev/null | head -1 || true)
    n=$(basename "${f:-${v}_baseline.sql}" .sql); n=${n#*_}
    record "$v" "$n" "-- applied by hand before automation (BASELINE)"
    echo "baseline recorded: $v $n"; applied+=$'\n'"$v"
  done
fi

count=0
for f in $(ls "$DIR"/*.sql 2>/dev/null | sort); do
  b=$(basename "$f" .sql); [[ "$b" =~ ^([0-9]+)_(.+)$ ]] || { echo "skip (name): $b"; continue; }
  v=${BASH_REMATCH[1]}; n=${BASH_REMATCH[2]}
  is_applied "$v" && continue
  grep -q "\$mig_${v}\\$" "$f" && { echo "::error::$f contains the reserved quote tag \$mig_${v}\$"; exit 1; }
  echo "applying $v $n"
  sql "$(cat "$f")" >/dev/null
  record "$v" "$n" "$(cat "$f")"
  applied+=$'\n'"$v"; count=$((count+1))
done
echo "migrations applied: $count"
