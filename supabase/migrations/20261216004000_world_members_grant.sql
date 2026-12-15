-- worker role (DATABASE_URL) writes world membership from bulk_import step=ids
grant select, insert, update on influm_worker.world_members to influm_worker;
create policy world_members_worker on influm_worker.world_members for all to influm_worker using (true) with check (true);
