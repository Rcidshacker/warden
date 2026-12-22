-- Week 4: apply loop feed (P9), DBOS schema for the worker login (P12), notification budget (W4.1),
-- read-only MCP views (W4.2), value ledger (W4.3).

-- ---- P12: DBOS keeps its tables in a schema the worker login may create in, so the worker needs no wider login --------
create schema warden_dbos;
grant usage, create on schema warden_dbos to warden_worker;

set role warden_owner;

-- ---- P9: the applier may learn which proposals are ready, and nothing else about them ---------------------------------
create function warden.approved_proposals()
returns table (proposal_id uuid)
language sql
stable
security definer
set search_path = ''
as $$
  select p.proposal_id
    from staging.proposals p
    join warden.consents c on c.proposal_id = p.proposal_id and c.used_at is null and c.expires_at > now()
   where p.status = 'approved'
   order by c.granted_at, p.proposal_id
$$;
revoke all on function warden.approved_proposals() from public;
grant execute on function warden.approved_proposals() to warden_applier;

-- ---- W4.1: notification budget ------------------------------------------------------------------------------------------
create table warden.people (
  person_id     uuid primary key default gen_random_uuid(),
  name          text not null unique check (name <> ''),
  iana_timezone text not null,
  quiet_start   time not null default '21:00',
  quiet_end     time not null default '08:00',
  daily_budget  integer not null default 3 check (daily_budget between 0 and 20)
);

create table warden.notifications (
  notification_id uuid primary key default gen_random_uuid(),
  person_id       uuid not null references warden.people (person_id),
  agent_name      text not null,
  kind            text not null check (kind in ('digest', 'action_needed', 'blocking_gate', 'incident')),
  title           text not null check (title <> '' and length(title) <= 500),
  dedupe_key      text not null,
  cost_tokens     integer not null,          -- 0 when it waits for a digest
  local_day       date not null,             -- the person's calendar day the cost counts against
  created_at      timestamptz not null default now(),
  sent_at         timestamptz,               -- pushed at once, or handed over in a digest
  deferred_to     timestamptz,               -- the digest slot it waits for
  reason          text,
  unique (person_id, dedupe_key),
  check (kind <> 'incident' or coalesce(reason, '') ~ '\S')
);
create index notifications_budget_idx on warden.notifications (person_id, local_day);
create index notifications_waiting_idx on warden.notifications (person_id, deferred_to) where sent_at is null;

alter table warden.people        enable row level security;
alter table warden.people        force row level security;
alter table warden.notifications enable row level security;
alter table warden.notifications force row level security;
create policy people_owner_all        on warden.people        for all to warden_owner using (true) with check (true);
create policy notifications_owner_all on warden.notifications for all to warden_owner using (true) with check (true);

create function warden.check_timezone() returns trigger language plpgsql set search_path = '' as $$
begin
  if not exists (select 1 from pg_catalog.pg_timezone_names where name = new.iana_timezone) then
    raise exception 'unknown IANA time zone' using errcode = '22023';
  end if;
  return new;
end $$;
create trigger people_timezone before insert or update of iana_timezone on warden.people
  for each row execute function warden.check_timezone();

-- The next digest slot (09:00, 13:00, 17:00 local) after p_now.
create function warden.next_digest_slot(p_tz text, p_now timestamptz) returns timestamptz
language sql stable set search_path = '' as $$
  select min(slot) from (
    select ((p_now at time zone p_tz)::date + d + t) at time zone p_tz as slot
      from generate_series(0, 1) d, unnest(array['09:00', '13:00', '17:00']::time[]) t) s
   where slot > p_now
$$;

create function warden.is_quiet(p_person warden.people, p_now timestamptz) returns boolean
language sql stable set search_path = '' as $$
  select case when p_person.quiet_start <= p_person.quiet_end
              then t >= p_person.quiet_start and t < p_person.quiet_end
              else t >= p_person.quiet_start or t < p_person.quiet_end end
    from (select (p_now at time zone p_person.iana_timezone)::time as t) l
$$;
revoke all on function warden.is_quiet(warden.people, timestamptz) from public;

-- The decision. p_now is a parameter only here, so tests can freeze the clock; no login may execute this one.
-- The person row is locked first, so two workers cannot both spend the last token.
-- The day opens at 09:00 local plus up to 30 minutes of jitter (fixed per person and day). Before that, and in quiet hours,
-- only an incident is pushed. So the budget of a local calendar day is spent inside one window.
create function warden.decide_notification(p_person uuid, p_agent text, p_kind text, p_title text, p_dedupe text,
                                           p_reason text, p_now timestamptz)
