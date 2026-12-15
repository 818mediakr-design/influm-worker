-- English world pages (/en/world): English display names from Wikidata en labels.
alter table influm_worker.world_members add column if not exists name_en text;
update influm_worker.world_members set name_en = name where source='wikipedia_list' and name_en is null;
create or replace function public.influm_world_rows()
returns jsonb language sql stable security definer set search_path = pg_catalog as $$
  with prof as (
    select distinct on (platform, h) platform, h, display_name, nullif(followers_count,0) f,
           case when nullif(followers_count,0) is not null then collected_at::date end d
    from (select x.*, case when x.platform='youtube' then x.platform_user_id else lower(ltrim(x.username,'@')) end h
          from influm_worker.profiles_v31 x where x.platform in ('youtube','instagram','tiktok')) y
    where h is not null
    order by platform, h, followers_count desc nulls last),
  ranked as (
    select m.platform, m.key, coalesce(m.name, p.display_name) n, p.f, p.d, m.fame, coalesce(m.name_en, p.display_name) ne,
           row_number() over (partition by m.platform order by p.f desc nulls last, m.fame desc nulls last, m.key) r
    from influm_worker.world_members m left join prof p on p.platform=m.platform and p.h=m.key
    where not m.excluded)
  select coalesce(jsonb_agg(jsonb_build_array(platform, key, n, f, d, fame, ne) order by platform, r),'[]'::jsonb)
  from ranked where r <= 10000;
$$;
grant execute on function public.influm_world_rows() to anon, authenticated, service_role;
