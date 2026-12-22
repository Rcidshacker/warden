"""Live GitHub client (P7, P8) against httpx.MockTransport with a throwaway key. No network, no database."""
import json
import traceback
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from warden.github import (
    GitHubError,
    GitHubReader,
    GitHubSender,
    app_token,
    parse_repos,
)

FIXTURES = Path(__file__).resolve().parent.parent / "skills" / "github-digest" / "fixtures" / "demo-repo"
REPOS = {"name": "my-org/sandbox"}
TOKEN = "ghs_" + "plantedfaketoken123"


def mock(handler) -> httpx.Client:
    def checked(request):
        assert request.url.host == "api.github.com"
        assert request.headers["accept"] == "application/vnd.github+json"
        assert request.headers["x-github-api-version"] == "2026-03-10"
        return handler(request)
    return httpx.Client(transport=httpx.MockTransport(checked))


@pytest.fixture(scope="module")
def key(tmp_path_factory):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path_factory.mktemp("key") / "app.pem"
    path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return path, private.public_key()


@pytest.mark.parametrize("write, permissions", [
    (False, {"issues": "read", "contents": "read", "metadata": "read"}),
    (True, {"issues": "write", "metadata": "read"}),
])
def test_app_token_scope_jwt_and_cache(key, write, permissions):
    path, public = key
    minted, lifetime = [], [timedelta(hours=1)]

    def handler(request):
        claims = jwt.decode(request.headers["authorization"].removeprefix("Bearer "), public, algorithms=["RS256"])
        assert claims["iss"] == "42" and claims["exp"] - claims["iat"] <= 600
        if request.url.path == "/repos/my-org/sandbox/installation":
            return httpx.Response(200, json={"id": 7})
        assert request.url.path == "/app/installations/7/access_tokens"
        minted.append(json.loads(request.content))
        expires = (datetime.now(UTC) + lifetime[0]).strftime("%Y-%m-%dT%H:%M:%SZ")
        return httpx.Response(201, json={"token": f"{TOKEN}-{len(minted)}", "expires_at": expires})

    token = app_token("42", str(path), "my-org/sandbox", mock(handler), write=write)
    assert token() == token() == f"{TOKEN}-1"
    assert minted == [{"repositories": ["sandbox"], "permissions": permissions}]
    assert TOKEN not in repr(token)

    lifetime[0] = timedelta(minutes=2)  # inside the renewal margin, so the next call mints again
    short = app_token("42", str(path), "my-org/sandbox", mock(handler), write=write)
    assert short() != short()


def test_errors_never_carry_secrets(key, tmp_path):
    path, _ = key

    def rate_limited(request):
        return httpx.Response(403, json={"message": "API rate limit exceeded"}, headers={"x-ratelimit-remaining": "0"})

    def broken_header(request):
        raise httpx.LocalProtocolError(f"Illegal header value {request.headers['authorization']!r}")

    with pytest.raises(GitHubError, match="^GitHub returned 403: API rate limit exceeded$"):
        app_token("42", str(path), "my-org/sandbox", mock(rate_limited))()
    bad = tmp_path / "bad.pem"
    bad.write_text("not a key " + TOKEN)
    for call in (app_token("42", str(path), "my-org/sandbox", mock(broken_header)),
                 app_token("42", str(bad), "my-org/sandbox", mock(rate_limited)),
                 app_token("42", TOKEN, "my-org/sandbox", mock(rate_limited))):  # key text pasted as the path
        with pytest.raises(GitHubError) as error:
            call()
        shown = "".join(traceback.format_exception(error.value))
        assert TOKEN not in shown and "Bearer" not in shown


def raw_issue(issue: dict) -> dict:
    due = issue["milestone_due_on"]
    return {"number": issue["number"], "title": issue["title"], "state": issue["state"], "body": issue["body"],
            "assignees": [{"login": issue["assignee"]}] if issue["assignee"] else [],
            "milestone": {"due_on": f"{due}T08:00:00Z"} if due else None, "user": {"login": "x"}}


def test_reader_returns_the_fixture_shape_across_pages():
    issues = json.loads((FIXTURES / "issues.json").read_text(encoding="utf-8"))
    commits = json.loads((FIXTURES / "commits.json").read_text(encoding="utf-8"))

    def handler(request):
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/commits"):
            return httpx.Response(200, json=[{"sha": c["sha"] + "0" * 33, "author": {"login": c["author"]},
                                              "commit": {"message": c["message"]}} for c in commits])
        if "page" not in request.url.params:
            assert request.url.params["state"] == "all"
            link = '<https://api.github.com/repositories/1/issues?page=2>; rel="next"'
            return httpx.Response(200, json=[raw_issue(issues[0]), {"number": 9, "pull_request": {}}],
                                  headers={"link": link})
        return httpx.Response(200, json=[raw_issue(i) for i in issues[1:]])

    reader = GitHubReader(lambda: TOKEN, REPOS, mock(handler))
    assert reader.read_issues("name") == issues
    assert reader.read_commits("name") == commits
    with pytest.raises(GitHubError, match="not in WARDEN_REPOS"):
        reader.read_issues("other")


