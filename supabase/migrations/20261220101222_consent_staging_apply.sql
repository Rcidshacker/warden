-- W1.3: staging, consent, audit, outbox, and the two definer functions.
-- Consent is written only by warden.grant_consent; canonical rows only by warden.apply_proposal.
-- Hash method (decision O2/D28): sha256 of payload::text (jsonb text form is normalised by Postgres),
-- always recomputed from the staging row, never passed in.

set role warden_owner;

-- ---- tables (all RLS enabled + forced; policies only for the roles that need them) ----------

create table staging.proposals (
  proposal_id uuid primary key default gen_random_uuid(),
  run_id      uuid,
  agent_role  text not null,
  kind        text not null default 'work_item_upsert',
  payload     jsonb not null,
  status      text not null default 'pending'
              check (status in ('pending', 'approved', 'applied', 'rejected', 'expired')),
  created_at  timestamptz not null default now()
);
create index proposals_status_created_idx on staging.proposals (status, created_at);

create table warden.consents (
  consent_id     uuid primary key default gen_random_uuid(),
  proposal_id    uuid not null references staging.proposals (proposal_id),
  payload_sha256 text not null,
  approver       text not null,
  granted_at     timestamptz not null default now(),
  expires_at     timestamptz not null,
  used_at        timestamptz
);
create index consents_proposal_idx on warden.consents (proposal_id);

create table warden.audit_log (
  audit_id    bigint generated always as identity primary key,
  at          timestamptz not null default now(),
  actor_role  text not null,
  action      text not null,
  proposal_id uuid,
  before      jsonb,
  after       jsonb
);

create table warden.outbox (
  outbox_id   uuid primary key default gen_random_uuid(),  -- doubles as the idempotency key
  proposal_id uuid not null references staging.proposals (proposal_id),
  target      text not null,
  payload     jsonb not null,
  status      text not null default 'pending' check (status in ('pending', 'sent', 'failed')),
  attempts    integer not null default 0,
  sent_at     timestamptz,
  response    jsonb
);
create index outbox_status_idx on warden.outbox (status);

alter table staging.proposals enable row level security;
alter table staging.proposals force row level security;
alter table warden.consents   enable row level security;
alter table warden.consents   force row level security;
alter table warden.audit_log  enable row level security;
alter table warden.audit_log  force row level security;
alter table warden.outbox     enable row level security;
alter table warden.outbox     force row level security;

-- Owner path (the definer functions run as warden_owner).
create policy proposals_owner_all on staging.proposals for all to warden_owner using (true) with check (true);
create policy consents_owner_all  on warden.consents   for all to warden_owner using (true) with check (true);
create policy audit_owner_all     on warden.audit_log  for all to warden_owner using (true) with check (true);
create policy outbox_owner_all    on warden.outbox     for all to warden_owner using (true) with check (true);

-- Agent: may only INSERT its own pending proposals. No select, update or delete.
create policy proposals_agent_insert on staging.proposals
  for insert to agent_github_digest
  with check (status = 'pending' and agent_role = current_user::text);

-- Approver: may read proposals (diff previews). No writes.
create policy proposals_approver_read on staging.proposals
  for select to warden_approver using (true);

-- ---- grants (everything else stays denied) ---------------------------------------------------

grant usage on schema staging to agent_github_digest, warden_approver;
grant insert on staging.proposals to agent_github_digest;
grant select on staging.proposals to warden_approver;
grant usage on schema warden to warden_applier, warden_approver;

-- ---- functions ---------------------------------------------------------------------------------

create function warden.grant_consent(p_id uuid, p_ttl interval default interval '1 hour')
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
  select encode(sha256(convert_to(payload::text, 'utf8')), 'hex')
    into v_hash
    from staging.proposals
   where proposal_id = p_id and status = 'pending'
     for update;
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

create function warden.apply_proposal(p_id uuid)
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
        set title = excluded.title, status = excluded.status,
            owner = excluded.owner, due_date = excluded.due_date
    returning to_jsonb(w.*) into v_after;

  insert into warden.audit_log (actor_role, action, proposal_id, before, after)
       values (session_user::text, 'apply', p_id, v_before, v_after);
  insert into warden.outbox (proposal_id, target, payload)
       values (p_id, 'work_item_upsert', v_payload);

  update warden.consents set used_at = now() where consent_id = v_consent;
  update staging.proposals set status = 'applied' where proposal_id = p_id;
end $$;

revoke all on function warden.grant_consent(uuid, interval) from public;
revoke all on function warden.apply_proposal(uuid) from public;
grant execute on function warden.grant_consent(uuid, interval) to warden_approver;
grant execute on function warden.apply_proposal(uuid) to warden_applier;

reset role;
