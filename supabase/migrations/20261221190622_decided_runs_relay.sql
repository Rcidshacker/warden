-- W2.7: lets the worker learn which runs a human has finished deciding, without any read on staging.
-- It returns only (run_id, decision), never payloads. A run is decided when none of its proposals is pending:
-- 'approved' if at least one proposal was approved (or already applied), otherwise 'rejected'.
-- Only the last 8 days are considered (proposals cannot be approved after 7 days, D31), so the poll stays small.

set role warden_owner;

create function warden.decided_runs()
returns table (run_id uuid, decision text)
language sql
stable
security definer
set search_path = ''
as $$
  select p.run_id,
         case when bool_or(p.status in ('approved', 'applied')) then 'approved' else 'rejected' end
    from staging.proposals p
   where p.run_id is not null
     and p.created_at > now() - interval '8 days'
   group by p.run_id
  having bool_and(p.status <> 'pending')
$$;

revoke all on function warden.decided_runs() from public;
grant execute on function warden.decided_runs() to warden_worker;
grant usage on schema warden to warden_worker;

reset role;