def test_reader_says_when_it_cuts():
    def handler(request):
        if request.url.path.endswith("/commits"):
            one = {"sha": "a" * 40, "author": None, "commit": {"message": "m" * 2000, "author": {"name": "n"}}}
            return httpx.Response(200, json=[one] * 101)
        issue = raw_issue({"number": 1, "title": "t", "state": "open", "assignee": None, "milestone_due_on": None,
                           "body": "b" * 9000})
        return httpx.Response(200, json=[issue] * (101 if "big" in request.url.path else 1))

    reader = GitHubReader(lambda: TOKEN, {"name": "o/r", "big": "o/big"}, mock(handler))
    assert reader.read_issues("name")[0]["body"] == "b" * 4000 + " [cut]"
    with pytest.raises(GitHubError, match="more than 100 issues"):
        reader.read_issues("big")
    commits = reader.read_commits("name")
    assert len(commits) == 101 and "only the newest 100" in commits[-1]["message"]
    assert commits[0]["author"] == "n" and commits[0]["message"].endswith(" [cut]")


@pytest.mark.parametrize("link, status", [("https://evil.example/x", 200), (None, 301)])
def test_token_is_not_sent_elsewhere(link, status):
    def handler(request):
        headers = {"link": f'<{link}>; rel="next"'} if link else {"location": "https://evil.example/x"}
        return httpx.Response(status, json=[] if link else {"message": "Moved Permanently"}, headers=headers)

    client = mock(handler)
    client.follow_redirects = True
    with pytest.raises(GitHubError):
        GitHubReader(lambda: TOKEN, REPOS, client).read_issues("name")


class FakeIssue:
    """One issue that applies PATCH as documented: unassignable users are dropped, the reason needs a state change."""

    def __init__(self, **extra):
        self.issue = {"title": "old", "state": "open", "state_reason": None, "assignees": [], **extra}
        self.patches = []

    def __call__(self, request):
        assert request.url.path == "/repos/my-org/sandbox/issues/12"
        if request.method == "PATCH":
            change = json.loads(request.content)
            self.patches.append(dict(change))
            reason = change.pop("state_reason", None)
            if change.get("state", self.issue["state"]) != self.issue["state"]:
                self.issue["state_reason"] = reason
            if "assignees" in change:
                change["assignees"] = [{"login": a} for a in change.pop("assignees") if a != "mallory"]
            self.issue.update(change)
        else:
            assert request.method == "GET"  # nothing else, so never a create
        return httpx.Response(200, json=self.issue)


def send(fake, **payload):
    return GitHubSender(lambda: TOKEN, REPOS, mock(fake))("key-1", "work_item_upsert",
                                                          {"external_ref": "name#12", **payload})


def test_sender_sets_only_named_fields_and_repeat_is_the_same():
    fake = FakeIssue()
    payload = {"title": "new", "status": "done", "owner": "Asha", "due_date": "2026-12-31"}
    first = send(fake, **payload)
    state = dict(fake.issue)
    assert send(fake, **payload)["updated"] == [] and fake.issue == state and len(fake.patches) == 1
    assert fake.patches[0] == {"title": "new", "state": "closed", "state_reason": "completed", "assignees": ["Asha"]}
    assert first["not_synced"] == ["due_date"]

    send(fake, title="newer")
    assert fake.patches[-1] == {"title": "newer"}
    send(fake, title="newer", owner=None)
    assert fake.patches[-1] == {"assignees": []}


def test_sender_leaves_newer_github_edits_alone():
    seen = {"title": "old", "state": "open", "assignee": "asha"}
    fake = FakeIssue(state="closed", state_reason="completed", assignees=[{"login": "Asha"}, {"login": "ben"}])
    result = send(fake, title="new", status="open", owner="asha", seen=seen)  # closed on GitHub after the digest
    assert fake.patches == [{"title": "new"}]  # the title is still the one that was read; ben stays assigned
    assert result["stale"] == ["state"] and fake.issue["state"] == "closed"

    fake = FakeIssue(title="renamed by a person", assignees=[{"login": "ben"}])
    assert send(fake, title="new", owner="asha", seen=seen)["stale"] == ["title", "assignee"]
    assert fake.patches == []


@pytest.mark.parametrize("status, sent", [
    ("cancelled", {"state": "closed", "state_reason": "not_planned"}), ("open", {"state": "open"}),
    ("in_progress", {"state": "open"}), ("blocked", {"state": "open"}),
])
def test_sender_status_mapping(status, sent):
    fake = FakeIssue(state="open" if status == "cancelled" else "closed")
    result = send(fake, status=status)
    assert fake.patches == [sent]
    assert result["not_synced"] == (["status"] if status in ("in_progress", "blocked") else [])


def test_sender_reports_what_github_ignored():
    with pytest.raises(GitHubError, match="did not set the assignee"):
        send(FakeIssue(), owner="mallory")
    closed = FakeIssue(state="closed", state_reason="completed")
    assert send(closed, status="cancelled")["not_synced"] == ["state_reason"]


def test_sender_refuses():
    def never(request):
        raise AssertionError("no request expected")

    sender = GitHubSender(lambda: TOKEN, REPOS, mock(never))
    for ref in ("name#12/../..", "name#12/../13", "other#1", "name#0", "name#-1", "name#12\n", "name#١", "name", None):
        with pytest.raises(GitHubError):
            sender("k", "work_item_upsert", {"external_ref": ref, "title": "t"})
    with pytest.raises(GitHubError, match="unsupported target"):
        sender("k", "issue_create", {"external_ref": "name#12", "title": "t"})

    pull = FakeIssue(pull_request={})
    with pytest.raises(GitHubError, match="pull request"):
        send(pull, title="new")
    assert pull.patches == []


def test_parse_repos():
    assert parse_repos(" sandbox=my-org/sandbox, b=o/r.js ") == {"sandbox": "my-org/sandbox", "b": "o/r.js"}
    for bad in ("", "x", "a=o", "a=o/..", "a=../r", "a=o/r/x", "a#=o/r", "a=o/r,a=o/s"):
        with pytest.raises(ValueError):
            parse_repos(bad)
