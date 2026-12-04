# the same server, but with sessions switched on, the old way: only used by two_copies.sh to show the difference
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "servers", "github_releases"))
import server

server.mcp.run("streamable-http", host="127.0.0.1", port=int(sys.argv[1]), stateless_http=False)