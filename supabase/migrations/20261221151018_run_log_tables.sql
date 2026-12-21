-- W2.3: run-log tables (docs/01 data model). Append-only: warden_worker may INSERT and SELECT, never UPDATE or DELETE.
-- The worker writes them (docs/01 process table). Agent roles get no grant here, so a confused agent cannot forge its own log.
-- Redaction happens in the Python writer before insert (src/warden/redact.py). raw_sha256 is the hash of the unredacted reply.
-- Deviation from the docs/01 sketch: one `at` timestamp per step instead of started_at/ended_at (not used yet).

set role warden_owner;

create table warden.runs (
  run_id           uuid primary key default gen_random_uuid(),
  agent_name       text not null,                 -- becomes an FK to warden.agents in W2.4
  trigger_event_id text not null unique,          -- same event, one run (D-dedupe)
  status           text not null check (status in ('succeeded', 'failed', 'cap_hit')),
  started_at       timestamptz not null default now(),
  cost_usd         numeric(12, 6) not null default 0,
  cap_hit          boolean not null default false,
  error            text,
  output_redacted  jsonb
);
create index runs_agent_started_idx on warden.runs (agent_name, started_at);

create table warden.steps (
  run_id       uuid not null references warden.runs (run_id) on delete cascade,
  step_no      integer not null,
  kind         text not null check (kind in ('llm', 'tool', 'gate', 'apply')),
  at           timestamptz not null default now(),
  primary key (run_id, step_no)
);

create table warden.llm_calls (
  run_id             uuid not null,
  step_no            integer not null,
  model              text not null,
  input_tokens       integer not null,
  output_tokens      integer not null,
  cache_read_tokens  integer not null default 0,
  cache_write_tokens integer not null default 0,
  cost_usd           numeric(12, 6) not null default 0,
  prompt_redacted    jsonb not null,
  response_redacted  jsonb not null,
  raw_sha256         text not null,
  primary key (run_id, step_no),
  foreign key (run_id, step_no) references warden.steps (run_id, step_no) on delete cascade
);

create table warden.tool_calls (
  run_id          uuid not null,
  step_no         integer not null,
  tool_name       text not null,
  args_redacted   jsonb not null,
  result_redacted text,
  latency_ms      integer,
  error           text,
  manifest_sha256 text,                           -- pinned in W4.2
  primary key (run_id, step_no),
  foreign key (run_id, step_no) references warden.steps (run_id, step_no) on delete cascade
);

-- Prices in USD per million tokens, versioned by date: cost = usage x price at call time. Filled in W3.7 from real provider pages.
create table warden.price_table (
  model          text not null,
  effective_date date not null,
  input          numeric not null,
  output         numeric not null,
  cache_write_5m numeric,
  cache_write_1h numeric,
  cache_read     numeric,
  primary key (model, effective_date)
);

alter table warden.runs        enable row level security;
alter table warden.runs        force row level security;
alter table warden.steps       enable row level security;
alter table warden.steps       force row level security;
alter table warden.llm_calls   enable row level security;
alter table warden.llm_calls   force row level security;
alter table warden.tool_calls  enable row level security;
alter table warden.tool_calls  force row level security;
alter table warden.price_table enable row level security;
alter table warden.price_table force row level security;

create policy runs_owner_all        on warden.runs        for all to warden_owner using (true) with check (true);
create policy steps_owner_all       on warden.steps       for all to warden_owner using (true) with check (true);
create policy llm_calls_owner_all   on warden.llm_calls   for all to warden_owner using (true) with check (true);
create policy tool_calls_owner_all  on warden.tool_calls  for all to warden_owner using (true) with check (true);
create policy price_table_owner_all on warden.price_table for all to warden_owner using (true) with check (true);

create policy runs_worker_insert       on warden.runs       for insert to warden_worker with check (true);
create policy runs_worker_select       on warden.runs       for select to warden_worker using (true);
create policy steps_worker_insert      on warden.steps      for insert to warden_worker with check (true);
create policy steps_worker_select      on warden.steps      for select to warden_worker using (true);
create policy llm_calls_worker_insert  on warden.llm_calls  for insert to warden_worker with check (true);
create policy llm_calls_worker_select  on warden.llm_calls  for select to warden_worker using (true);
create policy tool_calls_worker_insert on warden.tool_calls for insert to warden_worker with check (true);
create policy tool_calls_worker_select on warden.tool_calls for select to warden_worker using (true);
create policy price_table_worker_select on warden.price_table for select to warden_worker using (true);

grant usage on schema warden to warden_worker;
grant insert, select on warden.runs, warden.steps, warden.llm_calls, warden.tool_calls to warden_worker;
grant select on warden.price_table to warden_worker;

reset role;
