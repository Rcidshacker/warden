"""Known tools and their manifests. A skill may only be granted tools listed here.

`writes_commitment` marks a tool that could set an owner, due date or status. The hash over an
agent's tool manifests is pinned in warden.agents: sync refuses a change without --approve-manifest, and a run whose
hash differs from the pinned one does not start.
"""

KNOWN_TOOLS: dict[str, dict] = {
    "github.read_issues": {"description": "Read issues of one repository", "writes_commitment": False},
    "github.read_commits": {"description": "Read commits of one repository", "writes_commitment": False},
}
