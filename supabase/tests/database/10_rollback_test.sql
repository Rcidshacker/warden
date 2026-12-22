-- Rollback (D50): only the approver login may undo an applied proposal, and only through one function.
begin;
create extension if not exists pgtap with schema extensions;
select plan(16);

grant warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest, warden_owner;  -- test-only

set local role warden_owner;
insert into work.work_items (external_ref, title, owner, status, due_date) values ('r#1', 'Old', 'asha', 'blocked', '2026-12-31');
insert into staging.proposals (proposal_id, run_id, agent_role, payload) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000f1', 'agent_github_digest', '{"external_ref": "r#1", "title": "New", "status": "done", "owner": "ben"}'),
  ('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000f2', 'agent_github_digest', '{"external_ref": "r#2", "title": "Never approved"}');
insert into warden.runs (run_id, agent_name, trigger_event_id, status, started_at) values
  ('00000000-0000-0000-0000-0000000000f1', 'agent_github_digest', 'evt-rb-1', 'succeeded', now());
insert into warden.task_baselines (task_type, minutes, timed_by) values ('digest', 30, 'test');
set local role warden_approver;
select warden.grant_consent('00000000-0000-0000-0000-0000000000a1');
set local role warden_applier;
select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1');

select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'applier cannot roll back');
set local role warden_worker;
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'worker cannot roll back');
set local role warden_reader;
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'reader cannot roll back');
set local role agent_github_digest;
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, '42501', null, 'agent role cannot roll back');

set local role warden_approver;
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a2')$$, 'P0002', null, 'a proposal that was not applied cannot be rolled back');
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, '22023', null, 'refused while the change is still waiting to be sent');
select lives_ok($$select warden.record_ledger('00000000-0000-0000-0000-0000000000f1', 'digest', 5)$$, 'the run is recorded as accepted');

set local role warden_owner;
update warden.outbox set status = 'sent', response = '{"replaced": {"title": "Old on GitHub"}}';
update work.work_items set owner = 'carol' where external_ref = 'r#1';
set local role warden_approver;
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, '22023', null, 'refused when the item was changed by hand since');
set local role warden_owner;
update work.work_items set owner = 'ben' where external_ref = 'r#1';

set local role warden_approver;
select lives_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, 'approver rolls the change back');
select throws_ok($$select warden.rollback_proposal('00000000-0000-0000-0000-0000000000a1')$$, 'P0002', null, 'a change is rolled back once');
select throws_ok($$update work.work_items set title = 'x'$$, '42501', null, 'approver still cannot write work items');
select is((select accepted from warden.ledger), false, 'the ledger no longer credits the run');

set local role warden_owner;
select results_eq($$select title, status, owner, due_date from work.work_items where external_ref = 'r#1'$$, $$values ('Old', 'blocked', 'asha', '2026-12-31'::date)$$, 'every field is back');
select is((select actor_role = session_user and before ->> 'title' = 'New' and after ->> 'title' = 'Old' from warden.audit_log where action = 'rollback'), true, 'the rollback is audited');
select is((select payload from warden.outbox where status = 'pending'),
          '{"external_ref": "r#1", "title": "Old on GitHub", "seen": {"title": "New", "state": "closed", "assignee": "ben"}}'::jsonb, 'GitHub gets back what the sender replaced');
set local role warden_worker;
select is((select decision from warden.decided_runs() where run_id = '00000000-0000-0000-0000-0000000000f1'), 'approved', 'a rollback does not turn the decision into a rejection');
reset role;

select * from finish();
rollback;
