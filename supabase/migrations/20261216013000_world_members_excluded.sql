-- 2026-12-16 (user decision): politicians/statespeople are hidden from the WORLD chart.
-- Rows stay in world_members (excluded=true) so world-only accounts remain hidden from the Korean chart too.
alter table influm_worker.world_members add column if not exists excluded boolean not null default false;
update influm_worker.world_members set excluded=true where platform='instagram' and key='narendramodi';
create or replace function public.influm_world_rows()
returns jsonb language sql stable security definer set search_path = pg_catalog as $$
  with prof as (
    select distinct on (platform, h) platform, h, display_name, nullif(followers_count,0) f,
           case when nullif(followers_count,0) is not null then collected_at::date end d
    from (select x.*, case when x.platform='youtube' then x.platform_user_id else lower(ltrim(x.username,'@')) end h
          from influm_worker.profiles_v31 x where x.platform in ('youtube','instagram','tiktok')) y
    where h is not null
    order by platform, h, followers_count desc nulls last)
  select coalesce(jsonb_agg(jsonb_build_array(m.platform, m.key, coalesce(m.name, p.display_name), p.f, p.d, m.fame)
         order by m.platform, p.f desc nulls last, m.fame desc nulls last, m.key),'[]'::jsonb)
  from influm_worker.world_members m left join prof p on p.platform=m.platform and p.h=m.key
  where not m.excluded;
$$;
grant execute on function public.influm_world_rows() to anon, authenticated, service_role;
