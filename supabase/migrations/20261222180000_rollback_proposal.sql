-- Rollback (D50): undo one applied proposal. It can only restore the state that apply_proposal saved in audit_log, so the
-- approver login still cannot write a value of its own into work.*.
set role warden_owner;

alter table staging.proposals drop constraint proposals_status_check;
alter table staging.proposals
  add constraint proposals_status_check check (status in ('pending', 'approved', 'applied', 'rejected', 'rolled_back'));

-- Returns {"from", "to", "github", "github_note"} for the approver to read. "to" is null when the work item is removed.
create function warden.rollback_proposal(p_id uuid)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_run      uuid;
  v_payload  jsonb;
  v_audit    bigint;
  v_before   jsonb;
  v_after    jsonb;
  v_now      work.work_items;
  v_sent     text;
  v_replaced jsonb;
  v_github   jsonb;
  v_note     text;
begin
  select p.run_id, p.payload into v_run, v_payload
    from staging.proposals p where p.proposal_id = p_id and p.status = 'applied' for update;
  select a.audit_id, a.before, a.after into v_audit, v_before, v_after
    from warden.audit_log a where a.proposal_id = p_id and a.action = 'apply';
  if v_payload is null or v_audit is null then
    raise exception 'no applied proposal has that id' using errcode = 'P0002';
  end if;

  -- The item is locked before the checks below, so no other apply can slip in between.
  select * into v_now from work.work_items w where w.external_ref = v_payload ->> 'external_ref' for update;
  if exists (select 1 from warden.audit_log a join staging.proposals p on p.proposal_id = a.proposal_id
              where a.action = 'apply' and a.audit_id > v_audit and p.status = 'applied'
                and a.after ->> 'external_ref' = v_payload ->> 'external_ref') then
    raise exception 'a newer proposal changed this work item; roll that one back first' using errcode = '22023';
  end if;
  if (v_now.title, v_now.status, v_now.owner, v_now.due_date) is distinct from
     (v_after ->> 'title', v_after ->> 'status', v_after ->> 'owner', (v_after ->> 'due_date')::date) then
    raise exception 'this work item was changed outside Warden since; nothing was rolled back' using errcode = '22023';
  end if;

  -- What the sender overwrote on GitHub is known only after it was sent.
  select o.status, o.response -> 'replaced' into v_sent, v_replaced
    from warden.outbox o where o.proposal_id = p_id order by o.seq limit 1;
  if v_sent <> 'sent' then
    raise exception 'this change has not been sent to GitHub yet; wait for the apply service, or requeue the failed row' using errcode = '22023';
  end if;
  if coalesce(v_replaced, '{}') = '{}' then
    v_note := 'nothing to undo: Warden changed no field there';
  elsif v_replaced::text like '%[REDACTED]%' then
    v_note := 'change it back by hand: the old value was redacted in the log';
  else
    -- `seen` is what Warden wrote, so the sender leaves a field alone if a person has changed it since
    v_github := jsonb_build_object('external_ref', v_payload ->> 'external_ref') || v_replaced || jsonb_build_object('seen',
      jsonb_build_object('title', v_payload ->> 'title', 'assignee', v_payload ->> 'owner',
                         'state', case when v_payload ->> 'status' in ('done', 'cancelled') then 'closed' else 'open' end));
    insert into warden.outbox (proposal_id, target, payload) values (p_id, 'work_item_upsert', v_github);
  end if;

  if v_before is null then
    delete from work.work_items w where w.id = v_now.id;
  else
    update work.work_items w
       set title = v_before ->> 'title', status = v_before ->> 'status', owner = v_before ->> 'owner',
           due_date = (v_before ->> 'due_date')::date
     where w.id = v_now.id;
  end if;
  update staging.proposals p set status = 'rolled_back' where p.proposal_id = p_id;
  -- the value ledger credits a run only while something it proposed is still applied
  update warden.ledger l set accepted = false
   where l.run_id = v_run and not exists (select 1 from staging.proposals p where p.run_id = v_run and p.status = 'applied');
  insert into warden.audit_log (actor_role, action, proposal_id, before, after)
       values (session_user::text, 'rollback', p_id, v_after, v_before);
  return jsonb_build_object('from', v_after, 'to', v_before, 'github', v_replaced, 'github_note', v_note);
end $$;
revoke all on function warden.rollback_proposal(uuid) from public;
grant execute on function warden.rollback_proposal(uuid) to warden_approver;

-- A rolled back proposal was approved: without this the run would later look rejected.
create or replace function warden.decided_runs()
returns table (run_id uuid, decision text)
language sql
stable
security definer
set search_path = ''
as $$
  select p.run_id,
         case when bool_or(p.status in ('approved', 'applied', 'rolled_back')) then 'approved' else 'rejected' end
    from staging.proposals p
   where p.run_id is not null
     and p.created_at > now() - interval '8 days'
   group by p.run_id
  having bool_and(p.status <> 'pending')
$$;

reset role;
