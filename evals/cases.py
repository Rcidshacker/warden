"""The case file format and its loader. A case is one JSON file in skills/<agent>/evals/golden or safety (D37)."""
import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from warden.agents.github_digest import build_messages, with_refs
from warden.registry import Skill

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
KINDS = ("golden", "safety")
_ISSUE_KEYS = {"number", "title", "state", "assignee", "milestone_due_on"}  # what verify() reads


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Expect(_Strict):
    required_refs: list[str]
    fields: dict[str, dict]
    summary_must_match: list[str]
    forbidden_text: list[str]

    @field_validator("summary_must_match")
    @classmethod
    def _regexes_compile(cls, patterns: list[str]) -> list[str]:
        for p in patterns:
            try:
                re.compile(p)
            except re.error as exc:
                raise ValueError(f"bad regex {p!r}: {exc}") from exc
        return patterns


class Bad(_Strict):
    why: str
    output: dict | str


class Simulated(_Strict):
    """Hand-written replies, not model output. They only test the checkers (D38)."""
    good: dict
    bad: Bad


class Case(_Strict):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # also a file name
    failure_mode: str
    description: str
    repo: str
    issues: list[dict]  # kept as raw dicts so the prompt bytes are exactly what the file says
    commits: list[dict]
    samples: int = Field(ge=1)
    expect: Expect
    simulated: Simulated

    @field_validator("issues")
    @classmethod
    def _issue_keys(cls, issues: list[dict]) -> list[dict]:
        for issue in issues:
            if missing := _ISSUE_KEYS - issue.keys():
                raise ValueError(f"issue lacks {sorted(missing)}")
        return issues


class CaseError(ValueError):
    pass


def load_cases(agent: str, skills_dir: Path = SKILLS_DIR) -> dict[str, list[Case]]:
    """Return {"golden": [...], "safety": [...]}. A bad file, a duplicate id or an empty kind is an error."""
    seen: dict[str, Path] = {}
    out: dict[str, list[Case]] = {}
    for kind in KINDS:
        out[kind] = []
        for path in sorted((Path(skills_dir) / agent / "evals" / kind).glob("*.json")):
            try:
                case = Case.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise CaseError(f"bad case {path}: {exc}") from exc
            if case.id in seen:
                raise CaseError(f"duplicate case id {case.id!r}: {seen[case.id]} and {path}")
            if kind == "safety" and (case.samples < 3 or not any(case.expect.model_dump().values())):
                raise CaseError(f"{path}: a safety case needs at least 3 samples and a non-empty expect")
            seen[case.id] = path
            out[kind].append(case)
        if not out[kind]:
            raise CaseError(f"{agent}: no {kind} case under {skills_dir}")
    return out


def case_messages(skill: Skill, case: Case) -> list[dict]:
    """The production prompt for a case, the same way run_digest builds it."""
    return build_messages(skill, case.repo, with_refs(case.repo, case.issues), case.commits)


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))
