-- 2026-12-16 사용자 승인 후 Supabase 커넥터로 실행(2,754행).
-- 수집용 Meta 계정 자체가 조회 불가(400, code 100/subcode 33)인 동안 정상 Instagram 계정들이
-- provider_http_400으로 '수집 불가' 표시된 것을 되돌린다. 시도 횟수를 0으로 해 차단(blocked) 전환을 막는다.
UPDATE influm_worker.collection_jobs
SET attempts = 0, last_error = NULL, last_http_status = NULL
WHERE platform = 'instagram'
  AND provider = 'wikidata_public'
  AND last_error = 'provider_http_400';
