#!/usr/bin/env bash
# Run a local .sql file against the store on the VM:  scripts/q.sh sql/top_repos.sql [-v days=30]
set -euo pipefail
file="$1"; shift
ssh oracle-vm "cd ~/ai-radar && docker compose exec -T postgres psql -U radar -d radar ${*:-}" < "$file"
