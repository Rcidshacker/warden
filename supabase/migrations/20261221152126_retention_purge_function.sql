-- W2.3c: 30-day retention for the run log (docs/01), without pg_cron (D04).
-- The worker has no DELETE grant, so the log stays append-only. This definer function is the only delete path:
-- the 30 days is fixed inside it (no parameter), and children go with the run through ON DELETE CASCADE.
-- The worker process calls it on a schedule (wired in W2.6 or W4.4).

set role warden_owner;

create function warden.purge_old_logs()
returns bigint
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_deleted bigint;
begin
  delete from warden.runs where started_at < now() - interval '30 days';
  get diagnostics v_deleted = row_count;
  insert into warden.audit_log (actor_role, action, after)
       values (session_user::text, 'purge_old_logs', jsonb_build_object('runs_deleted', v_deleted));
  return v_deleted;
end $$;

revoke all on function warden.purge_old_logs() from public;
grant execute on function warden.purge_old_logs() to warden_worker;

reset role;
