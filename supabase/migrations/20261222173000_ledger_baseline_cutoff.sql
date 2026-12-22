-- Final review: a baseline counts only if it was timed before the agent first did the task. The first version compared with
-- the time the first run was recorded, which can be days later. The start is copied here because runs are purged after 30 days.
set role warden_owner;

alter table warden.ledger add column run_started_at timestamptz not null default now();

create or replace function warden.record_ledger(p_run uuid, p_task_type text, p_review numeric, p_rework numeric default 0)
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
                             review_minutes, rework_minutes, recorded_by, run_started_at)
  select p_run, v_agent, p_task_type, v_accepted, count(*),
         case when count(*) >= 5 then percentile_cont(0.25) within group (order by b.minutes) end,
         case when count(*) >= 5 then percentile_cont(0.5)  within group (order by b.minutes) end,
         case when count(*) >= 5 then percentile_cont(0.75) within group (order by b.minutes) end,
         p_review, p_rework, session_user::text, v_started
    from warden.task_baselines b
   where b.task_type = p_task_type
     -- least() ignores null, so the first recorded run is compared with its own start
     and b.at < least(v_started, (select min(l.run_started_at) from warden.ledger l where l.task_type = p_task_type))
  returning ledger_id into v_id;
  return v_id;
end $$;

reset role;
