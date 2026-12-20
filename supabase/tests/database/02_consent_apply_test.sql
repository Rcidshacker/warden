-- W1.2: consent and apply. S2, S5, S6, S7, S8 from docs/02-security-governance.md.
-- Written before the W1.3 objects exist, so it is red until migration 002.
-- Expected W1.3 shape: staging.proposals(proposal_id, agent_role, payload jsonb, status, created_at),
-- warden.consents(consent_id, proposal_id, payload_sha256, approver, granted_at, expires_at, used_at),
-- warden.grant_consent(p_id uuid) (as warden_approver), warden.apply_proposal(p_id uuid) (as warden_applier).
begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

grant agent_github_digest to postgres with set true, inherit false;  -- test-only
grant warden_applier      to postgres with set true, inherit false;  -- test-only
grant warden_approver     to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to agent_github_digest, warden_owner, warden_applier, warden_approver;  -- test-only: lets the roles call pgTAP

insert into staging.proposals (proposal_id, agent_role, payload, status) values
  ('00000000-0000-0000-0000-0000000000a1', 'agent_github_digest', '{"external_ref":"gh#1","title":"A","status":"open","owner":"ruchit","due_date":"2031-01-01"}', 'pending'),
  ('00000000-0000-0000-0000-0000000000a2', 'agent_github_digest', '{"external_ref":"gh#2","title":"B","status":"open"}', 'pending'),
  ('00000000-0000-0000-0000-0000000000a3', 'agent_github_digest', '{"external_ref":"gh#3","title":"C","status":"open"}', 'pending'),
  ('00000000-0000-0000-0000-0000000000a4', 'agent_github_digest', '{"external_ref":"gh#4","title":"D","status":"open"}', 'pending');

-- ---- S2: no agent can write consents (both layers) -------------------------------------
set local role agent_github_digest;
select throws_ok(
  $$insert into warden.consents (proposal_id, payload_sha256, approver, expires_at)
      values ('00000000-0000-0000-0000-0000000000a1', 'x', 'agent', now() + interval '1 hour')$$,
  '42501', null, 'S2/L1: agent cannot INSERT into warden.consents');
reset role;
set local role warden_owner;
grant usage on schema warden to agent_github_digest;  -- test-only
reset role;
set local role agent_github_digest;
select throws_ok(
  $$insert into warden.consents (proposal_id, payload_sha256, approver, expires_at)
      values ('00000000-0000-0000-0000-0000000000a1', 'x', 'agent', now() + interval '1 hour')$$,
  '42501', null, 'S2/L2: agent cannot INSERT into warden.consents (table grant)');
reset role;

-- ---- S5: apply without a valid consent is denied ----------------------------------------
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$,
  '42501', null, 'S5: apply on an unapproved proposal is denied');
reset role;
update staging.proposals set status = 'approved' where proposal_id = '00000000-0000-0000-0000-0000000000a1';  -- forced, no consent row
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$,
  '42501', null, 'S5: apply with approved status but no consent is denied');
reset role;
update staging.proposals set status = 'pending' where proposal_id = '00000000-0000-0000-0000-0000000000a1';

-- ---- S6: mutate the payload after consent -----------------------------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a2');
reset role;
update staging.proposals set payload = '{"external_ref":"gh#2","title":"B","status":"done","owner":"attacker"}'
  where proposal_id = '00000000-0000-0000-0000-0000000000a2';
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a2')$$,
  '42501', null, 'S6: apply after payload mutation is rejected (hash mismatch)');
reset role;
select is((select count(*) from work.work_items where external_ref = 'gh#2'), 0::bigint,
  'S6: nothing was written to work_items');

-- ---- S7: a consent is single use; the happy path works once ------------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a3');
reset role;
set local role warden_applier;
select lives_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a3')$$,
  'S7: apply with a valid consent succeeds');
reset role;
select is((select title from work.work_items where external_ref = 'gh#3'), 'C',
  'S7: apply wrote the canonical row');
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a3')$$,
  '42501', null, 'S7: second apply with the same consent is rejected');
reset role;

-- ---- S8: an expired consent is rejected -------------------------------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a4');
reset role;
update warden.consents set expires_at = now() - interval '1 minute'
  where proposal_id = '00000000-0000-0000-0000-0000000000a4';
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a4')$$,
  '42501', null, 'S8: apply with an expired consent is rejected');
reset role;

select * from finish();
rollback;
