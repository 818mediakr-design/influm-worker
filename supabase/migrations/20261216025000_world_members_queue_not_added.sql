-- 2026-12-16 data fix: accounts already in the Korean collection queue are not world-only
update influm_worker.world_members m set added=false where m.added and m.platform in ('instagram','tiktok') and exists (select 1 from influm_worker.collection_jobs j where j.platform=m.platform and lower(ltrim(j.profile_key,'@'))=m.key);
