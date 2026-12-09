import pytest
import httpx

import conditional

@pytest.mark.anyio
async def test_200_returns_body_and_new_etag():
    
    def fake_github(request):
        return httpx.Response(200, json={"tag_name": "v1.0.0"}, headers={"etag": '"abc"'})
    
    transport = httpx.MockTransport(fake_github)
    
    async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
        res = await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", None)
    
    assert res.status == 200
    assert res.body == {"tag_name": "v1.0.0"}
    assert res.etag == '"abc"'
    assert res.changed
    
@pytest.mark.anyio
async def test_no_etag_sends_no_if_none_match():
    seen = []
    
    def fake_github(request):
        seen.append(request)
        return httpx.Response(200, json={"tag_name": "v1.0.0"})

    transport = httpx.MockTransport(fake_github)
    async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
        await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", None)
        
    assert len(seen) == 1
    assert "if-none-match" not in seen[0].headers
    

@pytest.mark.anyio
async def test_with_etag_sends_if_none_match():
    seen = []
    
    def fake_github(request):
        seen.append(request)
        return httpx.Response(200, json={"tag_name": "v1.0.0"})

    transport = httpx.MockTransport(fake_github)
    async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
        await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", 'W/"abc"')
        
    assert len(seen) == 1
    assert seen[0].headers["if-none-match"] == 'W/"abc"'
    
@pytest.mark.anyio
async def test_with_etag_responds_with_status_304():
    def fake_github(request):
        return httpx.Response(304, headers={"etag": '"abc"'})
    
    transport = httpx.MockTransport(fake_github)
    async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
        resp = await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", 'W/"abc"')
    
    assert not resp.changed
    assert resp.status == 304
    assert resp.body is None
    assert resp.etag == '"abc"' 

@pytest.mark.anyio
async def test_with_etag_responds_with_status_304_but_no_etag():
    sent_etag = 'W/"abc"'
    
    def fake_github(request):
        return httpx.Response(304)
    
    transport = httpx.MockTransport(fake_github)
    async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
        resp = await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", sent_etag)
    
    assert not resp.changed
    assert resp.status == 304
    assert resp.body is None
    assert resp.etag == sent_etag 
    
 
@pytest.mark.anyio
async def test_responds_with_status_404_raises_github_error():
    
    def fake_github(request):
        return httpx.Response(404)
    
    transport = httpx.MockTransport(fake_github)
    with pytest.raises(conditional.GithubError) as error:
        async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
            await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", None)

    assert error.value.status == 404
    assert error.value.response.status_code == 404
    
@pytest.mark.anyio
async def test_reponds_with_status_200_with_no_etag():
    def fake_github(request):
        return httpx.Response(200, json={"tag_name": "v0.0.1"})
    
    transport = httpx.MockTransport(fake_github)
    async with httpx.AsyncClient(base_url="https://api.github.com", transport=transport) as client:
        resp = await conditional.fetch_with_etag(client, "/repos/a/b/releases/latest", None)
        
    assert resp.status == 200
    assert resp.etag is None
    assert resp.changed


@pytest.fixture
def anyio_backend():
    return "asyncio"