-- 2026-12-16 speed fix: public ranking RPCs read a snapshot refreshed twice a day by pg_cron (03:10 / 15:10 KST, user decision).
-- influm_world_rows took ~3.3 s (over the anon 3 s statement timeout → 500 / site timeouts).
create table if not exists influm_worker.rpc_cache (name text primary key, payload jsonb not null, refreshed_at timestamptz not null default now());
alter table influm_worker.rpc_cache enable row level security;

create or replace function influm_worker.build_follower_rows()
returns jsonb language sql stable security definer set search_path = pg_catalog as $$
  with counted as (
    select p.platform, case when p.platform='youtube' then p.platform_user_id else lower(ltrim(p.username,'@')) end h,
           p.display_name n, nullif(p.followers_count,0) f, p.collected_at::date d
    from influm_worker.profiles_v31 p where p.platform in ('youtube','instagram','tiktok')),
  world_only as (select platform, key from influm_worker.world_members where added),
  queued as (
    select distinct platform, lower(ltrim(profile_key,'@')) h from influm_worker.collection_jobs
    where platform in ('instagram','tiktok') and lower(ltrim(profile_key,'@')) ~ '^[a-z0-9._]{1,30}$')
  select coalesce(jsonb_agg(jsonb_build_array(platform,h,n,f,d)),'[]'::jsonb) from (
    select c.platform,c.h,c.n,c.f,c.d from counted c where c.h is not null
      and not exists (select 1 from world_only w where w.platform=c.platform and w.key=c.h)
    union all
    select q.platform,q.h,null,null,null from queued q
    where not exists (select 1 from counted c where c.platform=q.platform and c.h=q.h)) x;
$$;

create or replace function influm_worker.build_world_rows()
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

create or replace function influm_worker.refresh_rpc_cache()
returns void language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into influm_worker.rpc_cache(name,payload,refreshed_at) values ('follower_rows', influm_worker.build_follower_rows(), now())
    on conflict (name) do update set payload=excluded.payload, refreshed_at=excluded.refreshed_at;
  insert into influm_worker.rpc_cache(name,payload,refreshed_at) values ('world_rows', influm_worker.build_world_rows(), now())
    on conflict (name) do update set payload=excluded.payload, refreshed_at=excluded.refreshed_at;
end $$;
revoke all on function influm_worker.refresh_rpc_cache() from public;
revoke all on function influm_worker.build_follower_rows() from public;
revoke all on function influm_worker.build_world_rows() from public;

create or replace function public.influm_follower_rows()
returns jsonb language sql stable security definer set search_path = pg_catalog as $$
  select coalesce((select payload from influm_worker.rpc_cache where name='follower_rows'), influm_worker.build_follower_rows());
$$;
create or replace function public.influm_world_rows()
returns jsonb language sql stable security definer set search_path = pg_catalog as $$
  select coalesce((select payload from influm_worker.rpc_cache where name='world_rows'), influm_worker.build_world_rows());
$$;
grant execute on function public.influm_follower_rows() to anon, authenticated, service_role;
grant execute on function public.influm_world_rows() to anon, authenticated, service_role;

select influm_worker.refresh_rpc_cache();
select cron.schedule('influm-rpc-cache-refresh', '10 6,18 * * *', 'select influm_worker.refresh_rpc_cache()');
