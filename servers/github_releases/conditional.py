"""
Fetches a GitHub page with a conditional request (ETag). 
Called by the MCP tool and by the nightly collector, so it must not depend on MCP.
"""


from dataclasses import dataclass

import httpx

@dataclass
class FetchResult:
    status: int
    etag: str | None
    body: dict | list |None
    changed:  bool
    
    
class GithubError(Exception):
    def __init__(self, response, path):
        self.response = response
        self.status = response.status_code
        self.path = path
    
    def __str__(self):
        return f"Github answered {self.status} for {self.path}"
    
    
async def fetch_with_etag(client: httpx.AsyncClient, path: str, etag: str | None) -> FetchResult:
    headers = {}
    if etag is not None:
        headers["if-none-match"] = etag
        
    resp = await client.get(path, headers=headers)
    if resp.status_code == 200:
        return FetchResult(resp.status_code, resp.headers.get("etag"), resp.json(), changed=True)
    
    if resp.status_code == 304:
        # keep the server's current ETag; it can be the strong form of the weak one we sent, if it sent none, keep ours so the next call can still get a 304
        return FetchResult(resp.status_code, resp.headers.get("etag", etag), None, changed=False)
    
    
    raise GithubError(resp, path)