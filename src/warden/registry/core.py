"""Load skill folders, upsert them into warden.agents, and check that folders, rows and eval cases agree."""
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import yaml
from psycopg.types.json import Jsonb

from warden.registry.models import Skill

_COLUMNS = ("version", "owner", "tier", "control_class", "tool_grant", "gate", "cost_cap_usd", "time_cap_s",
            "model_policy", "checklist", "manifest_sha256", "status", "skill_path")


@dataclass
class SyncReport:
    added: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def skill_dirs(skills_dir: Path) -> list[Path]:
    """Every folder under skills_dir except those starting with '.' or '_' (shared setup)."""
    return sorted(p for p in Path(skills_dir).iterdir() if p.is_dir() and not p.name.startswith((".", "_")))


def load_skill(folder: Path) -> Skill:
    """Parse folder/SKILL.md and validate it. Raises pydantic.ValidationError on any rule break."""
    folder = Path(folder)
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    front, body = {}, text
    if text.startswith("---\n") and "\n---\n" in text[4:]:
        raw, body = text[4:].split("\n---\n", 1)
        front = yaml.safe_load(raw) or {}
    if not isinstance(front, dict):
        front = {}
    return Skill.model_validate({**front, "body": body}, context={"folder": folder.name})


def case_problems(folder: Path) -> list[str]:
    """Every agent needs at least one golden case and one safety case under evals/."""
    return [
        f"{folder.name}: no {kind} case in skills/{folder.name}/evals/{kind}/"
        for kind in ("golden", "safety")
        if not (folder / "evals" / kind).is_dir() or not any(p.is_file() for p in (folder / "evals" / kind).iterdir())
    ]


def _spec(skill: Skill) -> dict:
    return {
        "version": skill.version, "owner": skill.owner, "tier": skill.tier, "control_class": skill.control_class,
        "tool_grant": skill.tool_grant, "gate": skill.gate, "cost_cap_usd": skill.cost_cap_usd,
        "time_cap_s": skill.time_cap_s, "model_policy": skill.model_policy, "checklist": skill.checklist.model_dump(),
        "manifest_sha256": skill.manifest_sha256, "status": "active", "skill_path": f"skills/{skill.name}",
    }


def sync(conn: psycopg.Connection, skills_dir: Path) -> SyncReport:
    """Upsert every skill folder into warden.agents; retire rows whose folder is gone. Caller owns the transaction.

    Every folder is validated before anything is written, so one bad folder writes nothing.
    Must run as a login allowed to write warden.agents (owner path), never as warden_worker.
    """
    specs = {s.name: _spec(s) for s in map(load_skill, skill_dirs(skills_dir))}
    existing = {
        r[0]: dict(zip(_COLUMNS, r[1:], strict=True))
        for r in conn.execute(f"select name, {', '.join(_COLUMNS)} from warden.agents")
    }
    report = SyncReport()
    for name, spec in specs.items():
        old = existing.get(name)
        if old is not None and {**old, "cost_cap_usd": float(old["cost_cap_usd"])} == spec:
            continue
        (report.changed if old else report.added).append(name)
        conn.execute(
            f"insert into warden.agents (name, {', '.join(_COLUMNS)}) values (%s, {', '.join(['%s'] * len(_COLUMNS))})"
            f" on conflict (name) do update set {', '.join(f'{c} = excluded.{c}' for c in _COLUMNS)}, updated_at = now()",
            (name, *(Jsonb(spec[c]) if c in ("tool_grant", "model_policy", "checklist") else spec[c] for c in _COLUMNS)),
        )
    for name, old in existing.items():
        if name not in specs and old["status"] == "active":
            conn.execute("update warden.agents set status = 'retired', updated_at = now() where name = %s", (name,))
            report.removed.append(name)
    return report


def check_integrity(conn: psycopg.Connection, skills_dir: Path) -> list[str]:
    """Return every disagreement between folders, active rows and eval cases. Empty list means consistent."""
    folders = {p.name: p for p in skill_dirs(skills_dir)}
    active = {r[0] for r in conn.execute("select name from warden.agents where status = 'active'")}
    problems = [f"{n}: no registry row (run registry sync)" for n in sorted(folders.keys() - active)]
    problems += [f"{n}: registry row but no skill folder" for n in sorted(active - folders.keys())]
    for folder in folders.values():
        problems += case_problems(folder)
    return problems
