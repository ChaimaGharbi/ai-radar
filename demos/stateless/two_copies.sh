#!/usr/bin/env bash
# runs two copies of the server and sends each request to a different copy
# new protocol: every call works. old protocol with sessions: copy B has never heard of copy A's session
# run from the repo root: bash demos/stateless/two_copies.sh

PY=${PY:-.venv/bin/python}
SERVER=servers/github_releases/server.py
H=(-H "Content-Type: application/json" -H "Accept: application/json, text/event-stream")
META='"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientCapabilities":{},"io.modelcontextprotocol/clientInfo":{"name":"curl","version":"1"}}'

cleanup() { kill $(jobs -p) 2>/dev/null; }
trap cleanup EXIT

echo "### NEW protocol (2026-07-28), two copies: A on 8001, B on 8002"
MCP_TRANSPORT=http MCP_PORT=8001 $PY $SERVER > /dev/null 2>&1 &
MCP_TRANSPORT=http MCP_PORT=8002 $PY $SERVER > /dev/null 2>&1 &
sleep 3

echo "server/discover -> A"
curl -s -o /dev/null -w "  HTTP %{http_code}\n" "${H[@]}" -H "MCP-Protocol-Version: 2026-07-28" -H "Mcp-Method: server/discover" \
  http://127.0.0.1:8001/mcp -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"server/discover\",\"params\":{$META}}"
echo "tools/list -> B"
curl -s -o /dev/null -w "  HTTP %{http_code}\n" "${H[@]}" -H "MCP-Protocol-Version: 2026-07-28" -H "Mcp-Method: tools/list" \
  http://127.0.0.1:8002/mcp -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\",\"params\":{$META}}"
echo "tools/call get_latest_release -> A"
curl -s "${H[@]}" -H "MCP-Protocol-Version: 2026-07-28" -H "Mcp-Method: tools/call" -H "Mcp-Name: get_latest_release" \
  http://127.0.0.1:8001/mcp -d "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"get_latest_release\",\"arguments\":{\"repo\":\"modelcontextprotocol/python-sdk\"},$META}}" \
  | grep -oE '"tag":"[^"]*"|Error executing tool[^"]*' | head -1 | sed 's/^/  /'
cleanup; sleep 1

echo
echo "### OLD protocol (2025-11-25) with sessions, two copies: A on 8011, B on 8012"
$PY demos/stateless/run_with_sessions.py 8011 > /dev/null 2>&1 &
$PY demos/stateless/run_with_sessions.py 8012 > /dev/null 2>&1 &
sleep 3

SID=$(curl -s -i "${H[@]}" http://127.0.0.1:8011/mcp \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"curl","version":"1"}}}' \
  | grep -i "^mcp-session-id" | awk '{print $2}' | tr -d '\r')
echo "initialize -> A: session $SID"
curl -s -o /dev/null "${H[@]}" -H "Mcp-Session-Id: $SID" -H "MCP-Protocol-Version: 2025-11-25" http://127.0.0.1:8011/mcp \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
echo "tools/list with that session -> A"
curl -s -o /dev/null -w "  HTTP %{http_code}\n" "${H[@]}" -H "Mcp-Session-Id: $SID" -H "MCP-Protocol-Version: 2025-11-25" \
  http://127.0.0.1:8011/mcp -d '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'
echo "tools/list with that session -> B"
curl -s -w "\n  HTTP %{http_code}\n" "${H[@]}" -H "Mcp-Session-Id: $SID" -H "MCP-Protocol-Version: 2025-11-25" \
  http://127.0.0.1:8012/mcp -d '{"jsonrpc":"2.0","id":3,"method":"tools/list","params":{}}' | sed 's/^/  /'