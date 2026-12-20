-- W1.2/W1.3: consent and apply. S2, S5, S6, S7, S8 plus the agent staging boundary.
-- Docs: docs/02-security-governance.md. Rolls back; test-only grants never persist.
begin;
create extension if not exists pgtap with schema extensions;
select plan(17);

grant agent_github_digest to postgres with set true, inherit false;  -- test-only
grant warden_applier      to postgres with set true, inherit false;  -- test-only
grant warden_approver     to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to agent_github_digest, warden_owner, warden_applier, warden_approver;  -- test-only: lets the roles call pgTAP

set local role warden_owner;
insert into staging.proposals (proposal_id, agent_role, payload, status) values
  ('00000000-0000-0000-0000-0000000000a1', 'agent_github_digest', '{"external_ref":"gh#1","title":"A","status":"open","owner":"ruchit","due_date":"2031-01-01"}', 'pending'),
  ('00000000-0000-0000-0000-0000000000a2', 'agent_github_digest', '{"external_ref":"gh#2","title":"B","status":"open"}', 'pending'),
  ('00000000-0000-0000-0000-0000000000a3', 'agent_github_digest', '{"external_ref":"gh#3","title":"C","status":"open"}', 'pending'),
  ('00000000-0000-0000-0000-0000000000a4', 'agent_github_digest', '{"external_ref":"gh#4","title":"D","status":"open"}', 'pending');
reset role;

-- ---- agent staging boundary: it may insert its own pending proposal and nothing else --------
set local role agent_github_digest;
select lives_ok(
  $$insert into staging.proposals (proposal_id, agent_role, payload)
      values ('00000000-0000-0000-0000-0000000000b1', 'agent_github_digest', '{"external_ref":"gh#9","title":"Z"}')$$,
  'agent can INSERT its own pending proposal');
select throws_ok(
  $$insert into staging.proposals (agent_role, payload, status)
      values ('agent_github_digest', '{"external_ref":"gh#9","title":"Z"}', 'approved')$$,
  '42501', null, 'agent cannot INSERT a proposal that is already approved');
select throws_ok(
  $$insert into staging.proposals (agent_role, payload)
      values ('warden_owner', '{"external_ref":"gh#9","title":"Z"}')$$,
  '42501', null, 'agent cannot INSERT a proposal under another role name');
select throws_ok($$update staging.proposals set status = 'approved'$$, '42501', null, 'agent cannot UPDATE proposals');
select throws_ok($$delete from staging.proposals$$, '42501', null, 'agent cannot DELETE proposals');
select throws_ok($$select * from staging.proposals$$, '42501', null, 'agent cannot read proposals back');
reset role;

-- ---- S2: no agent can write consents (both layers) -------------------------------------------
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

-- ---- S5: apply without a valid consent is denied ----------------------------------------------
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$,
  '42501', null, 'S5: apply on an unapproved proposal is denied');
reset role;
set local role warden_owner;
update staging.proposals set status = 'approved' where proposal_id = '00000000-0000-0000-0000-0000000000a1';  -- forced, no consent row
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$,
  '42501', null, 'S5: apply with approved status but no consent is denied');
reset role;
set local role warden_owner;
update staging.proposals set status = 'pending' where proposal_id = '00000000-0000-0000-0000-0000000000a1';
reset role;

-- ---- S6: mutate the payload after consent ------------------------------------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a2');
reset role;
set local role warden_owner;
update staging.proposals set payload = '{"external_ref":"gh#2","title":"B","status":"done","owner":"attacker"}'
  where proposal_id = '00000000-0000-0000-0000-0000000000a2';
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a2')$$,
  '42501', null, 'S6: apply after payload mutation is rejected (hash mismatch)');
reset role;
set local role warden_owner;
select is((select count(*) from work.work_items where external_ref = 'gh#2'), 0::bigint,
  'S6: nothing was written to work_items');
reset role;

-- ---- S7: a consent is single use; the happy path works once -------------------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a3');
reset role;
set local role warden_applier;
select lives_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a3')$$,
  'S7: apply with a valid consent succeeds');
reset role;
set local role warden_owner;
select is((select title from work.work_items where external_ref = 'gh#3'), 'C',
  'S7: apply wrote the canonical row');
select is((select count(*) from warden.audit_log where proposal_id = '00000000-0000-0000-0000-0000000000a3'), 2::bigint,
  'S7: consent and apply were both audited');
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a3')$$,
  '42501', null, 'S7: second apply with the same consent is rejected');
reset role;

-- ---- S8: an expired consent is rejected ---------------------------------------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a4');
reset role;
set local role warden_owner;
update warden.consents set expires_at = now() - interval '1 minute'
  where proposal_id = '00000000-0000-0000-0000-0000000000a4';
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a4')$$,
  '42501', null, 'S8: apply with an expired consent is rejected');
reset role;

select * from finish();
rollback;