returns table (notification_id uuid, pushed boolean, deferred_to timestamptz)
language plpgsql set search_path = '' as $$
#variable_conflict use_column
declare
  v_person warden.people;
  v_local  timestamp;
  v_opens  time;
  v_quiet  boolean;
  v_spent  integer;
  v_cost   integer;
  v_push   boolean;
begin
  select * into v_person from warden.people p where p.person_id = p_person for update;
  if not found then
    raise exception 'unknown person' using errcode = 'P0002';
  end if;
  return query select n.notification_id, n.deferred_to is null, n.deferred_to
                 from warden.notifications n where n.person_id = p_person and n.dedupe_key = p_dedupe;
  if found then
    return;  -- the same event twice is one notification
  end if;
  v_cost := case p_kind when 'digest' then 0 when 'action_needed' then 1 when 'blocking_gate' then 1 when 'incident' then 2 end;
  if v_cost is null then
    raise exception 'unknown notification kind' using errcode = '22023';
  end if;
  v_local := p_now at time zone v_person.iana_timezone;
  v_opens := time '09:00' + make_interval(secs => abs(hashtext(p_person::text || v_local::date::text)::bigint) % 1800);
  v_quiet := warden.is_quiet(v_person, p_now);
  select coalesce(sum(n.cost_tokens), 0) into v_spent
    from warden.notifications n where n.person_id = p_person and n.local_day = v_local::date;
  v_push := p_kind = 'incident'
            or (v_cost > 0 and not v_quiet and v_local::time >= v_opens and v_spent + v_cost <= v_person.daily_budget);
  return query
    insert into warden.notifications (person_id, agent_name, kind, title, dedupe_key, cost_tokens, local_day, created_at, sent_at, deferred_to, reason)
         values (p_person, p_agent, p_kind, p_title, p_dedupe, case when v_push then v_cost else 0 end, v_local::date, p_now,
                 case when v_push then p_now end,
                 case when not v_push then warden.next_digest_slot(v_person.iana_timezone, p_now) end, p_reason)
      returning notification_id, sent_at is not null, deferred_to;
end $$;
revoke all on function warden.decide_notification(uuid, text, text, text, text, text, timestamptz) from public;
revoke all on function warden.next_digest_slot(text, timestamptz) from public;

create function warden.notify(p_person uuid, p_agent text, p_kind text, p_title text, p_dedupe text, p_reason text default null)
returns table (notification_id uuid, pushed boolean, deferred_to timestamptz)
language sql security definer set search_path = '' as $$
  select * from warden.decide_notification(p_person, p_agent, p_kind, p_title, p_dedupe, p_reason, now())
$$;
revoke all on function warden.notify(uuid, text, text, text, text, text) from public;
grant execute on function warden.notify(uuid, text, text, text, text, text) to warden_worker;

-- Hand over everything whose digest slot has come, but not in quiet hours: then it waits until they end.
-- Marks it sent in the same statement.
create function warden.take_digest(p_person uuid)
returns table (kind text, title text, agent_name text, created_at timestamptz)
language sql security definer set search_path = '' as $$
  update warden.notifications n set sent_at = now()
   where n.person_id = p_person and n.sent_at is null and n.deferred_to <= now()
     and not exists (select 1 from warden.people p where p.person_id = p_person and warden.is_quiet(p, now()))
  returning n.kind, n.title, n.agent_name, n.created_at
$$;
revoke all on function warden.take_digest(uuid) from public;
grant execute on function warden.take_digest(uuid) to warden_worker;

create policy people_worker_select on warden.people for select to warden_worker using (true);
grant select on warden.people to warden_worker;

-- ---- W4.3: value ledger -------------------------------------------------------------------------------------------------
-- Every timed run is typed in by a person (approver login). `at` is stamped here, so a baseline cannot be back-dated.
create table warden.task_baselines (
  baseline_id bigint generated always as identity primary key,
  task_type   text not null check (task_type <> ''),
  minutes     numeric(8, 2) not null check (minutes > 0),
  timed_by    text not null check (timed_by <> ''),
  at          timestamptz not null default now()
);
-- One row per agent run that a person finished reviewing. A run with nothing accepted still costs its review minutes.
create table warden.ledger (
  ledger_id      bigint generated always as identity primary key,
  run_id         uuid not null unique,
  agent_name     text not null,
  task_type      text not null,
  accepted       boolean not null,
  holdout        boolean not null default false,
  baseline_n     integer not null,
  baseline_low   numeric(8, 2),              -- first quartile of the timed human runs; null while fewer than 5 exist
  baseline_mid   numeric(8, 2),
  baseline_high  numeric(8, 2),
  review_minutes numeric(8, 2) not null check (review_minutes >= 0),
  rework_minutes numeric(8, 2) not null check (rework_minutes >= 0),
  recorded_by    text not null,
  at             timestamptz not null default now()
);
alter table warden.task_baselines enable row level security;
alter table warden.task_baselines force row level security;
alter table warden.ledger         enable row level security;
alter table warden.ledger         force row level security;
create policy baselines_owner_all       on warden.task_baselines for all    to warden_owner    using (true) with check (true);
create policy ledger_owner_all          on warden.ledger         for all    to warden_owner    using (true) with check (true);
create policy baselines_approver_insert on warden.task_baselines for insert to warden_approver with check (true);
create policy baselines_approver_select on warden.task_baselines for select to warden_approver using (true);
create policy ledger_approver_select    on warden.ledger         for select to warden_approver using (true);
grant insert (task_type, minutes, timed_by), select on warden.task_baselines to warden_approver;
grant select on warden.ledger to warden_approver;

