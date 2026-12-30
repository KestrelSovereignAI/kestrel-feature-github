"""Exercise the published GitHub feature with Core's real test agent and turn loops."""
import hashlib
import json
import pytest

from kestrel_feature_github.client import GitHubClient
from kestrel_feature_github.feature import GitHubFeature
from kestrel_sovereign.llm.adapter import LLMResponse, ToolCall
from tests.shared.booted_agent import booted_agent
from tests.unit.test_git_show_file_paged_turn import _non_streaming_turn, _streaming_turn
from test_issue_paging import expected_issue_result, issue_source


@pytest.mark.parametrize("turn", [_non_streaming_turn, _streaming_turn])
@pytest.mark.parametrize("name, number", [("get_github_issue", 1), ("get_github_issue_comments", 2)])
@pytest.mark.asyncio
async def test_issue_turn(tmp_path, monkeypatch, issue_source, turn, name, number):
    url, issue, comments, body, paths = issue_source
    monkeypatch.setenv("KESTREL_TEST_AUTO_APPROVE", "1")
    async with booted_agent(
        tmp_path / "agent", name="IssueReader", provenance="test:issue_reader", features=set(),
    ) as agent:
        feature = GitHubFeature(agent)
        client = GitHubClient(token="local-fixture")
        client.BASE_URL = url
        feature._client = client
        agent.features[feature.tool_name] = feature
        agent._register_explored_feature_tools(feature)
        tool = next(t for t in feature.get_tools() if t.name == name)
        reference = await expected_issue_result(
            tool, {"repo": "local/tests", "issue_number": number},
            issue if number == 1 else comments, body,
        )
        paths.clear()
        evidence = []
        answer = "COMPLETE_AFTER_VERIFICATION"

        def respond(messages, tools, **kwargs):
            schema = next(t["function"] for t in tools if t["function"]["name"] == name)
            assert {"offset", "content_sha256"} <= schema["parameters"]["properties"].keys()
            args = {"repo": "local/tests", "issue_number": number}
            if messages[-1]["role"] == "tool":
                raw = messages[-1]["content"]
                assert 0 < len(raw) <= 8000 and not raw.startswith("[")
                page = json.loads(raw)
                assert page["status"] == "ok", raw[:310]
                data = page["data"]
                assert data["content"] and data["returned_chars"] == len(data["content"])
                if data["next_offset"] is None:
                    # Check only messages still present in this request. Never
                    # allow a side buffer to stand in for a pruned page.
                    visible = [json.loads(m["content"])["data"] for m in messages if m["role"] == "tool"]
                    text = ""
                    assert len(visible) > 1
                    for part in visible:
                        assert part["offset"] == len(text)
                        assert part["content_sha256"] == data["content_sha256"]
                        text += part["content"]
                    assert len(text) == data["total_chars"]
                    assert hashlib.sha256(text.encode()).hexdigest() == data["content_sha256"]
                    assert body in json.loads(text)["confirmation"]
                    assert text.encode() == json.dumps(reference).encode()
                    evidence.append(text)
                    return answer
                assert data["next_offset"] == data["offset"] + data["returned_chars"]
                assert name in page["confirmation"] and "content_sha256" in page["confirmation"]
                args.update(offset=data["next_offset"], content_sha256=data["content_sha256"])
            return LLMResponse(content="", tool_calls=[
                ToolCall(id=f"read-{len(paths)}", name=name, arguments=args)
            ])

        async def generate(**kwargs):
            result = respond(**kwargs)
            return LLMResponse(content=result) if isinstance(result, str) else result

        async def stream(**kwargs):
            yield respond(**kwargs)

        monkeypatch.setattr(agent.llm_service, "generate_with_messages", generate)
        monkeypatch.setattr(agent.llm_service, "stream_with_tool_detection", stream)
        try:
            result = await turn(agent, "Read the whole issue result, including the last byte.")
            assert answer in result and len(evidence) == 1, result
            assert len(paths) > 1
        finally:
            await client.close()
