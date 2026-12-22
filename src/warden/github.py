"""Live GitHub over REST, with GitHub App installation tokens (parked items P7 and P8).

The reader is for the worker (read-only token). The sender is for the apply service only (writer token).
Errors carry a status and GitHub's message, never a token, JWT or key.
"""
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import jwt

API = "https://api.github.com"
API_VERSION = "2026-03-10"  # this version has no singular `assignee` field, only `assignees`
TIMEOUT = 20.0

READ_PERMISSIONS = {"issues": "read", "contents": "read", "metadata": "read"}
WRITE_PERMISSIONS = {"issues": "write", "metadata": "read"}

ISSUE_DAYS, MAX_ISSUES, COMMIT_DAYS, MAX_COMMITS = 30, 100, 7, 100
MAX_PAGES = 10
MAX_BODY, MAX_MESSAGE = 4000, 1000

_REPO = re.compile(r"(?!\.\.?/)[A-Za-z0-9_.-]+/(?!\.\.?$)[A-Za-z0-9_.-]+")
_NAME = re.compile(r"[A-Za-z0-9_.-]+")
_REF = re.compile(r"([A-Za-z0-9_.-]+)#([1-9][0-9]*)")


class GitHubError(RuntimeError):
    replaced: dict = {}  # what a failed write may already have overwritten; see GitHubSender  # noqa: RUF012


def parse_repos(text: str) -> dict[str, str]:
    """`name=owner/repo,name2=owner/repo2` to a dict. This is the allowlist of repositories."""
    repos: dict[str, str] = {}
    for entry in filter(None, (part.strip() for part in text.split(","))):
        name, _, full = (s.strip() for s in entry.partition("="))
        if not _NAME.fullmatch(name) or not _REPO.fullmatch(full) or name in repos:
            raise ValueError("WARDEN_REPOS entries must be unique name=owner/repo pairs")
        repos[name] = full
    if not repos:
        raise ValueError("WARDEN_REPOS names no repository")
    return repos


def _request(client: httpx.Client, method: str, url: str, token: str, **kwargs) -> httpx.Response:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
               "Authorization": f"Bearer {token}", "User-Agent": "warden"}
    try:
        response = client.request(method, url, headers=headers, timeout=TIMEOUT, follow_redirects=False, **kwargs)
    except httpx.HTTPError as exc:
        # only network errors have a message that cannot quote the request headers
        detail = f": {exc}" if isinstance(exc, httpx.NetworkError) else ""
        raise GitHubError(f"GitHub request failed: {type(exc).__name__}{detail}") from None
    if not response.is_success:
        try:
            message = str(response.json()["message"])[:200]
        except (ValueError, KeyError, TypeError):
            message = "no message"
        raise GitHubError(f"GitHub returned {response.status_code}: {message}")
    return response


def app_token(app_id: str, key_path: str, repo: str, client: httpx.Client | None = None, *,
              write: bool = False) -> Callable[[], str]:
    """A function that returns an installation token for the one repository `owner/repo`, cached until near expiry.

    `write=True` is for the writer App in the apply service. The default asks for read access only.
    """
    if not _REPO.fullmatch(repo):
        raise ValueError("repo must be owner/repo")
    client = client or httpx.Client()
    cached: list = [None, None]  # token, renew-after time

    def token() -> str:
        if cached[0] and datetime.now(UTC) < cached[1]:
            return cached[0]
        now = int(time.time())
        try:
            # iat in the past for clock drift; GitHub allows at most 10 minutes ahead
            signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": str(app_id)},
                                Path(key_path).read_bytes(), algorithm="RS256")
        except Exception as exc:  # noqa: BLE001  the message could quote the path or key, so only the type goes on
            raise GitHubError(f"cannot sign the GitHub App JWT: {type(exc).__name__}") from None
        installation = _request(client, "GET", f"{API}/repos/{repo}/installation", signed).json()["id"]
        data = _request(client, "POST", f"{API}/app/installations/{int(installation)}/access_tokens", signed,
                        json={"repositories": [repo.split("/")[1]],
                              "permissions": WRITE_PERMISSIONS if write else READ_PERMISSIONS}).json()
        cached[:] = data["token"], datetime.fromisoformat(data["expires_at"]) - timedelta(minutes=5)
        return cached[0]

    return token


