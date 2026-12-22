"""The SKILL.md frontmatter model (docs/04). Every registry rule that can be checked on one folder lives here."""
import hashlib
import json
import re
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)

from warden.registry import tools

_TAG = re.compile(r"^- \[(boundary|fact|scaffold)\] \S")


class Checklist(BaseModel):
    model_config = ConfigDict(extra="forbid")
    complexity: str = Field(min_length=1)
    economics: str = Field(min_length=1)
    bottleneck: str = Field(min_length=1)
    error_cost: str = Field(min_length=1)


class Skill(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    description: str
    owner: str = Field(min_length=1)
    version: int = Field(ge=1)
    control_class: Literal["single_call", "workflow", "agent"]
    tier: Literal["T0", "T1", "T2", "T3"]
    gate: Literal["none", "auto_undo", "human", "human_preview"]
    tool_grant: list[str]
    cost_cap_usd: float = Field(gt=0)
    time_cap_s: int = Field(gt=0)
    model_policy: dict[str, str]
    checklist: Checklist
    body: str = ""
    skill_sha256: str = ""  # hash of the whole SKILL.md, set by load_skill

    @field_validator("body")
    @classmethod
    def _instruction_lines_are_tagged(cls, body: str) -> str:
        for line in body.splitlines():
            if line.startswith("- ") and not _TAG.match(line):
                raise ValueError(f"instruction line needs a [boundary], [fact] or [scaffold] tag: {line[:60]!r}")
        return body

    @model_validator(mode="after")
    def _folder_name_and_tool_rules(self, info: ValidationInfo) -> "Skill":
        folder = (info.context or {}).get("folder")
        if folder is not None and folder != self.name:
            raise ValueError(f"folder name {folder!r} does not match frontmatter name {self.name!r}")
        unknown = [t for t in self.tool_grant if t not in tools.KNOWN_TOOLS]
        if unknown:
            raise ValueError(f"unknown tools: {unknown}")
        if self.tier in ("T2", "T3") and self.gate == "none":
            raise ValueError(f"tier {self.tier} needs a gate, not 'none'")
        writes = any(tools.KNOWN_TOOLS[t]["writes_commitment"] for t in self.tool_grant)
        if writes and (self.tier not in ("T2", "T3") or self.gate not in ("human", "human_preview")):
            raise ValueError("a tool that can write a commitment needs tier T2 or T3 and a human gate")
        return self

    @computed_field
    @property
    def manifest_sha256(self) -> str:
        manifests = {t: tools.KNOWN_TOOLS[t] for t in sorted(self.tool_grant)}
        return hashlib.sha256(json.dumps(manifests, sort_keys=True).encode()).hexdigest()
