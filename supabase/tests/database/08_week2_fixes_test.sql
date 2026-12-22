-- Week 2 review fixes: requeue and preview are the only new doors, each open to one login.
begin;
create extension if not exists pgtap with schema extensions;
select plan(10);

grant warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to warden_worker, warden_applier, warden_approver, warden_reader, agent_github_digest, warden_owner;  -- test-only

set local role warden_owner;
insert into work.work_items (external_ref, title, owner) values ('t#1', 'Old', 'asha');
insert into staging.proposals (proposal_id, agent_role, payload) values ('00000000-0000-0000-0000-0000000000f1', 'agent_github_digest', '{"external_ref": "t#1", "title": "New"}');
insert into warden.outbox (outbox_id, proposal_id, target, payload, status, attempts) values
  ('00000000-0000-0000-0000-0000000000f2', '00000000-0000-0000-0000-0000000000f1', 'work_item_upsert', '{}', 'failed', 5),
  ('00000000-0000-0000-0000-0000000000f3', '00000000-0000-0000-0000-0000000000f1', 'work_item_upsert', '{}', 'sent', 1);
reset role;

set local role warden_applier;
select lives_ok($$select warden.requeue_outbox('00000000-0000-0000-0000-0000000000f2')$$, 'applier can requeue a failed row');
select is((select status || attempts from warden.outbox where outbox_id = '00000000-0000-0000-0000-0000000000f2'), 'pending0', 'requeued row is pending with no attempts');
select throws_ok($$select warden.requeue_outbox('00000000-0000-0000-0000-0000000000f3')$$, 'P0002', null, 'a sent row cannot be requeued');
select throws_ok($$select * from warden.proposal_preview('00000000-0000-0000-0000-0000000000f1')$$, '42501', null, 'applier cannot preview');
reset role;

set local role warden_approver;
select is((select current_item ->> 'owner' from warden.proposal_preview('00000000-0000-0000-0000-0000000000f1')), 'asha', 'approver sees the current item beside the proposal');
select throws_ok($$select * from work.work_items$$, '42501', null, 'approver still cannot read work_items directly');
select throws_ok($$select warden.requeue_outbox('00000000-0000-0000-0000-0000000000f2')$$, '42501', null, 'approver cannot requeue');
reset role;

set local role warden_worker;
select throws_ok($$select * from warden.proposal_preview('00000000-0000-0000-0000-0000000000f1')$$, '42501', null, 'worker cannot preview');
select throws_ok($$select warden.requeue_outbox('00000000-0000-0000-0000-0000000000f2')$$, '42501', null, 'worker cannot requeue');
reset role;

set local role agent_github_digest;
select throws_ok($$select * from warden.proposal_preview('00000000-0000-0000-0000-0000000000f1')$$, '42501', null, 'agent role cannot preview');
reset role;

select * from finish();
rollback;
