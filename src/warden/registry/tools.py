"""Known tools and their manifests. A skill may only be granted tools listed here.

`writes_commitment` marks a tool that could set an owner, due date or status. Pinned manifest hashes
(re-approval on change) arrive in W4.2; until then the hash is computed and stored but not compared.
"""

KNOWN_TOOLS: dict[str, dict] = {
    "github.read_issues": {"description": "Read issues of one repository", "writes_commitment": False},
    "github.read_commits": {"description": "Read commits of one repository", "writes_commitment": False},
}