create function warden.record_ledger(p_run uuid, p_task_type text, p_review numeric, p_rework numeric default 0)
returns bigint
language plpgsql security definer set search_path = '' as $$
declare
  v_agent    text;
  v_started  timestamptz;
  v_accepted boolean;
  v_id       bigint;
begin
  select r.agent_name, r.started_at into v_agent, v_started from warden.runs r where r.run_id = p_run;
  if v_agent is null then
    raise exception 'unknown run' using errcode = 'P0002';
  end if;
  if exists (select 1 from staging.proposals p where p.run_id = p_run and p.status in ('pending', 'approved')) then
    raise exception 'run still has proposals that are pending, or approved but not applied' using errcode = '22023';
  end if;
  if not exists (select 1 from warden.task_baselines b where b.task_type = p_task_type) then
    raise exception 'no baseline has that task type' using errcode = '23503';  -- a typo could not be corrected later
  end if;
  v_accepted := exists (select 1 from staging.proposals p where p.run_id = p_run and p.status = 'applied');
  insert into warden.ledger (run_id, agent_name, task_type, accepted, baseline_n, baseline_low, baseline_mid, baseline_high,
                             review_minutes, rework_minutes, recorded_by)
  select p_run, v_agent, p_task_type, v_accepted, count(*),
         case when count(*) >= 5 then percentile_cont(0.25) within group (order by b.minutes) end,
         case when count(*) >= 5 then percentile_cont(0.5)  within group (order by b.minutes) end,
         case when count(*) >= 5 then percentile_cont(0.75) within group (order by b.minutes) end,
         p_review, p_rework, session_user::text
    from warden.task_baselines b
   where b.task_type = p_task_type
     -- only runs timed before this run and before the first agent run in the ledger for this task type
     and b.at < least(v_started, (select min(l.at) from warden.ledger l where l.task_type = p_task_type))
  returning ledger_id into v_id;
  return v_id;
end $$;
revoke all on function warden.record_ledger(uuid, text, numeric, numeric) from public;
grant execute on function warden.record_ledger(uuid, text, numeric, numeric) to warden_approver;

-- ---- W4.2: what the MCP server may read: these five views and no table (docs/02) -------------------------------------------
-- They run with the rights of their owner, warden_owner, on purpose: with security_invoker the reader would need grants on
-- the tables themselves. They leave out prompts, replies, tool arguments and tool results.
grant usage on schema warden to warden_reader;

create view warden.mcp_agents as
  select name, version, owner, tier, control_class, tool_grant, gate, cost_cap_usd, time_cap_s, status, updated_at from warden.agents;
create view warden.mcp_runs as
  select run_id, agent_name, status, started_at, cost_usd, cap_hit, error from warden.runs;
create view warden.mcp_run_steps as
  select s.run_id, s.step_no, s.kind, s.at, l.model, l.input_tokens, l.output_tokens, l.cost_usd, t.tool_name, t.latency_ms, t.error
    from warden.steps s
    left join warden.llm_calls l on l.run_id = s.run_id and l.step_no = s.step_no
    left join warden.tool_calls t on t.run_id = s.run_id and t.step_no = s.step_no;
create view warden.mcp_proposal_diffs as
  select p.proposal_id, p.run_id, p.agent_role, p.kind, p.status, p.created_at, p.payload as proposed,
         case when w.external_ref is not null
              then jsonb_build_object('title', w.title, 'status', w.status, 'owner', w.owner, 'due_date', w.due_date) end as current_item
    from staging.proposals p left join work.work_items w on w.external_ref = p.payload ->> 'external_ref';
create view warden.mcp_cost_summary as
  select agent_name, date_trunc('day', started_at) as day, count(*) as runs, sum(cost_usd) as cost_usd,
         count(*) filter (where cap_hit) as cap_hits, count(*) filter (where status = 'failed') as failed
    from warden.runs group by 1, 2;
grant select on warden.mcp_agents, warden.mcp_runs, warden.mcp_run_steps, warden.mcp_proposal_diffs, warden.mcp_cost_summary to warden_reader;

reset role;
