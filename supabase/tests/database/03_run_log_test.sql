-- W2.3: run-log tables are append-only for the worker and closed to everyone else.
-- Everything runs in one transaction and rolls back. Test-only grants never persist.
begin;
create extension if not exists pgtap with schema extensions;
select plan(13);

grant warden_worker, agent_github_digest, warden_reader, warden_applier to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, agent_github_digest, warden_reader, warden_approver, warden_applier;  -- test-only: lets the roles call pgTAP

-- Worker can write a run and read it back.
set local role warden_worker;
select lives_ok(
  $$insert into warden.runs (run_id, agent_name, trigger_event_id, status) values ('00000000-0000-0000-0000-0000000000a1', 'agent_github_digest', 'evt-1', 'succeeded')$$,
  'worker can INSERT a run');
select lives_ok(
  $$insert into warden.steps (run_id, step_no, kind) values ('00000000-0000-0000-0000-0000000000a1', 1, 'llm')$$,
  'worker can INSERT a step');
select is((select count(*)::int from warden.runs where run_id = '00000000-0000-0000-0000-0000000000a1'), 1, 'worker can SELECT its run');

-- Append-only: no UPDATE, no DELETE.
select throws_ok($$update warden.runs set status = 'failed'$$, '42501', null, 'worker cannot UPDATE runs');
select throws_ok($$delete from warden.steps$$, '42501', null, 'worker cannot DELETE steps');
select throws_ok($$insert into warden.price_table (model, effective_date, input, output) values ('m', '2026-01-01', 1, 1)$$, '42501', null, 'worker cannot write price_table');
select throws_ok(
  $$insert into warden.runs (agent_name, trigger_event_id, status) values ('a', 'evt-2', 'bogus')$$,
  '23514', null, 'status check constraint rejects an unknown status');
select throws_ok(
  $$insert into warden.runs (agent_name, trigger_event_id, status) values ('a', 'evt-1', 'succeeded')$$,
  '23505', null, 'same trigger_event_id twice is rejected');
reset role;

-- Nobody else gets in: agent role, reader, approver, applier.
set local role agent_github_digest;
select throws_ok($$select * from warden.runs$$, '42501', null, 'agent role cannot SELECT runs');
select throws_ok($$insert into warden.runs (agent_name, trigger_event_id, status) values ('a', 'evt-3', 'succeeded')$$, '42501', null, 'agent role cannot INSERT runs');
reset role;
set local role warden_reader;
select throws_ok($$select * from warden.llm_calls$$, '42501', null, 'reader cannot SELECT llm_calls');
reset role;
set local role warden_applier;
select throws_ok($$select * from warden.tool_calls$$, '42501', null, 'applier cannot SELECT tool_calls');
reset role;

-- Every new table has FORCE RLS.
select is_empty(
  $$select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname = 'warden' and c.relkind in ('r', 'p') and not c.relforcerowsecurity$$,
  'every table in warden has FORCE ROW LEVEL SECURITY');

select * from finish();
rollback;
