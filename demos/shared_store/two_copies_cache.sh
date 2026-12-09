#!/usr/bin/env bash
# two copies of the server share one Postgres table (ADR-0003)
# copy A asks GitHub and gets the full answer (200); copy B asks for the same release:
# GitHub answers 304 "unchanged" with no body, and copy B answers from the row copy A saved
# run from the repo root, with Postgres up (docker compose up -d) and DATABASE_URL set:
#   bash demos/shared_store/two_copies_cache.sh

PY=${PY:-.venv/bin/python}
PSQL=${PSQL:-docker compose exec -T postgres psql -U radar -d radar}
SERVER=servers/github_releases/server.py
REPO=${REPO:-modelcontextprotocol/python-sdk}
H=(-H "Content-Type: application/json" -H "Accept: application/json, text/event-stream"
   -H "MCP-Protocol-Version: 2026-07-28" -H "Mcp-Method: tools/call" -H "Mcp-Name: get_latest_release")
META='"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{},"io.modelcontextprotocol/clientInfo":{"name":"curl","version":"1"}}'
ROW="SELECT left(identity, 15) AS identity, etag, octet_length(body::text) AS body_bytes,
            to_char(fetched_at, 'HH24:MI:SS') AS fetched_at, to_char(checked_at, 'HH24:MI:SS') AS checked_at
     FROM github_cache WHERE path = '/repos/$REPO/releases/latest'"

[ -z "$DATABASE_URL" ] && { echo "set DATABASE_URL first"; exit 1; }
cleanup() { kill $(jobs -p) 2>/dev/null; }
trap cleanup EXIT

call() {  # $1 = port
  curl -s "${H[@]}" "http://127.0.0.1:$1/mcp" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"get_latest_release\",\"arguments\":{\"repo\":\"$REPO\"},$META}}" \
    | grep -oE '"tag":"[^"]*"|Error executing tool[^"]*' | head -1 | sed 's/^/  answer: /'
}

$PSQL -q -c "DELETE FROM github_cache WHERE path = '/repos/$REPO/releases/latest'" 2>/dev/null
MCP_TRANSPORT=http MCP_PORT=8001 $PY $SERVER > /dev/null 2>&1 &
MCP_TRANSPORT=http MCP_PORT=8002 $PY $SERVER > /dev/null 2>&1 &
sleep 3

echo "### call 1 -> copy A (8001): empty store, GitHub sends the full release (200)"
call 8001
$PSQL -c "$ROW"
sleep 3
echo "### call 2 -> copy B (8002): same release, GitHub says unchanged (304), the body comes from the store"
call 8002
$PSQL -c "$ROW"
echo "fetched_at unchanged + checked_at moved = copy B got a 304 and never downloaded the body"
