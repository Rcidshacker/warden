-- W1.2/W1.3: consent and apply. S2, S5, S6, S7, S8 plus the agent staging boundary.
-- Docs: docs/02-security-governance.md. Rolls back; test-only grants never persist.
begin;
create extension if not exists pgtap with schema extensions;
select plan(51);

grant agent_github_digest to postgres with set true, inherit false;  -- test-only
grant warden_applier      to postgres with set true, inherit false;  -- test-only
grant warden_approver     to postgres with set true, inherit false;  -- test-only
grant warden_reader       to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to agent_github_digest, warden_owner, warden_applier, warden_approver, warden_reader;  -- test-only: lets the roles call pgTAP

set local role warden_owner;
insert into staging.proposals (proposal_id, agent_role, payload, status, kind) values
  ('00000000-0000-0000-0000-0000000000a1', 'agent_github_digest', '{"external_ref":"gh#1","title":"A","status":"open","owner":"ruchit","due_date":"2031-01-01"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a2', 'agent_github_digest', '{"external_ref":"gh#2","title":"B","status":"open"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a3', 'agent_github_digest', '{"external_ref":"gh#3","title":"C","status":"open"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a4', 'agent_github_digest', '{"external_ref":"gh#4","title":"D","status":"open"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a5', 'agent_github_digest', '{"external_ref":"gh#5","title":"E"}', 'pending', 'something_else'),
  ('00000000-0000-0000-0000-0000000000a6', 'agent_github_digest', '{"title":"no external_ref"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a7', 'agent_github_digest', '{"external_ref":"gh#7","title":"G"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a8', 'agent_github_digest', '{"external_ref":"gh#8","title":"H","due_date":"next friday"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000a9', 'agent_github_digest', '{"external_ref":"gh#10","title":"Old","status":"done","owner":"ruchit","due_date":"2031-01-01"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000aa', 'agent_github_digest', '{"external_ref":"gh#10","title":"New"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000ab', 'agent_github_digest', '{"external_ref":"gh#10","title":"New2","owner":"ana"}', 'pending', 'work_item_upsert'),
  ('00000000-0000-0000-0000-0000000000ac', 'agent_github_digest', '{"external_ref":"gh#11","title":"K"}', 'pending', 'work_item_upsert');
insert into staging.proposals (proposal_id, agent_role, payload, kind, created_at) values
  ('00000000-0000-0000-0000-0000000000ad', 'agent_github_digest', '{"external_ref":"gh#12","title":"Old"}', 'work_item_upsert', now() - interval '8 days');
reset role;

-- ---- agent staging boundary: it may insert its own pending proposal and nothing else --------
set local role agent_github_digest;
select lives_ok(
  $$insert into staging.proposals (agent_role, payload)
      values ('agent_github_digest', '{"external_ref":"gh#9","title":"Z"}')$$,
  'agent can INSERT its own pending proposal');
select throws_ok(
  $$insert into staging.proposals (agent_role, payload, created_at)
      values ('agent_github_digest', '{"external_ref":"gh#9","title":"Z"}', '2000-01-01')$$,
  '42501', null, 'agent cannot set created_at (column grant)');
select throws_ok(
  $$insert into staging.proposals (proposal_id, agent_role, payload)
      values ('00000000-0000-0000-0000-0000000000b2', 'agent_github_digest', '{"external_ref":"gh#9","title":"Z"}')$$,
  '42501', null, 'agent cannot choose its own proposal_id (column grant)');
select throws_ok(
  $$insert into staging.proposals (agent_role, payload)
      values ('agent_github_digest', jsonb_build_object('x', repeat('a', 70000)))$$,
  '23514', null, 'agent cannot stage a payload over 64 KB');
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
  '42501', 'no approved proposal', 'S5: apply on an unapproved proposal is denied');
reset role;
set local role warden_owner;
update staging.proposals set status = 'approved' where proposal_id = '00000000-0000-0000-0000-0000000000a1';  -- forced, no consent row
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$,
  '42501', 'no valid consent', 'S5: apply with approved status but no consent is denied');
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
  '42501', 'no valid consent', 'S6: apply after payload mutation is rejected (hash mismatch)');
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
  '42501', 'no approved proposal', 'S7: second apply with the same consent is rejected');
reset role;
-- Same, but with the status forced back to approved: only the consent's used_at can stop it now.
set local role warden_owner;
update staging.proposals set status = 'approved' where proposal_id = '00000000-0000-0000-0000-0000000000a3';
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a3')$$,
  '42501', 'no valid consent', 'S7: a used consent is rejected even when the status says approved');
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
  '42501', 'no valid consent', 'S8: apply with an expired consent is rejected');
reset role;

-- ---- an expired approval can be granted again (the proposal is not stranded) --------------------
set local role warden_approver;
select lives_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a4')$$,
  'expired consent: the approver can grant a fresh one');
reset role;
set local role warden_applier;
select lives_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a4')$$,
  'expired consent: apply works with the fresh consent');
reset role;

