-- read-only inspection: always raises, so it is never recorded as applied (removed in the next commit)
do $$ declare d text; begin
select string_agg(p.oid::regprocedure::text || ' secdef=' || p.prosecdef || ' :: ' || left(regexp_replace(pg_get_functiondef(p.oid), '\s+', ' ', 'g'), 1200), ' ##### ')
into d from pg_proc p join pg_namespace n on n.oid=p.pronamespace
where p.proname in ('influm_admin_store') ;
raise exception 'INSPECT % || GRANTS %', d,
 (select string_agg(grantee||':'||privilege_type, ',') from information_schema.routine_privileges where routine_name='influm_admin_store');
end $$;
