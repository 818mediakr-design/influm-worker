-- One-time recovery, no changes to completed records or active leases.
WITH expired AS (
 SELECT id FROM influm_worker.collection_jobs
 WHERE platform='youtube' AND provider='direct' AND status='running'
 AND lease_until='2026-12-18 06:02:47.031612+00' AND lease_until<now()
 ORDER BY id LIMIT 18 FOR UPDATE SKIP LOCKED
)
UPDATE influm_worker.collection_jobs j SET status='retry', lease_token=NULL, lease_until=NULL,
 next_run_at=now(), updated_at=now(), last_error='expired_lease'
FROM expired WHERE j.id=expired.id;