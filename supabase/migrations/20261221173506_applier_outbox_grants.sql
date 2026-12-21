-- W2.6: the outbox dispatcher runs in the apply service (docs/01), so warden_applier needs to read the outbox
-- and record the result of each send. Column-level UPDATE: it can never change what is sent or for which proposal.
-- Nobody else (worker, agents, approver, reader) gets any grant on the outbox.

set role warden_owner;

create policy outbox_applier_select on warden.outbox for select to warden_applier using (true);
create policy outbox_applier_update on warden.outbox for update to warden_applier using (status = 'pending') with check (true);

grant select on warden.outbox to warden_applier;
grant update (status, attempts, sent_at, response) on warden.outbox to warden_applier;

reset role;
