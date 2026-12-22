-- Week 4: who may do what with notifications, the ledger, the MCP views, the apply feed and the DBOS schema.
begin;
create extension if not exists pgtap with schema extensions;
select plan(46);

grant warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest, warden_owner;  -- test-only

set local role warden_owner;
insert into warden.people (person_id, name, iana_timezone) values ('00000000-0000-0000-0000-0000000000e1', 'Test Person', 'Asia/Kolkata');
insert into warden.runs (run_id, agent_name, trigger_event_id, status) values
  ('00000000-0000-0000-0000-0000000000f1', 'agent_github_digest', 'evt-w4-1', 'succeeded'),
  ('00000000-0000-0000-0000-0000000000f2', 'agent_github_digest', 'evt-w4-2', 'succeeded');
insert into staging.proposals (proposal_id, run_id, agent_role, payload) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-0000000000f1', 'agent_github_digest', '{"external_ref": "r#1", "title": "T"}'),
  ('00000000-0000-0000-0000-0000000000a2', '00000000-0000-0000-0000-0000000000f2', 'agent_github_digest', '{"external_ref": "r#2", "title": "U"}');
select throws_ok($$insert into warden.people (name, iana_timezone) values ('Bad', 'Mars/Base')$$, '22023', null, 'an unknown time zone is refused');
reset role;

-- ---- notifications: only through warden.notify
set local role warden_worker;
select lives_ok($$select * from warden.notify('00000000-0000-0000-0000-0000000000e1', 'github-digest', 'digest', 'hello', 'k1')$$, 'worker can notify');
select is((select count(*)::int from warden.notify('00000000-0000-0000-0000-0000000000e1', 'github-digest', 'digest', 'hello', 'k1')), 1, 'the same event returns the first decision');
select throws_ok($$select * from warden.notify('00000000-0000-0000-0000-0000000000e1', 'a', 'incident', 't', 'k2')$$, '23514', null, 'an incident without a reason is refused');
select throws_ok($$select * from warden.notify('00000000-0000-0000-0000-0000000000e1', 'a', 'incident', 't', 'k2', '   ')$$, '23514', null, 'a blank reason is not a reason');
select throws_ok($$select * from warden.notify('00000000-0000-0000-0000-0000000000e1', 'a', 'urgent', 't', 'k3')$$, '22023', null, 'an unknown kind is refused');
select throws_ok($$select * from warden.decide_notification('00000000-0000-0000-0000-0000000000e1', 'a', 'digest', 't', 'k4', null, now())$$, '42501', null, 'worker cannot choose the clock');
select throws_ok($$insert into warden.notifications (person_id, agent_name, kind, title, dedupe_key, cost_tokens, local_day) values ('00000000-0000-0000-0000-0000000000e1', 'a', 'digest', 't', 'k5', 0, current_date)$$, '42501', null, 'worker cannot insert a notification directly');
select throws_ok($$select * from warden.notifications$$, '42501', null, 'worker cannot read notifications directly');
select throws_ok($$update warden.people set daily_budget = 20$$, '42501', null, 'worker cannot raise a budget');
select lives_ok($$select * from warden.take_digest('00000000-0000-0000-0000-0000000000e1')$$, 'worker can take a digest');
reset role;
set local role warden_owner;
select is((select count(*)::int from warden.notifications where dedupe_key = 'k1'), 1, 'the same event twice is one row');
reset role;
set local role agent_github_digest;
select throws_ok($$select * from warden.notify('00000000-0000-0000-0000-0000000000e1', 'a', 'digest', 't', 'k6')$$, '42501', null, 'an agent role cannot notify');
select throws_ok($$select * from warden.people$$, '42501', null, 'an agent role cannot read people');
reset role;

-- quiet hours that cover the whole day hold a due digest back; without them it is handed over
set local role warden_owner;
update warden.notifications set deferred_to = now() - interval '1 minute', sent_at = null where dedupe_key = 'k1';
update warden.people set quiet_start = '00:00', quiet_end = '24:00';
reset role;
set local role warden_worker;
select is((select count(*)::int from warden.take_digest('00000000-0000-0000-0000-0000000000e1')), 0, 'no digest in quiet hours');
reset role;
set local role warden_owner;
update warden.people set quiet_end = '00:00';
reset role;
set local role warden_worker;
select is((select count(*)::int from warden.take_digest('00000000-0000-0000-0000-0000000000e1')), 1, 'a due digest is handed over outside quiet hours');
reset role;

