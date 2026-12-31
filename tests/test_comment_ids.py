"""Each listed comment carries its GitHub id, so a reader can cite it (#16)."""
import pytest

from kestrel_feature_github.feature import GitHubFeature


class _Comments:
    def __init__(self, comments):
        self.comments = comments

    async def get_issue_comments(self, repo, issue_number, per_page, page):
        return self.comments


@pytest.mark.asyncio
async def test_each_comment_renders_and_reports_its_id(monkeypatch):
    monkeypatch.setenv("KESTREL_MAX_TOOL_RESULT_CHARS", "8000")
    feature = GitHubFeature()
    feature._client = _Comments([
        {"id": 8239829975, "user": {"login": "alice"},
         "created_at": "2026-12-30T23:57:00Z", "body": "first"},
        {"id": 8241033786, "user": {"login": "bob"},
         "created_at": "2026-12-31T01:55:00Z", "body": "second"},
    ])
    result = await feature.get_github_issue_comments(
        issue_number=119, repo="local/tests", max_results=30, page=1,
    )
    assert result.error is None, result.error
    text = result.confirmation
    assert "## @alice (2026-12-30) comment 8239829975" in text
    assert "## @bob (2026-12-31) comment 8241033786" in text
    assert text.index("comment 8239829975") < text.index("first")
    assert text.index("first") < text.index("comment 8241033786") < text.index("second")
    assert result.data["comment_ids"] == [8239829975, 8241033786]


@pytest.mark.asyncio
async def test_a_comment_without_an_id_gets_no_id_in_its_heading(monkeypatch):
    monkeypatch.setenv("KESTREL_MAX_TOOL_RESULT_CHARS", "8000")
    feature = GitHubFeature()
    feature._client = _Comments([
        {"user": {"login": "alice"}, "created_at": "2026-12-30T23:57:00Z", "body": "no id"},
    ])
    result = await feature.get_github_issue_comments(
        issue_number=119, repo="local/tests", max_results=30, page=1,
    )
    assert result.error is None, result.error
    assert "## @alice (2026-12-30)\n" in result.confirmation
    assert "comment None" not in result.confirmation
    assert result.data["comment_ids"] == [None]