-- ---- no second live consent, TTL limits, reject ---------------------------------------------------
set local role warden_approver;
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a2')$$,
  'P0002', 'no pending proposal', 'a proposal with a live consent cannot get a second one');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a7', interval '0')$$,
  '22023', 'ttl must be between 0 and 24 hours', 'TTL of zero is rejected');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a7', interval '-1 hour')$$,
  '22023', 'ttl must be between 0 and 24 hours', 'negative TTL is rejected');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a7', interval '25 hours')$$,
  '22023', 'ttl must be between 0 and 24 hours', 'TTL over 24 hours is rejected');
select lives_ok($$select warden.reject_proposal('00000000-0000-0000-0000-0000000000a7')$$,
  'the approver can reject a pending proposal');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a7')$$,
  'P0002', 'no pending proposal', 'a rejected proposal cannot be approved');
reset role;
set local role warden_owner;
select is((select status from staging.proposals where proposal_id = '00000000-0000-0000-0000-0000000000a7'), 'rejected',
  'reject_proposal set the status to rejected');
reset role;
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000ac');
select warden.reject_proposal('00000000-0000-0000-0000-0000000000ac');
reset role;
set local role warden_owner;
select is((select count(*) from warden.consents
            where proposal_id = '00000000-0000-0000-0000-0000000000ac' and used_at is null and expires_at > now()),
          0::bigint, 'reject_proposal ends the proposal''s live consent');
reset role;

-- ---- approval refuses proposals apply could never apply ---------------------------------------------------
set local role warden_approver;
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a5')$$,
  '22023', 'unsupported proposal kind', 'approval refuses an unsupported proposal kind');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a6')$$,
  '22023', 'payload needs external_ref and title', 'approval refuses a payload with no external_ref');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a8')$$,
  '22007', null, 'approval refuses a payload with a bad due_date');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000ad')$$,
  '22023', 'proposal is older than 7 days; stage it again', 'approval refuses a proposal older than 7 days');
reset role;
set local role warden_owner;
select throws_ok($$update staging.proposals set status = 'expired' where proposal_id = '00000000-0000-0000-0000-0000000000a8'$$,
  '23514', null, 'the unused status expired no longer exists');
reset role;

-- apply keeps its own checks: force past approval (owner writes a matching consent) and call apply.
set local role warden_owner;
update staging.proposals set status = 'approved' where proposal_id in
  ('00000000-0000-0000-0000-0000000000a5', '00000000-0000-0000-0000-0000000000a6');
insert into warden.consents (proposal_id, payload_sha256, approver, expires_at)
  select proposal_id, encode(sha256(convert_to(payload::text, 'utf8')), 'hex'), 'test', now() + interval '1 hour'
    from staging.proposals where proposal_id in
    ('00000000-0000-0000-0000-0000000000a5', '00000000-0000-0000-0000-0000000000a6');
reset role;
set local role warden_applier;
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a5')$$,
  '22023', 'unsupported proposal kind', 'apply refuses an unsupported proposal kind');
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a6')$$,
  '23502', null, 'apply refuses a payload with no external_ref');
reset role;

-- ---- an update keeps owner, due_date and status the payload does not mention ----------------------------
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a9');
reset role;
set local role warden_applier;
select warden.apply_proposal('00000000-0000-0000-0000-0000000000a9');
reset role;
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000aa');
reset role;
set local role warden_applier;
select warden.apply_proposal('00000000-0000-0000-0000-0000000000aa');
reset role;
set local role warden_owner;
select results_eq(
  $$select title, status, owner, due_date::text from work.work_items where external_ref = 'gh#10'$$,
  $$values ('New'::text, 'done'::text, 'ruchit'::text, '2031-01-01'::text)$$,
  'a title-only update keeps status, owner and due_date');
reset role;
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000ab');
reset role;
set local role warden_applier;
select warden.apply_proposal('00000000-0000-0000-0000-0000000000ab');
reset role;
set local role warden_owner;
select results_eq(
  $$select title, status, owner, due_date::text from work.work_items where external_ref = 'gh#10'$$,
  $$values ('New2'::text, 'done'::text, 'ana'::text, '2031-01-01'::text)$$,
  'an update changes only the keys the payload names');
reset role;

-- ---- each login has only its own grants ---------------------------------------------------------------
set local role warden_applier;
select throws_ok($$select * from staging.proposals$$, '42501', null, 'applier cannot read proposals');
select throws_ok($$select * from warden.consents$$, '42501', null, 'applier cannot read consents');
select throws_ok($$select * from work.work_items$$, '42501', null, 'applier cannot read work_items directly');
select throws_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'applier cannot grant consent');
select throws_ok($$select warden.reject_proposal('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'applier cannot reject');
reset role;
set local role warden_approver;
select throws_ok($$update staging.proposals set status = 'approved'$$, '42501', null, 'approver cannot UPDATE proposals');
select throws_ok($$select * from warden.consents$$, '42501', null, 'approver cannot read consents');
select throws_ok($$select * from work.work_items$$, '42501', null, 'approver cannot read work_items directly');
select throws_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'approver cannot apply');
reset role;
set local role warden_reader;
select throws_ok($$select * from work.work_items$$, '42501', null, 'reader has no access to work_items yet');
select throws_ok($$select * from staging.proposals$$, '42501', null, 'reader has no access to proposals');
reset role;

select * from finish();
rollback;