-- ---- apply feed: ids of approved proposals, for the applier only
set local role warden_applier;
select is((select count(*)::int from warden.approved_proposals()), 0, 'a pending proposal is not in the apply feed');
reset role;
set local role warden_approver;
select lives_ok($$select warden.grant_consent('00000000-0000-0000-0000-0000000000a1')$$, 'approver grants consent');
select throws_ok($$select * from warden.approved_proposals()$$, '42501', null, 'approver cannot read the apply feed');
reset role;
set local role warden_worker;
select throws_ok($$select * from warden.approved_proposals()$$, '42501', null, 'worker cannot read the apply feed');
reset role;
set local role warden_applier;
select results_eq($$select proposal_id from warden.approved_proposals()$$, $$values ('00000000-0000-0000-0000-0000000000a1'::uuid)$$, 'an approved proposal is in the apply feed');
select lives_ok($$select warden.apply_proposal('00000000-0000-0000-0000-0000000000a1')$$, 'applier applies it');
select is((select count(*)::int from warden.approved_proposals()), 0, 'an applied proposal leaves the feed');
reset role;

-- ---- ledger: typed in by a person, netted by the database
set local role warden_approver;
select lives_ok($$insert into warden.task_baselines (task_type, minutes, timed_by) values ('digest', 30, 'test')$$, 'approver can record a timed run');
select throws_ok($$insert into warden.task_baselines (task_type, minutes, timed_by, at) values ('digest', 30, 'test', '2020-01-01')$$, '42501', null, 'a baseline cannot be back-dated');
select throws_ok($$update warden.task_baselines set minutes = 300$$, '42501', null, 'a baseline cannot be changed');
select throws_ok($$delete from warden.task_baselines$$, '42501', null, 'a baseline cannot be deleted');
select throws_ok($$select warden.record_ledger('00000000-0000-0000-0000-0000000000f2', 'digest', 5)$$, '22023', null, 'a run with a pending proposal cannot be recorded');
select throws_ok($$select warden.record_ledger('00000000-0000-0000-0000-0000000000ff', 'digest', 5)$$, 'P0002', null, 'an unknown run cannot be recorded');
select lives_ok($$select warden.record_ledger('00000000-0000-0000-0000-0000000000f1', 'digest', 5)$$, 'a reviewed run can be recorded');
select results_eq($$select accepted, baseline_n, baseline_mid from warden.ledger$$, $$values (true, 0, null::numeric)$$, 'a baseline timed after the run started does not count');
select throws_ok($$select warden.record_ledger('00000000-0000-0000-0000-0000000000f1', 'digest', 5)$$, '23505', null, 'a run is recorded once');
select throws_ok($$insert into warden.ledger (run_id, agent_name, task_type, accepted, baseline_n, review_minutes, rework_minutes, recorded_by) values (gen_random_uuid(), 'a', 'digest', true, 5, 0, 0, 'x')$$, '42501', null, 'approver cannot write the ledger directly');
reset role;
set local role warden_worker;
select throws_ok($$select warden.record_ledger('00000000-0000-0000-0000-0000000000f1', 'digest', 0)$$, '42501', null, 'worker cannot write the ledger');
select throws_ok($$insert into warden.task_baselines (task_type, minutes, timed_by) values ('digest', 300, 'x')$$, '42501', null, 'worker cannot write a baseline');
reset role;

-- ---- MCP: five views, no table, no write
set local role warden_reader;
select is((select count(*)::int from warden.mcp_runs where run_id = '00000000-0000-0000-0000-0000000000f1'), 1, 'reader sees runs through the view');
select is((select current_item ->> 'title' from warden.mcp_proposal_diffs where proposal_id = '00000000-0000-0000-0000-0000000000a1'), 'T', 'reader sees a proposal diff');
select lives_ok($$select * from warden.mcp_agents, warden.mcp_run_steps, warden.mcp_cost_summary$$, 'reader can read the other views');
select throws_ok($$select * from warden.runs$$, '42501', null, 'reader cannot read the runs table');
select throws_ok($$select * from warden.llm_calls$$, '42501', null, 'reader cannot read prompts and replies');
select throws_ok($$update warden.mcp_runs set status = 'failed'$$, '42501', null, 'reader cannot write through a view');
select throws_ok($$insert into warden.mcp_agents (name) values ('x')$$, '42501', null, 'reader cannot insert through a view');
select throws_ok($$select * from warden.notify('00000000-0000-0000-0000-0000000000e1', 'a', 'digest', 't', 'k7')$$, '42501', null, 'reader cannot call a writing function');
reset role;
select is((select count(*)::int from information_schema.role_table_grants where grantee = 'warden_reader' and (privilege_type <> 'SELECT' or table_name not like 'mcp\_%')), 0, 'reader holds SELECT on the MCP views and nothing else');

-- ---- DBOS schema: the worker only
select ok(has_schema_privilege('warden_worker', 'warden_dbos', 'CREATE'), 'worker can create the DBOS tables');
select is((select count(*)::int from unnest(array['warden_applier', 'warden_approver', 'warden_reader', 'agent_github_digest', 'anon', 'authenticated']) r where has_schema_privilege(r, 'warden_dbos', 'USAGE')), 0, 'nobody else can use the DBOS schema');

select * from finish();
rollback;
