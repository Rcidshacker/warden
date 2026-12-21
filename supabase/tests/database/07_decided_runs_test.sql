-- W2.7: warden.decided_runs() tells the worker which runs are decided, and nothing else.
begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

grant warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest, warden_owner;  -- test-only

set local role warden_owner;
insert into staging.proposals (proposal_id, run_id, agent_role, payload, status) values
  ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000e1', 'agent_github_digest', '{}', 'approved'),  -- run e1: decided, approved
  ('00000000-0000-0000-0000-0000000000d2', '00000000-0000-0000-0000-0000000000e2', 'agent_github_digest', '{}', 'rejected'),  -- run e2: decided, rejected
  ('00000000-0000-0000-0000-0000000000d3', '00000000-0000-0000-0000-0000000000e3', 'agent_github_digest', '{}', 'approved'),  -- run e3: one approved, one pending: open
  ('00000000-0000-0000-0000-0000000000d4', '00000000-0000-0000-0000-0000000000e3', 'agent_github_digest', '{}', 'pending'),
  ('00000000-0000-0000-0000-0000000000d5', '00000000-0000-0000-0000-0000000000e4', 'agent_github_digest', '{}', 'applied'),   -- run e4: applied counts as approved
  ('00000000-0000-0000-0000-0000000000d6', null,                                   'agent_github_digest', '{}', 'approved');  -- no run: never returned
insert into staging.proposals (proposal_id, run_id, agent_role, payload, status, created_at) values
  ('00000000-0000-0000-0000-0000000000d7', '00000000-0000-0000-0000-0000000000e5', 'agent_github_digest', '{}', 'approved', now() - interval '9 days');  -- too old
reset role;

set local role warden_worker;
select is((select decision from warden.decided_runs() where run_id = '00000000-0000-0000-0000-0000000000e1'), 'approved', 'approved run is reported approved');
select is((select decision from warden.decided_runs() where run_id = '00000000-0000-0000-0000-0000000000e2'), 'rejected', 'rejected run is reported rejected');
select is((select count(*)::int from warden.decided_runs() where run_id = '00000000-0000-0000-0000-0000000000e3'), 0, 'a run with a pending proposal is not decided yet');
select is((select decision from warden.decided_runs() where run_id = '00000000-0000-0000-0000-0000000000e4'), 'approved', 'applied counts as approved');
select is((select count(*)::int from warden.decided_runs()), 3, 'no null-run row and nothing older than 8 days');
select throws_ok($$select * from staging.proposals$$, '42501', null, 'the worker still cannot read staging directly');
reset role;

set local role warden_approver;
select throws_ok($$select * from warden.decided_runs()$$, '42501', null, 'approver cannot call decided_runs');
reset role;
set local role agent_github_digest;
select throws_ok($$select * from warden.decided_runs()$$, '42501', null, 'agent role cannot call decided_runs');
reset role;
set local role warden_applier;
select throws_ok($$select * from warden.decided_runs()$$, '42501', null, 'applier cannot call decided_runs');
reset role;

select * from finish();
rollback;
