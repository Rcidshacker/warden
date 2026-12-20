-- Week 1 review fixes (ponytail audit items 2, 3, 4; see docs/09-review-findings.md).
-- A new migration, because the first two are already applied to warden-dev.

set role warden_owner;

-- #2: external_ref is the upsert key. NULLs never conflict in a unique column, so a proposal
-- without one inserted a new canonical row on every apply. Now it is required.
alter table work.work_items alter column external_ref set not null;

-- #4: the agent sets only these four columns. proposal_id, status and created_at come from defaults,
-- so an agent can no longer forge a creation time or pick its own id. Payload size is capped.
revoke insert on staging.proposals from agent_github_digest;
grant insert (run_id, agent_role, kind, payload) on staging.proposals to agent_github_digest;
alter table staging.proposals
  add constraint proposals_payload_size check (octet_length(payload::text) < 65536);

-- #3: a proposal whose consent expired (or was never used) can be approved again.
-- Before, it stayed 'approved' forever and nobody could move it. Only one live consent can exist.
create or replace function warden.grant_consent(p_id uuid, p_ttl interval default interval '1 hour')
returns uuid
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_hash    text;
  v_consent uuid;
begin
  if p_ttl is null or p_ttl <= interval '0' or p_ttl > interval '24 hours' then
    raise exception 'ttl must be between 0 and 24 hours' using errcode = '22023';
  end if;

  -- The hash comes from the staging row itself, locked so it cannot change under us.
  select encode(sha256(convert_to(p.payload::text, 'utf8')), 'hex')
    into v_hash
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

-- #3: the approver can say no. 'rejected' was a status nothing could set.
create function warden.reject_proposal(p_id uuid)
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
  insert into warden.audit_log (actor_role, action, proposal_id)
       values (session_user::text, 'rejected', p_id);
end $$;

revoke all on function warden.reject_proposal(uuid) from public;
grant execute on function warden.reject_proposal(uuid) to warden_approver;

reset role;
