-- W2.3c: 30-day retention. Only warden.purge_old_logs() deletes, and only runs older than 30 days.
-- Everything runs in one transaction and rolls back.
begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

grant warden_worker, agent_github_digest, warden_reader, warden_applier to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_owner, warden_worker, agent_github_digest, warden_reader, warden_applier;  -- test-only: lets the roles call pgTAP

-- Seed as the owner: one run 31 days old and one 29 days old, each with a step, an llm call and a tool call.
set local role warden_owner;
insert into warden.runs (run_id, agent_name, trigger_event_id, status, started_at) values
  ('00000000-0000-0000-0000-0000000000b1', 'a', 'old', 'succeeded', now() - interval '31 days'),
  ('00000000-0000-0000-0000-0000000000b2', 'a', 'new', 'succeeded', now() - interval '29 days');
insert into warden.steps (run_id, step_no, kind) values
  ('00000000-0000-0000-0000-0000000000b1', 1, 'llm'), ('00000000-0000-0000-0000-0000000000b1', 2, 'tool'),
  ('00000000-0000-0000-0000-0000000000b2', 1, 'llm');
insert into warden.llm_calls (run_id, step_no, model, input_tokens, output_tokens, prompt_redacted, response_redacted, raw_sha256) values
  ('00000000-0000-0000-0000-0000000000b1', 1, 'm', 1, 1, '[]', '{}', 'x'),
  ('00000000-0000-0000-0000-0000000000b2', 1, 'm', 1, 1, '[]', '{}', 'x');
insert into warden.tool_calls (run_id, step_no, tool_name, args_redacted) values ('00000000-0000-0000-0000-0000000000b1', 2, 't', '{}');
reset role;

-- The worker still cannot delete directly.
set local role warden_worker;
select throws_ok($$delete from warden.runs$$, '42501', null, 'worker cannot DELETE runs directly');

-- But it can call the purge function, which removes only the old run.
select is(warden.purge_old_logs(), 1::bigint, 'purge_old_logs deletes exactly the one run older than 30 days');
select is((select count(*)::int from warden.runs where trigger_event_id = 'old'), 0, 'old run is gone');
select is((select count(*)::int from warden.runs where trigger_event_id = 'new'), 1, 'run inside the window is kept');
reset role;

set local role warden_owner;
select is((select count(*)::int from warden.steps where run_id = '00000000-0000-0000-0000-0000000000b1'), 0, 'old run steps are gone with it');
select is((select count(*)::int from warden.llm_calls where run_id = '00000000-0000-0000-0000-0000000000b1')
        + (select count(*)::int from warden.tool_calls where run_id = '00000000-0000-0000-0000-0000000000b1'), 0, 'old llm_calls and tool_calls are gone');
select is((select count(*)::int from warden.steps where run_id = '00000000-0000-0000-0000-0000000000b2'), 1, 'kept run keeps its steps');
select is((select (after ->> 'runs_deleted')::int from warden.audit_log where action = 'purge_old_logs' order by audit_id desc limit 1), 1, 'purge is audited with the count');
reset role;

-- Nobody else may call it.
set local role agent_github_digest;
select throws_ok($$select warden.purge_old_logs()$$, '42501', null, 'agent role cannot call purge_old_logs');
reset role;
set local role warden_reader;
select throws_ok($$select warden.purge_old_logs()$$, '42501', null, 'reader cannot call purge_old_logs');
reset role;

select * from finish();
rollback;
