-- W2.6: only the applier touches the outbox, and only to read it and record send results.
begin;
create extension if not exists pgtap with schema extensions;
select plan(9);

grant warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest, warden_owner;  -- test-only: lets the roles call pgTAP

set local role warden_owner;
insert into staging.proposals (proposal_id, agent_role, payload) values ('00000000-0000-0000-0000-0000000000b1', 'agent_github_digest', '{}');
insert into warden.outbox (outbox_id, proposal_id, target, payload) values ('00000000-0000-0000-0000-0000000000c1', '00000000-0000-0000-0000-0000000000b1', 'work_item_upsert', '{"a": 1}');
reset role;

set local role warden_applier;
select is((select count(*)::int from warden.outbox), 1, 'applier can SELECT the outbox');
select lives_ok($$update warden.outbox set status = 'sent', attempts = attempts + 1, sent_at = now(), response = '{"ok": true}' where outbox_id = '00000000-0000-0000-0000-0000000000c1'$$, 'applier can record a send result');
select throws_ok($$update warden.outbox set payload = '{"a": 2}'$$, '42501', null, 'applier cannot change the payload');
select throws_ok($$update warden.outbox set proposal_id = gen_random_uuid()$$, '42501', null, 'applier cannot change the proposal');
select throws_ok($$delete from warden.outbox$$, '42501', null, 'applier cannot DELETE');
select throws_ok($$insert into warden.outbox (proposal_id, target, payload) values ('00000000-0000-0000-0000-0000000000b1', 'x', '{}')$$, '42501', null, 'applier cannot INSERT directly');
reset role;

set local role warden_worker;
select throws_ok($$select * from warden.outbox$$, '42501', null, 'worker cannot SELECT the outbox');
reset role;
set local role warden_approver;
select throws_ok($$select * from warden.outbox$$, '42501', null, 'approver cannot SELECT the outbox');
reset role;
set local role agent_github_digest;
select throws_ok($$update warden.outbox set status = 'sent'$$, '42501', null, 'agent role cannot UPDATE the outbox');
reset role;

select * from finish();
rollback;
