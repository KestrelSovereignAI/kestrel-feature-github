"""Long issue reads through the actual SDK wrappers and an HTTP repository fixture."""
import hashlib
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from kestrel_feature_github.client import GitHubClient
from kestrel_feature_github.feature import GitHubFeature


@pytest.fixture
def issue_source(tmp_path, monkeypatch):
    monkeypatch.setenv("KESTREL_MAX_TOOL_RESULT_CHARS", "8000")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    folder = tmp_path / "repos" / "local" / "tests" / "issues"
    folder.mkdir(parents=True)
    issue = folder / "1"
    comments = folder / "2" / "comments"
    comments.parent.mkdir()
    body = "A" * 10600 + "撤回 🌏 " + 'x"\\\n' * 980 + "LAST-BYTE"
    issue.write_text(json.dumps({"body": body, "title": "Read through"}))
    comments.write_text(json.dumps([{"body": body}]))
    paths = []

    class Files(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path), **kwargs)

        def do_GET(self):
            paths.append(self.path)
            super().do_GET()

    with ThreadingHTTPServer(("127.0.0.1", 0), Files) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", issue, comments, body, paths
        finally:
            server.shutdown()
            thread.join()


async def expected_issue_result(tool, args, source, body):
    # Establish the independent SDK wire shape from the same document
    # with a one-word body. The result cap stays unchanged throughout.
    original = source.read_text()
    source.write_text(original.replace(json.dumps(body), '"PLACEHOLDER"'))
    reference = await tool.execute(**args)
    assert reference["confirmation"].count("PLACEHOLDER") == 1
    reference["confirmation"] = reference["confirmation"].replace("PLACEHOLDER", body)
    source.write_text(original)
    return reference


@pytest.mark.asyncio
@pytest.mark.parametrize("name,number", [("get_github_issue", 1), ("get_github_issue_comments", 2)])
async def test_read_issue_wire_through_final_byte(issue_source, name, number, monkeypatch):
    url, issue, comments, body, paths = issue_source
    feature = GitHubFeature()
    client = GitHubClient(token="local-fixture")
    client.BASE_URL = url
    feature._client = client
    tool = next(t for t in feature.get_tools() if t.name == name)
    args = {"repo": "local/tests", "issue_number": number}
    if number == 2:
        args.update(page=3, max_results=1)
    try:
        reference = await expected_issue_result(tool, args, issue if number == 1 else comments, body)
        paths.clear()
        first = await tool.execute(**args)
        assert first["status"] == "ok", first
        page = first["data"]
        digest = page["content_sha256"]
        total = page["total_chars"]
        assert name in first["confirmation"] and "content_sha256" in first["confirmation"]
        assert total > 8000 and "LAST-BYTE" not in page["content"]
        wire = ""
        result = first
        while True:
            page = result["data"]
            assert len(json.dumps(result)) <= 8000
            assert page["offset"] == len(wire)
            assert page["content_sha256"] == digest and page["total_chars"] == total
            assert page["returned_chars"] == len(page["content"]) > 0
            wire += page["content"]
            if page["next_offset"] is None:
                break
            assert len(wire) == page["next_offset"] < total
            result = await tool.execute(**args, offset=len(wire), content_sha256=digest)
        assert len(wire) == total
        assert hashlib.sha256(wire.encode()).hexdigest() == digest
        full = json.loads(wire)
        assert full["tool"] == name and body in full["confirmation"]
        assert wire.encode() == json.dumps(reference).encode()
        for bad in (total, total + 1):
            invalid = await tool.execute(**args, offset=bad, content_sha256=digest)
            assert invalid["status"] == "error" and "offset" in invalid["error"]
        with monkeypatch.context() as tiny:
            tiny.setenv("KESTREL_MAX_TOOL_RESULT_CHARS", "100")
            refused = await tool.execute(**args)
            assert refused["status"] == "error" and "cannot fit" in refused["error"]
        assert len(paths) > 1
        if number == 2:
            assert full["data"]["next_page"] == 4
            for path in paths:
                assert parse_qs(urlsplit(path).query) == {"page": ["3"], "per_page": ["1"]}
            assert (await tool.execute(**{**args, "page": 0}))["status"] == "error"
            assert (await tool.execute(**{**args, "max_results": 101}))["status"] == "error"
            comments.write_text("[]")
        else:
            issue.write_text(json.dumps({"body": "changed"}))
        offset = first["data"]["next_offset"]
        stale = await tool.execute(**args, offset=offset, content_sha256=digest)
        assert stale["status"] == "error" and "changed" in stale["error"]
        assert "content" not in (stale.get("data") or {})
        before = len(paths)
        assert (await tool.execute(**args, offset=offset, content_sha256="bad"))["status"] == "error"
        assert (await tool.execute(**args, offset=offset))["status"] == "error"
        assert (await tool.execute(**args, offset=-1))["status"] == "error"
        assert len(paths) == before
        small = await tool.execute(**args)
        assert small["status"] == "ok" and "next_offset" not in small["data"]
    finally:
        await client.close()