def _cut(text: str | None, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + " [cut]"


class GitHubReader:
    """Same interface and dict shape as FixtureReader in agents/github_digest.py. Text from GitHub is untrusted."""

    def __init__(self, token: Callable[[], str], repos: dict[str, str], client: httpx.Client | None = None):
        self.token, self.repos, self.client = token, repos, client or httpx.Client()

    def _pages(self, repo: str, path: str, params: dict):
        if repo not in self.repos:
            raise GitHubError(f"repository {repo!r} is not in WARDEN_REPOS")
        url = f"{API}/repos/{self.repos[repo]}/{path}"
        for _ in range(MAX_PAGES):
            response = _request(self.client, "GET", url, self.token(), params=params)
            yield from response.json()
            url, params = response.links.get("next", {}).get("url"), None
            if url is None:
                return
            if not url.startswith(f"{API}/"):  # never send the token to another host
                raise GitHubError("GitHub pagination link points to another host")
        raise GitHubError(f"{path} of {repo} is longer than {MAX_PAGES} pages; the list would be incomplete")

    def read_issues(self, repo: str) -> list[dict]:
        """Issues (not pull requests) updated in the last ISSUE_DAYS days, open and closed, newest update first."""
        since = (datetime.now(UTC) - timedelta(days=ISSUE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        issues = []
        for i in self._pages(repo, "issues", {"state": "all", "since": since, "sort": "updated", "direction": "desc",
                                               "per_page": 100}):
            if "pull_request" in i:
                continue
            if len(issues) == MAX_ISSUES:  # a cut list would read as "nothing else changed", so fail instead
                raise GitHubError(f"{repo} has more than {MAX_ISSUES} issues updated in {ISSUE_DAYS} days")
            assignees = i.get("assignees") or []
            due = (i.get("milestone") or {}).get("due_on")
            issues.append({"number": i["number"], "title": i["title"], "state": i["state"],
                           # shortcut: one owner per work item, so only the first assignee is reported
                           "assignee": assignees[0]["login"] if assignees else None,
                           "milestone_due_on": due[:10] if due else None, "body": _cut(i.get("body"), MAX_BODY)})
        return issues

    def read_commits(self, repo: str) -> list[dict]:
        """Commits of the default branch in the last COMMIT_DAYS days. A cut list ends with an entry that says so."""
        since = (datetime.now(UTC) - timedelta(days=COMMIT_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        commits = []
        for c in self._pages(repo, "commits", {"since": since, "per_page": 100}):
            if len(commits) == MAX_COMMITS:
                commits.append({"sha": "", "author": "",
                                "message": f"[cut: only the newest {MAX_COMMITS} commits are listed]"})
                break
            author = (c.get("author") or {}).get("login") or (c["commit"].get("author") or {}).get("name", "")
            commits.append({"sha": c["sha"][:7], "author": author, "message": _cut(c["commit"]["message"], MAX_MESSAGE)})
        return commits


class GitHubSender:
    """The outbox `Sender`: sets title, state and assignee of one existing issue. It never creates one.

    Only a field that differs is written, so a repeat after a crash writes nothing and the idempotency key is not needed.
    `seen` in the payload is what the digest read. A field that people changed on GitHub since then is left alone and
    reported as `stale`: approving an old proposal must not undo newer work.
    """

    def __init__(self, token: Callable[[], str], repos: dict[str, str], client: httpx.Client | None = None):
        self.token, self.repos, self.client = token, repos, client or httpx.Client()

    def __call__(self, idempotency_key: str, target: str, payload: dict) -> dict:
        if target != "work_item_upsert":
            raise GitHubError(f"unsupported target {target!r}")
        ref = payload.get("external_ref")
        match = _REF.fullmatch(ref) if isinstance(ref, str) else None
        if not match or match[1] not in self.repos:
            raise GitHubError(f"external_ref {str(ref)[:80]!r} is not an issue of an allowed repository")
        url = f"{API}/repos/{self.repos[match[1]]}/issues/{match[2]}"

        not_synced = [f for f in ("due_date",) if f in payload]
        if payload.get("status") in ("in_progress", "blocked"):
            not_synced.append("status")

        # the issues endpoint also edits pull requests, so look before writing
        issue = _request(self.client, "GET", url, self.token()).json()
        if "pull_request" in issue:
            raise GitHubError(f"{ref} is a pull request, not an issue")
        assigned = [a["login"] for a in issue.get("assignees") or []]
        seen, change, stale = payload.get("seen") or {}, {}, []

        def differs(field: str, now) -> None:
            """Write this field, unless its value on GitHub is no longer the one the digest read (or that Warden wrote)."""
            if field in seen and now not in (seen[field], payload.get("previous_title") if field == "title" else seen[field]):
                stale.append(field)
            else:
                change[field] = None

        if "title" in payload and issue["title"].strip() != payload["title"].strip():
            differs("title", issue["title"])
        reason = {"done": "completed", "cancelled": "not_planned"}.get(payload.get("status"))
        if "status" in payload:
            if issue["state"] != ("closed" if reason else "open"):
                differs("state", issue["state"])
            elif reason and issue.get("state_reason") != reason:
                not_synced.append("state_reason")  # GitHub ignores a reason when the state does not change
        # an owner who is already one of several assignees needs no write, which would remove the others
        if "owner" in payload and (payload["owner"] or "").casefold() not in ([a.casefold() for a in assigned] or [""]):
            differs("assignee", assigned[0] if assigned else None)

        if "title" in change:
            change["title"] = payload["title"]
        if "state" in change:
            change["state"] = "closed" if reason else "open"
            if reason:
                change["state_reason"] = reason
        if "assignee" in change:  # replaces all assignees: a work item has one owner
            del change["assignee"]
            change["assignees"] = [payload["owner"]] if payload["owner"] else []
        # The old values, in the words of a payload, so that a rollback can put them back. An error after the write starts
        # carries them too: GitHub may have taken a part of it.
        # shortcut: lost if a crash falls between this write and the outbox mark (the resend finds nothing to change),
        # and only the first of several assignees is kept; store them before the write if either matters.
        old_status = "open" if issue["state"] == "open" else "cancelled" if issue.get("state_reason") == "not_planned" else "done"
        old = {"title": ("title", issue["title"]), "state": ("status", old_status), "assignees": ("owner", assigned[0] if assigned else None)}
        replaced = dict(old[field] for field in change if field in old)
        try:
            if change:
                issue = _request(self.client, "PATCH", url, self.token(), json=change).json()

            if "title" in change and issue["title"].strip() != change["title"].strip():
                raise GitHubError(f"{ref}: GitHub did not set the title")
            if "state" in change and issue["state"] != change["state"]:
                raise GitHubError(f"{ref}: GitHub did not set the state to {change['state']}")
            if "assignees" in change:  # GitHub drops a user who cannot be assigned, and still answers 200
                got = [a["login"].casefold() for a in issue.get("assignees") or []]
                if got != [a.casefold() for a in change["assignees"]]:
                    raise GitHubError(f"{ref}: GitHub did not set the assignee (can this user be assigned?)")
        except GitHubError as exc:
            exc.replaced = replaced
            raise
        return {"external_ref": ref, "updated": sorted(change), "state": issue["state"], "not_synced": not_synced, "stale": stale,
                "replaced": replaced}
