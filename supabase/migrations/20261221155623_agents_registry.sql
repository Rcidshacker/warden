-- W2.4: the agent registry (docs/01), compiled from skills/*/SKILL.md by `warden registry sync`.
-- Tier and gate are security settings, so only the owner path writes this table (the sync runs as a
-- deploy login that can SET ROLE warden_owner). warden_worker may only read it, so a compromised
-- worker cannot promote an agent. Pinned tool-manifest checks arrive in W4.2.

set role warden_owner;

create table warden.agents (
  agent_id        uuid primary key default gen_random_uuid(),
  name            text not null unique check (name ~ '^[a-z][a-z0-9-]*$'),
  version         integer not null check (version >= 1),
  owner           text not null check (owner <> ''),
  tier            text not null check (tier in ('T0', 'T1', 'T2', 'T3')),
  control_class   text not null check (control_class in ('single_call', 'workflow', 'agent')),
  tool_grant      jsonb not null,
  gate            text not null check (gate in ('none', 'auto_undo', 'human', 'human_preview')),
  cost_cap_usd    numeric(12, 6) not null check (cost_cap_usd > 0),
  time_cap_s      integer not null check (time_cap_s > 0),
  model_policy    jsonb not null,
  checklist       jsonb not null,
  manifest_sha256 text not null,
  status          text not null default 'active' check (status in ('active', 'retired')),
  skill_path      text not null,
  updated_at      timestamptz not null default now(),
  -- a write-capable tier may not run without a human in the loop (docs/04)
  check (not (tier in ('T2', 'T3') and gate = 'none'))
);

alter table warden.agents enable row level security;
alter table warden.agents force row level security;
create policy agents_owner_all    on warden.agents for all    to warden_owner  using (true) with check (true);
create policy agents_worker_select on warden.agents for select to warden_worker using (true);

grant select on warden.agents to warden_worker;

reset role;
