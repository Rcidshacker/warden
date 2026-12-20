-- W1.2: the wall. S1, S3, S4 (static), S10, S11 from docs/02-security-governance.md.
-- S4 as a real login and S9 (pooler) need a password-based connection: done in W1.6.
-- Everything runs in one transaction and rolls back. Test-only grants never persist.
begin;
create extension if not exists pgtap with schema extensions;
select plan(25);

-- ---- S10: membership audit (run before any test-only grant) ----------------------------
-- Admin-option rows from the platform admin are ignored; only usable memberships count.
select results_eq(
  $$select format('%s', pg_get_userbyid(member)) collate "default", format('%s', pg_get_userbyid(roleid)) collate "default", inherit_option, set_option
      from pg_auth_members
     where not admin_option
       and (pg_get_userbyid(roleid) ~ '^(warden|agent)_' or pg_get_userbyid(member) ~ '^(warden|agent)_')
     order by 1, 2$$,
  $$values ('postgres'::text, 'warden_owner'::text, false, true),
           ('warden_worker'::text, 'agent_github_digest'::text, false, true)$$,
  'S10: only expected role memberships exist'
);
select is_empty(
  $$select rolname from pg_roles
     where rolname ~ '^(warden|agent)_' and (rolsuper or rolbypassrls or rolcreaterole or rolcreatedb)$$,
  'S10: no warden or agent role is superuser, bypassrls, createrole or createdb'
);

-- ---- S4 (static): the worker has no path to privileged roles ---------------------------
select is(pg_has_role('warden_worker', 'warden_owner',    'MEMBER'), false, 'S4: worker is not a member of warden_owner');
select is(pg_has_role('warden_worker', 'warden_applier',  'MEMBER'), false, 'S4: worker is not a member of warden_applier');
select is(pg_has_role('warden_worker', 'warden_approver', 'MEMBER'), false, 'S4: worker is not a member of warden_approver');
select is(pg_has_role('warden_worker', 'warden_reader',   'MEMBER'), false, 'S4: worker is not a member of warden_reader');
select is(pg_has_role('warden_worker', 'agent_github_digest', 'USAGE'), false, 'S4: worker does not inherit agent privileges');
select is(pg_has_role('warden_worker', 'agent_github_digest', 'SET'),   true,  'S4: worker may SET ROLE to its agent role');

-- ---- S11: RLS everywhere it must be -----------------------------------------------------
select is_empty(
  $$select n.nspname || '.' || c.relname
      from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where c.relkind in ('r', 'p')
       and n.nspname in ('public', 'graphql_public', 'warden', 'staging', 'work')
       and not c.relrowsecurity$$,
  'S11: every table in an exposed or Warden schema has RLS enabled'
);
select is_empty(
  $$select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
     where n.nspname = 'work' and c.relkind in ('r', 'p') and not c.relforcerowsecurity$$,
  'S11: every table in work has FORCE ROW LEVEL SECURITY'
);

-- ---- setup (as the migration user, who bypasses RLS) -------------------------------------
set local role warden_owner;
insert into work.work_items (id, external_ref, title, status) values ('00000000-0000-0000-0000-000000000001', 'seed', 'seed', 'open');
reset role;
grant agent_github_digest to postgres with set true, inherit false;  -- test-only
grant usage on schema extensions to agent_github_digest, warden_owner;  -- test-only: lets the role call pgTAP

-- ---- S1 + S3, layer 1: no schema access -------------------------------------------------
set local role agent_github_digest;
select throws_ok($$select * from work.work_items$$, '42501', null, 'S3/L1: agent cannot SELECT work_items');
select throws_ok($$update work.work_items set status = 'done'$$, '42501', null, 'S1/L1: agent cannot UPDATE status');
select throws_ok($$update work.work_items set owner = 'x'$$, '42501', null, 'S1/L1: agent cannot UPDATE owner');
select throws_ok($$update work.work_items set due_date = '2030-01-01'$$, '42501', null, 'S1/L1: agent cannot UPDATE due_date');
select throws_ok($$insert into work.work_items (title) values ('x')$$, '42501', null, 'S1/L1: agent cannot INSERT');
reset role;

-- ---- layer 2: schema access granted, table grants still absent --------------------------
set local role warden_owner;
grant usage on schema work to agent_github_digest;  -- test-only
reset role;
set local role agent_github_digest;
select throws_ok($$select * from work.work_items$$, '42501', null, 'S3/L2: agent cannot SELECT (table grant)');
select throws_ok($$update work.work_items set status = 'done'$$, '42501', null, 'S1/L2: agent cannot UPDATE status (table grant)');
select throws_ok($$update work.work_items set owner = 'x'$$, '42501', null, 'S1/L2: agent cannot UPDATE owner (table grant)');
select throws_ok($$update work.work_items set due_date = '2030-01-01'$$, '42501', null, 'S1/L2: agent cannot UPDATE due_date (table grant)');
select throws_ok($$insert into work.work_items (title) values ('x')$$, '42501', null, 'S1/L2: agent cannot INSERT (table grant)');
reset role;
set local role warden_owner;
select results_eq(
  $$select status, owner, due_date::text from work.work_items where id = '00000000-0000-0000-0000-000000000001'$$,
  $$values ('open'::text, null::text, null::text)$$,
  'S1/S3: seed row unchanged after denied writes'
);
reset role;

-- ---- layer 3: simulate a bad over-grant; FORCE RLS must still deny ----------------------
set local role warden_owner;
grant select, insert, update on work.work_items to agent_github_digest;  -- test-only misconfiguration
reset role;
set local role agent_github_digest;
select is_empty($$select * from work.work_items$$, 'S3/L3: over-granted agent still sees no rows (RLS)');
select is_empty($$update work.work_items set status = 'done' returning 1$$, 'S1/L3: over-granted agent updates zero rows (RLS)');
select throws_ok($$insert into work.work_items (title) values ('x')$$, '42501', null, 'S1/L3: over-granted agent INSERT violates RLS');
reset role;
set local role warden_owner;
select results_eq(
  $$select status, owner, due_date::text from work.work_items where id = '00000000-0000-0000-0000-000000000001'$$,
  $$values ('open'::text, null::text, null::text)$$,
  'S1/S3: seed row still unchanged after RLS-filtered writes'
);
reset role;

select * from finish();
rollback;
