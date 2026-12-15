-- 2026-12-16 data fix: YouTube channels queued by the world import (collection_jobs priority 75) are world-only
update influm_worker.world_members m set added=true where m.platform='youtube' and not m.added and exists (select 1 from influm_worker.collection_jobs j where j.platform='youtube' and j.profile_key=m.key and j.priority=75);
