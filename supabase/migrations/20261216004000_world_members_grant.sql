-- worker role (DATABASE_URL) writes world membership from bulk_import step=ids
grant select, insert, update on influm_worker.world_members to influm_worker;
