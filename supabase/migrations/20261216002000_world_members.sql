-- World ranking separated from the Korean ranking (2026-12-16, approved).
-- influm_worker.world_members: accounts on the global (WORLD) chart, from public sources
--   (Wikidata account IDs ordered by sitelinks, Wikipedia most-followed lists).
--   added=true: the profile row exists only because of the world import → hidden from the Korean chart.
create table if not exists influm_worker.world_members (
  platform text not null check (platform in ('youtube','instagram','tiktok')),
  key text not null,
  name text,
  fame int,
  added boolean not null default false,
  source text not null,
  qid text,
  created_at timestamptz not null default now(),
  primary key (platform, key));
alter table influm_worker.world_members enable row level security;

-- Wikipedia top-50 seed of 2026-12-15 belongs to the world chart
insert into influm_worker.world_members(platform,key,name,fame,added,source)
select s.platform, s.key, s.name, 1000, exists(select 1 from influm_worker.profiles_v31 p
         where p.platform=s.platform and lower(p.username)=s.key and p.canonical_id=s.cid), 'wikipedia_list'
from (values
('tiktok','khaby.lame','Khaby Lame','inf_76fe9dd23ff254157d7c'),
('tiktok','charlidamelio','Charli D''Amelio','inf_6e86335d3277f23caffc'),
('tiktok','mrbeast','MrBeast','inf_b1c39448aebb90a56f04'),
('tiktok','tiktok','TikTok','inf_e09607bb3c5bcc9312d9'),
('tiktok','bellapoarch','Bella Poarch','inf_cfc517774daf5b7651bc'),
('tiktok','addisonre','Addison Rae','inf_756ca010f9ece0ca2f09'),
('tiktok','williesalim','Willie Salim','inf_cd386dbe66bf3a8ffadc'),
('tiktok','zachking','Zach King','inf_fa9eb278fb826b757825'),
('tiktok','fifaworldcup','FIFA World Cup','inf_190554ea18fdc4bf1ffe'),
('tiktok','kimberly.loaiza','Kimberly Loaiza','inf_4129b0e706c18d2f357d'),
('tiktok','bts_official_bighit','BTS','inf_60fac3df1a1021be4639'),
('tiktok','therock','Dwayne Johnson','inf_c5df7f703d051d2eec4a'),
('tiktok','willsmith','Will Smith','inf_f9c5907a17b5e8926313'),
('tiktok','realmadrid','Real Madrid CF','inf_9bd256a13a390db13fa8'),
('tiktok','domelipa','Domelipa','inf_f54b89a0ed5094275df8'),
('tiktok','billieeilish','Billie Eilish','inf_742877925acd527a27ec'),
('tiktok','vilmeijuga','Meicy Villia','inf_ad0bc7a59d550197738f'),
('tiktok','cznburak','CZN Burak','inf_bb9b6d86608b0a357edc'),
('tiktok','fcbarcelona','FC Barcelona','inf_f940a2755dbaf9847a35'),
('tiktok','lamine.yamal','Lamine Yamal','inf_f165408707a48e1806f3'),
('tiktok','jasonderulo','Jason Derulo','inf_a23238ed990a9fe3a045'),
('tiktok','espn','ESPN','inf_c56942b502e07ed207b0'),
('tiktok','kyliejenner','Kylie Jenner','inf_6afc9ceb4eca1a222f6e'),
('tiktok','omari.to','Aliev Omar','inf_e51e0e9502d04511c9d0'),
('tiktok','championsleague','Champions League','inf_630111d0aa38c290fd45'),
('tiktok','selenagomez','Selena Gomez','inf_f3d4785de944e93f7843'),
('tiktok','youneszarou','Younes Zarou','inf_7b52a2ed4a31206883e2'),
('tiktok','shakira','Shakira','inf_90af44e0c89739a8303d'),
('tiktok','karolg','Karol G','inf_780e101cc2307010e5a8'),
('tiktok','psg','Paris Saint-Germain','inf_33fc794abf772f58a937'),
('tiktok','riaricis','Ria Ricis','inf_2a2093477a7ba6a4f667'),
('tiktok','ishowspeed','IShowSpeed','inf_2921b3a155a6e045c2f3'),
('tiktok','bayashi.tiktok','Hiroaki Nakabayashi','inf_d2e43ceb79215ad0c536'),
('tiktok','homm9k','HOMA','inf_b670030bcdc1cade2921'),
('tiktok','dixiedamelio','Dixie D''Amelio','inf_f26f45359b3b786c35b6'),
('tiktok','netflix','Netflix','inf_fc7ec2007c6830e1cf40'),
('tiktok','spencerx','Spencer X','inf_410f3d60da00f7e433fd'),
('tiktok','roses_are_rosie','Rosé','inf_f48f50292acad7c9a7fc'),
('tiktok','lorengray','Loren Gray','inf_8a22801082c4589016d9'),
('tiktok','bp_tiktok','BLACKPINK','inf_524bb00e41930fc03c3c'),
('tiktok','brentrivera','Brent Rivera','inf_d094fcf950fa184e48df'),
('tiktok','kallmekris','Kristina Collins','inf_e1206d241addfe5d6cd6'),
('tiktok','justmaiko','Michael Le','inf_98751c6bdc7787b0c56f'),
('tiktok','barstoolsports','Barstool Sports','inf_a6540bb1ebd6ad2c86f4'),
('tiktok','brookemonk_','Brooke Monk','inf_0a4bd5ae9f02c48cefb6'),
('tiktok','neymarjr','Neymar','inf_d3b4c0f8690a628de227'),
('tiktok','carlosferiag','Carlos Feria','inf_b0480f1f181bdb0cffc8'),
('tiktok','eooly','Lola','inf_0895e529d522a0304fa6'),
('tiktok','nianaguerrero','Niana Guerrero','inf_e9ccf087df3c26a9c402'),
('tiktok','laliga','La Liga','inf_f82f60e6847366db25fa'),
('instagram','instagram','Instagram','inf_592110dec18f01aea24c'),
('instagram','cristiano','Cristiano Ronaldo','inf_6f06b963308cff9d08de'),
('instagram','leomessi','Lionel Messi','inf_23af5bed3e0f0e026788'),
('instagram','selenagomez','Selena Gomez','inf_20c8d5812a9598435ea7'),
('instagram','kyliejenner','Kylie Jenner','inf_cface75840c522458815'),
('instagram','therock','Dwayne Johnson','inf_81fe1aa4a5efae1ec592'),
('instagram','arianagrande','Ariana Grande','inf_77668fac3ddd0f53ee35'),
('instagram','kimkardashian','Kim Kardashian','inf_3e8a9e2194e1a6c919c6'),
('instagram','beyonce','Beyoncé','inf_f8fe37890be2d11af370'),
('instagram','khloekardashian','Khloé Kardashian','inf_b717fe598c9e15c73cee'),
('instagram','nike','Nike','inf_38b1290120871a36baa7'),
('instagram','lilbieber','Justin Bieber','inf_bdf13f6a30d8a6866628'),
('instagram','kendalljenner','Kendall Jenner','inf_3228100463bd4312b92a'),
('instagram','taylorswift','Taylor Swift','inf_537df4bb6fff578b28fd'),
('instagram','virat.kohli','Virat Kohli','inf_e8c364c211105e8e232a'),
('instagram','natgeo','National Geographic','inf_585f8ced01f8448a43a4'),
('instagram','neymarjr','Neymar','inf_856f87ac798d6e5c5a07'),
('instagram','jlo','Jennifer Lopez','inf_c8855f443000fab425f7'),
('instagram','kourtneykardash','Kourtney Kardashian','inf_92553a1da45c0d07b1b6'),
('instagram','miley','Miley Cyrus','inf_f30ff9d8d2454370f0fa'),
('instagram','katyperry','Katy Perry','inf_7ab0f41bc2e53e840458'),
('instagram','realmadrid','Real Madrid CF','inf_f0c7d15c6da5739d93bb'),
('instagram','zendaya','Zendaya','inf_bc3c8ab84083cc8b72e4'),
('instagram','kevinhart4real','Kevin Hart','inf_1f805f8e14305ab75f86'),
('instagram','iamcardib','Cardi B','inf_a00890c74965a89ab610'),
('instagram','kingjames','LeBron James','inf_be1c7c69adcd5c209cb8'),
('instagram','fcbarcelona','FC Barcelona','inf_788bfbaadf851ed8e737'),
('instagram','ddlovato','Demi Lovato','inf_fa28c0744bca6ebd3559'),
('instagram','badgalriri','Rihanna','inf_abb6320bf787953d2424'),
('instagram','champagnepapi','Drake','inf_d2ba7a6a5499dbbc4758'),
('instagram','chrisbrownofficial','Chris Brown','inf_db1184b13abe668aa7df'),
('instagram','k.mbappe','Kylian Mbappé','inf_4d3fb45aaaafe1f349bd'),
('instagram','ellendegeneres','Ellen DeGeneres','inf_bd9c6944c889e8b622a7'),
('instagram','billieeilish','Billie Eilish','inf_d0349dc542ee81bbc29c'),
('instagram','championsleague','UEFA Champions League','inf_3980f15e88d8d560dc76'),
('instagram','narendramodi','Narendra Modi','inf_d279ac1558339d9d5b61'),
('instagram','lalalalisa_m','Lisa','inf_541049005740879ea74a'),
('instagram','nasa','NASA','inf_6174d2da4aba11302ce0'),
('instagram','vindiesel','Vin Diesel','inf_efe2b83d1d6d739f37f0'),
('instagram','shakira','Shakira','inf_06695767ceb8717c227b'),
('instagram','gal_gadot','Gal Gadot','inf_d7b093c261461745b23b'),
('instagram','shraddhakapoor','Shraddha Kapoor','inf_80a021249884a3752c20'),
('instagram','priyankachopra','Priyanka Chopra','inf_dd3eb79d350b0483db81'),
('instagram','mrbeast','MrBeast','inf_21055e00f48c08e8ddb1'),
('instagram','jennierubyjane','Jennie','inf_b8952ca56b7d8c75296f'),
('instagram','dualipa','Dua Lipa','inf_28da46711f95a7d5a52b'),
('instagram','nba','NBA','inf_94a41146b8bb89fc6354'),
('instagram','davidbeckham','David Beckham','inf_44e6655765b6d627fead'),
('instagram','snoopdogg','Snoop Dogg','inf_1b6d97b6e63d55203549'),
('instagram','aliaabhatt','Alia Bhatt','inf_6f6fae38dd8aac1337ab')
) s(platform,key,name,cid)
on conflict (platform,key) do nothing;

-- Korean chart: everything collected except rows that exist only because of the world import
create or replace function public.influm_follower_rows()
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

-- WORLD chart: world members with collected counts (followers desc), then by notability (sitelinks)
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
  from influm_worker.world_members m left join prof p on p.platform=m.platform and p.h=m.key;
$$;
grant execute on function public.influm_follower_rows() to anon, authenticated, service_role;
grant execute on function public.influm_world_rows() to anon, authenticated, service_role;
