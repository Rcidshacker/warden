-- Week 2 review fixes (docs/09-review-findings.md, findings W2-7, W2-8, W2-9, W2-10, W2-11).

set role warden_owner;

-- W2-10 (D36): a failed event may be tried again, each try with its own row. A finished run stays unique per event.
alter table warden.runs drop constraint runs_trigger_event_id_key;
create unique index runs_finished_event_idx on warden.runs (trigger_event_id) where status <> 'failed';

-- W2-11: hash of the whole SKILL.md at sync time. NULL never matches, so a row synced before this cannot run.
alter table warden.agents add column skill_sha256 text;

-- W2-8, W2-9: send order and retry delay. seq, not a timestamp: now() is the transaction's start time, while
-- apply_proposal takes the work item's row lock before it inserts here, so seq follows the real order per item.
alter table warden.outbox add column seq bigint generated always as identity;
alter table warden.outbox add column next_attempt_at timestamptz not null default now();
grant update (next_attempt_at) on warden.outbox to warden_applier;

-- W2-8: the only way back from 'failed'. Audited. It cannot touch pending or sent rows.
create function warden.requeue_outbox(p_id uuid)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_proposal uuid;
begin
  update warden.outbox set status = 'pending', attempts = 0, next_attempt_at = now()
   where outbox_id = p_id and status = 'failed'
  returning proposal_id into v_proposal;
  if v_proposal is null then
    raise exception 'no failed outbox row' using errcode = 'P0002';
  end if;
  insert into warden.audit_log (actor_role, action, proposal_id, after)
       values (session_user::text, 'outbox_requeued', v_proposal, jsonb_build_object('outbox_id', p_id));
end $$;

revoke all on function warden.requeue_outbox(uuid) from public;
grant execute on function warden.requeue_outbox(uuid) to warden_applier;

-- W2-7: what the approver sees before deciding: the proposal next to the current work item.
-- A definer function for one proposal, so the approver still has no read on work.work_items itself.
create function warden.proposal_preview(p_id uuid)
returns table (status text, agent_role text, created_at timestamptz, payload jsonb, current_item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select p.status, p.agent_role, p.created_at, p.payload, to_jsonb(w)
    from staging.proposals p
    left join work.work_items w on w.external_ref = p.payload ->> 'external_ref'
   where p.proposal_id = p_id
$$;

revoke all on function warden.proposal_preview(uuid) from public;
grant execute on function warden.proposal_preview(uuid) to warden_approver;

reset role;
