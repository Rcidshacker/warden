-- W1.1 "the wall": schemas, roles, default-privilege revokes, work.work_items with FORCE RLS.
-- Design: docs/02-security-governance.md. No passwords here: set LOGIN passwords out of band.
-- Role syntax needs Postgres 16+ (WITH INHERIT / SET on grants). warden-dev runs 17.12.

-- 1. Owner role. NOLOGIN: nobody logs in as it. It owns every Warden object.
create role warden_owner nologin nosuperuser nocreatedb nocreaterole noinherit nobypassrls;
-- The migration runner needs SET to create objects as the owner.
grant warden_owner to current_user with set true, inherit false;

-- 2. Agent roles: one per agent, NOLOGIN, NOINHERIT. Zero grants on work.* or consents.
create role agent_github_digest nologin nosuperuser nocreatedb nocreaterole noinherit nobypassrls;

-- 3. Login roles. LOGIN but no password: unusable until a password is set outside git.
create role warden_worker   login nosuperuser nocreatedb nocreaterole noinherit nobypassrls;
create role warden_applier  login nosuperuser nocreatedb nocreaterole noinherit nobypassrls;
create role warden_approver login nosuperuser nocreatedb nocreaterole noinherit nobypassrls;
create role warden_reader   login nosuperuser nocreatedb nocreaterole noinherit nobypassrls;

-- The worker may SET ROLE to an agent role but never inherits its privileges.
-- It is deliberately NOT a member of warden_applier, warden_approver or warden_owner.
grant agent_github_digest to warden_worker with inherit false, set true;

-- 4. Schemas, owned by warden_owner. None is in the Data API exposed list (config: api.schemas).
create schema warden  authorization warden_owner;
create schema staging authorization warden_owner;
create schema work    authorization warden_owner;

-- 5. Nothing is reachable by default: strip every Data API role and PUBLIC from the new schemas.
do $$
declare r text;
begin
  foreach r in array array['anon', 'authenticated', 'service_role'] loop
    if exists (select 1 from pg_roles where rolname = r) then
      execute format('revoke all on schema warden, staging, work from %I', r);
    end if;
  end loop;
end $$;
revoke all on schema warden, staging, work from public;

-- 6. Everything below runs as warden_owner (default privileges are per creating role).
set role warden_owner;

-- Default privileges: future objects created by warden_owner start with no grants
-- (functions otherwise get EXECUTE for PUBLIC by default).
alter default privileges in schema warden, staging, work revoke all on tables    from public;
alter default privileges in schema warden, staging, work revoke all on sequences from public;
alter default privileges in schema warden, staging, work revoke all on functions from public;
alter default privileges revoke execute on functions from public;

-- 7. Canonical work table. Commitment columns: status, owner, due_date.

create table work.work_items (
  id           uuid primary key default gen_random_uuid(),
  external_ref text unique,
  title        text not null,
  status       text not null default 'open'
               check (status in ('open', 'in_progress', 'blocked', 'done', 'cancelled')),
  owner        text,
  due_date     date,
  created_at   timestamptz not null default now()
);

alter table work.work_items enable row level security;
alter table work.work_items force row level security;

-- Only the owner role (the definer apply function in W1.3) passes policy.
-- No policy exists for any agent, worker, applier, approver or reader role: deny by default.
create policy work_items_owner_all on work.work_items
  for all to warden_owner
  using (true) with check (true);

reset role;
