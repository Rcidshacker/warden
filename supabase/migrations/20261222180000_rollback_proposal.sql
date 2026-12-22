-- Rollback (D50): undo one applied proposal. It can only restore the state that apply_proposal saved in audit_log, so the
-- approver login still cannot write a value of its own into work.*.
set role warden_owner;

alter table staging.proposals drop constraint proposals_status_check;
alter table staging.proposals
  add constraint proposals_status_check check (status in ('pending', 'approved', 'applied', 'rejected', 'rolled_back'));

-- 'cancelled': a send that failed for good and was given up by a rollback. It no longer holds back later rows.
alter table warden.outbox drop constraint outbox_status_check;
alter table warden.outbox add constraint outbox_status_check check (status in ('pending', 'sent', 'failed', 'cancelled'));

-- apply_proposal as before, plus one lock per work item: without it, `before` could be read while another transaction was
-- changing the item, and a later rollback would restore a state that had been undone.
create or replace function warden.apply_proposal(p_id uuid)
returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_hash    text;
  v_payload jsonb;
  v_kind    text;
  v_consent uuid;
  v_before  jsonb;
  v_after   jsonb;
begin
  -- Recompute the hash from the staging row itself.
  select encode(sha256(convert_to(payload::text, 'utf8')), 'hex'), payload, kind
    into v_hash, v_payload, v_kind
    from staging.proposals
   where proposal_id = p_id and status = 'approved'
     for update;
  if v_hash is null then
    raise exception 'no approved proposal' using errcode = '42501';
  end if;

  select consent_id into v_consent
    from warden.consents
   where proposal_id = p_id and payload_sha256 = v_hash
     and used_at is null and expires_at > now()
     for update;
  if v_consent is null then
    raise exception 'no valid consent' using errcode = '42501';
  end if;

  if v_kind <> 'work_item_upsert' then
    raise exception 'unsupported proposal kind' using errcode = '22023';
  end if;

  perform pg_advisory_xact_lock(hashtextextended(v_payload ->> 'external_ref', 0));
  select to_jsonb(w) into v_before from work.work_items w where w.external_ref = v_payload ->> 'external_ref';

  insert into work.work_items as w (external_ref, title, status, owner, due_date)
       values (v_payload ->> 'external_ref',
               v_payload ->> 'title',
               coalesce(v_payload ->> 'status', 'open'),
               v_payload ->> 'owner',
               (v_payload ->> 'due_date')::date)
  on conflict (external_ref) do update
        set title    = excluded.title,
            status   = case when v_payload ? 'status'   then excluded.status   else w.status   end,
            owner    = case when v_payload ? 'owner'    then excluded.owner    else w.owner    end,
            due_date = case when v_payload ? 'due_date' then excluded.due_date else w.due_date end
    returning to_jsonb(w.*) into v_after;

  insert into warden.audit_log (actor_role, action, proposal_id, before, after)
       values (session_user::text, 'apply', p_id, v_before, v_after);
  insert into warden.outbox (proposal_id, target, payload)
       values (p_id, 'work_item_upsert', v_payload);

  update warden.consents set used_at = now() where consent_id = v_consent;
  update staging.proposals set status = 'applied' where proposal_id = p_id;
end $$;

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
  v_outbox   uuid;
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

  -- The same lock as in apply_proposal, so no apply of this item can slip in between the checks below and the write.
  perform pg_advisory_xact_lock(hashtextextended(v_payload ->> 'external_ref', 0));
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
  select o.outbox_id, o.status, o.response -> 'replaced' into v_outbox, v_sent, v_replaced
    from warden.outbox o where o.proposal_id = p_id order by o.seq limit 1 for update;
  if v_sent = 'pending' then
    raise exception 'this change has not been sent to GitHub yet; wait for the apply service' using errcode = '22023';
  end if;
  if v_sent = 'failed' then
    update warden.outbox o set status = 'cancelled' where o.outbox_id = v_outbox;
    v_note := 'check it by hand: sending this change failed, and part of it may have arrived';
  elsif v_replaced is null then
    v_note := 'check it by hand: what Warden overwrote there was not recorded';
  elsif v_replaced = '{}' then
    v_note := 'no overwritten value was recorded, so nothing is sent; check it by hand if the apply service crashed while sending';
  elsif v_replaced::text like '%[REDACTED]%' then
    v_note := 'change the redacted fields back by hand: the log does not keep their old value';
  end if;
  -- only these fields: the response is written by the applier login, and must not choose the work item
  select jsonb_object_agg(r.key, r.value) into v_replaced
    from jsonb_each(coalesce(v_replaced, '{}')) r
   where r.key in ('title', 'status', 'owner') and r.value::text not like '%[REDACTED]%';
  if v_replaced is not null then
    -- `seen` is what Warden wrote, so the sender leaves a field alone if a person has changed it since
    v_github := v_replaced || jsonb_build_object('external_ref', v_payload ->> 'external_ref', 'seen',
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
