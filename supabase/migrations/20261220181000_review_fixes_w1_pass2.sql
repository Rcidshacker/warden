-- Week 1 second review pass (docs/09-review-findings.md, findings A, B, C, D).
-- A new migration, because migrations 1 to 3 are already applied to warden-dev.

set role warden_owner;

-- A: an update from a proposal keeps owner, due_date and status when the payload lacks the key.
-- Before, a title-only proposal blanked owner and due_date and reset status to 'open'.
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

-- C: refuse at approval time a proposal that apply_proposal could never apply
-- (unsupported kind, missing key, bad status, bad date). Before, it sat approved with a live consent.
create or replace function warden.grant_consent(p_id uuid, p_ttl interval default interval '1 hour')
returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_hash    text;
  v_payload jsonb;
  v_kind    text;
  v_created timestamptz;
  v_consent uuid;
begin
  if p_ttl is null or p_ttl <= interval '0' or p_ttl > interval '24 hours' then
    raise exception 'ttl must be between 0 and 24 hours' using errcode = '22023';
  end if;

  -- The hash comes from the staging row itself, locked so it cannot change under us.
  select encode(sha256(convert_to(p.payload::text, 'utf8')), 'hex'), p.payload, p.kind, p.created_at
    into v_hash, v_payload, v_kind, v_created
    from staging.proposals p
   where p.proposal_id = p_id
     and (p.status = 'pending'
          or (p.status = 'approved'
              and not exists (select 1 from warden.consents c
                               where c.proposal_id = p.proposal_id
                                 and c.used_at is null and c.expires_at > now())))
     for update of p;
  if v_hash is null then
    raise exception 'no pending proposal' using errcode = 'P0002';
  end if;

  -- B (decision D31): a proposal older than 7 days can no longer be approved; the agent stages it again.
  if v_created < now() - interval '7 days' then
    raise exception 'proposal is older than 7 days; stage it again' using errcode = '22023';
  end if;
  if v_kind <> 'work_item_upsert' then
    raise exception 'unsupported proposal kind' using errcode = '22023';
  end if;
  if v_payload ->> 'external_ref' is null or v_payload ->> 'title' is null then
    raise exception 'payload needs external_ref and title' using errcode = '22023';
  end if;
  if coalesce(v_payload ->> 'status', 'open') not in ('open', 'in_progress', 'blocked', 'done', 'cancelled') then
    raise exception 'payload status is not allowed' using errcode = '22023';
  end if;
  perform (v_payload ->> 'due_date')::date;  -- raises 22007 on a bad date

  -- Approver identity is the login, never a parameter.
  insert into warden.consents (proposal_id, payload_sha256, approver, expires_at)
       values (p_id, v_hash, session_user::text, now() + p_ttl)
    returning consent_id into v_consent;

  update staging.proposals set status = 'approved' where proposal_id = p_id;

  insert into warden.audit_log (actor_role, action, proposal_id, after)
       values (session_user::text, 'consent_granted', p_id,
               jsonb_build_object('consent_id', v_consent, 'payload_sha256', v_hash));
  return v_consent;
end $$;

-- B: nothing ever set 'expired' (age is refused at approval, not swept by a job), so the status goes.
alter table staging.proposals drop constraint proposals_status_check;
alter table staging.proposals
  add constraint proposals_status_check check (status in ('pending', 'approved', 'applied', 'rejected'));

-- D: rejecting a proposal also ends its open consents, so no live consent outlives the decision.
create or replace function warden.reject_proposal(p_id uuid)
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  update staging.proposals set status = 'rejected'
   where proposal_id = p_id and status in ('pending', 'approved');
  if not found then
    raise exception 'no open proposal' using errcode = 'P0002';
  end if;
  update warden.consents set expires_at = now()
   where proposal_id = p_id and used_at is null and expires_at > now();
  insert into warden.audit_log (actor_role, action, proposal_id)
       values (session_user::text, 'rejected', p_id);
end $$;

reset role;
