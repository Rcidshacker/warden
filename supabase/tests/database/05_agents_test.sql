-- W2.4: warden.agents is readable by the worker and writable only through the owner path.
begin;
create extension if not exists pgtap with schema extensions;
select plan(8);

grant warden_worker, agent_github_digest, warden_reader to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, agent_github_digest, warden_reader, warden_owner;  -- test-only: lets the roles call pgTAP

set local role warden_owner;
select lives_ok(
  $$insert into warden.agents (name, version, owner, tier, control_class, tool_grant, gate, cost_cap_usd, time_cap_s, model_policy, checklist, manifest_sha256, skill_path)
    values ('demo', 1, 'ruchit', 'T1', 'workflow', '[]', 'auto_undo', 0.5, 600, '{}', '{}', 'h', 'skills/demo')$$,
  'owner can INSERT an agent');
select throws_ok(
  $$insert into warden.agents (name, version, owner, tier, control_class, tool_grant, gate, cost_cap_usd, time_cap_s, model_policy, checklist, manifest_sha256, skill_path)
    values ('t2-open', 1, 'ruchit', 'T2', 'workflow', '[]', 'none', 0.5, 600, '{}', '{}', 'h', 'skills/t2-open')$$,
  '23514', null, 'T2 with gate none is rejected by the table');
reset role;

set local role warden_worker;
select is((select count(*)::int from warden.agents), 1, 'worker can SELECT agents');
select throws_ok($$update warden.agents set tier = 'T3'$$, '42501', null, 'worker cannot UPDATE agents (no self-promotion)');
select throws_ok($$delete from warden.agents$$, '42501', null, 'worker cannot DELETE agents');
select throws_ok($$insert into warden.agents (name, version, owner, tier, control_class, tool_grant, gate, cost_cap_usd, time_cap_s, model_policy, checklist, manifest_sha256, skill_path)
    values ('x', 1, 'x', 'T0', 'workflow', '[]', 'none', 1, 1, '{}', '{}', 'h', 'skills/x')$$, '42501', null, 'worker cannot INSERT agents');
reset role;

set local role agent_github_digest;
select throws_ok($$select * from warden.agents$$, '42501', null, 'agent role cannot SELECT agents');
reset role;
set local role warden_reader;
select throws_ok($$select * from warden.agents$$, '42501', null, 'reader cannot SELECT agents yet (views come in W4.2)');
reset role;

select * from finish();
rollback;
