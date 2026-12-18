# AGENTS.md — INFLUM 수집기 (influm-worker) 공통 작업 지도

모든 AI(Claude·ChatGPT·Codex 등)와 사람이 함께 쓰는 단 하나의 지도다. 내용은 이 파일에만 쓴다(CLAUDE.md는 이 파일을 불러오기만 한다).

## 0. 시작 전 필수 (짧게, 반드시)

1. 이 파일을 끝까지 읽고, 아래 지도에 나온 파일만 고친다. 저장소 전체 탐색은 지도에 없을 때만 한다.
2. **지도 최신 여부 확인:** `git log --oneline $(git log -1 --format=%H -- AGENTS.md)..origin/main -- . ':!data'` 로 이 파일 갱신 이후의 커밋을 본다. 지도에 없는 기능·파일·DB 변경이 있으면 **작업 전에 이 파일부터 고친다.**
3. **담당 영역(아래 표)을 확인한다.** 다른 AI 담당 파일을 고쳐야 하면 사용자에게 먼저 묻거나, 커밋 메시지에 `[영역 외: 이유]`를 남긴다.
4. push 직전에 `git pull --rebase origin main`.
5. **기능·구조·파일 위치·DB가 바뀌면 같은 커밋에서 이 파일도 고친다.**
6. 배포·실행 후 실제 결과(GitHub Actions 실행 결과와 DB 반영 행 수)를 확인하고 보고한다.
7. DB를 바꾸는 쿼리는 SQL과 영향 범위를 보여 주고 승인받은 뒤 실행하고, 반드시 `supabase/migrations/`에 파일로 남긴다.

## 담당 영역 (동시 수정 충돌 방지)

| 영역 | 담당 | 비고 |
|---|---|---|
| 수집기 전체(워커·발견·소셜 지표·DB `influm_worker`) | Claude | INFLUM 운영·고도화는 Claude 담당 |
| 그 밖의 파일 | 요청받은 AI | 다른 AI가 맡을 때는 사용자가 영역을 정하고, 작업 후 이 표에 추가한다 |

사이트(influm.app) 코드는 `818mediakr-design/influm-web`의 `live-source` 브랜치에 있고, 그 저장소의 `AGENTS.md`가 사이트 지도다.

## 1. 작업 규칙

- 비용 0원 원칙: 유료 수집 서비스(Apify 등)는 코드에 남아 있어도 비활성 상태로 둔다. **2026-12-18 사용자 승인 예외:** Monid REST 고정 프로필 2개 유료 백업만 일 $0.10·월 $3·실행당 50회(실패 포함) 이내 허용. 키 없거나 단가/입력 계약 확인 실패 시 호출하지 않는다. 네이버 도메인은 모든 수집 경로에서 제외한다.
- 플랫폼 약관을 지킨다. 로그인 우회, 공개 프로필 크롤링, 프록시·IP 회전은 하지 않는다. 429·차단 응답은 우회하지 않고 쉰다.
- **2026-12-17부터 DB는 별도 계정의 `influm-seoul`(`wqbljllasakmzrxmfozp`, 서울)이다** — 818 NEWS 공용 DB(`aiseadvdcyzvbiqsfxzu`)에서 분리했다. 접속은 세션 풀러 `aws-1-ap-northeast-2.pooler.supabase.com:5432`, 사용자 `influm_worker.wqbljllasakmzrxmfozp`(INFLUM 객체 권한만). 코드의 `EXPECTED_PROJECT`(`influm_worker.py`)가 이 프로젝트가 아니면 실행을 멈춘다.
- **DB 조회(SELECT)는 Supabase 커넥터로 바로 실행한다. DB를 바꾸는 작업(쓰기 모드 실행, DDL)은 SQL·영향 범위를 보여주고 승인 후 실행한다.**
- 이 저장소에는 `SUPABASE_ACCESS_TOKEN`이 없어 `supabase/migrations/`가 자동 반영되지 않는다(워크플로는 건너뜀). DDL은 Supabase 커넥터 `apply_migration`으로 실행한다.
- 저장소는 비공개라 GitHub Actions 무료 실행 시간(월 2,000분)을 쓴다. 실행 시간을 늘리는 변경은 사용량을 먼저 고려한다.
- 사용자에게 토큰 발급·재등록을 요구하지 않는다.

## 2. 실행 구조

- `.github/workflows/influm_worker.yml` — 예약 `22 4,16 * * *` + `22 10,22 * * *`(**소셜 하루 4번, 01:22·07:22·13:22·19:22 KST** — 2026-12-18 사용자 승인. YouTube 및 YouTube 링크 발견은 기존 01:22·13:22 KST 유지, 순위 스냅숏 갱신 유지) + 수동 실행 + 수집 코드 push 시. **2026-12-17 저장소를 공개로 전환** — 비공개일 때 매시간 실행이 월 무료 Actions 2,000분을 이틀 만에 다 써서 GloRank 수집까지 멈췄다(공개 저장소는 표준 러너 무료). 공개 전 전체 기록 비밀값 검사 0건, 외부 실행 트리거(`pull_request_target` 등) 없음. 비밀값을 코드·로그에 남기지 않는다. **2026-12-17 DB 부하 축소(사용자 결정):** 작업 4개를 동시에 돌리지 않고 차례로(`needs`) 실행, YouTube는 실행당 5분·40묶음(2,000채널)(`INFLUM_YT_RUN_SECONDS=300`, `INFLUM_YT_MAX_BATCHES=40`), 키 미등록 시 공개 소셜은 기존 플랫폼당 30개(`BATCH`); 키 등록 시 Monid TikTok 실행당 무료 최대 50건 및 Meta 우선 Instagram. (DB 분리 전 결정, 무료 한도 절약을 위해 유지):

| 작업 | 파일 | 내용 | 비밀값 |
|---|---|---|---|
| `run-worker` | `influm_worker.py` | YouTube 채널 갱신·관련 채널 발견. 50개 묶음, 실행당 최대 5분·40묶음(워크플로 env `INFLUM_YT_RUN_SECONDS`·`INFLUM_YT_MAX_BATCHES`, 코드 기본값은 15분·120). 실패 처리는 API 키 자체가 거부될 때만(`is_key_failure`): 한 채널만의 403(`channelSectionForbidden` 등, `PER_RESOURCE_403`)은 건너뛰고, 할당량·속도 제한(`QUOTA_REASONS`, 429)은 그 실행을 조용히 끝내 쉬며, 저장 0건(대기열이 폐쇄 채널뿐)도 경고만 남긴다(2026-12-16, 전에는 관련 채널 섹션 403 하나로 실행 전체가 실패해 실패 메일이 왔다) | `DATABASE_URL`, `YOUTUBE_API_KEY` |
| `run-public-social` | `social_public_worker.py`, `free_profile_sources.py` | Monid 키가 있으면 후보 보충만, 없으면 기존 수집 유지. Instagram·TikTok을 Wikidata(P2003·P7085, P8687 팔로워 기록)로 확인. 플랫폼당 실행마다 30개. Wikidata 429를 받으면 `free_run_state` 키 `wikidata_cooldown`에 기록하고 6시간(`WD_COOLDOWN_HOURS`) 쉰다. 새 후보 찾기에서 받은 429도 같은 휴식으로 기록한다. 쉬는 동안 TikTok은 작업을 아예 가져가지 않는다(2026-12-16, 전에는 휴식 판정을 대기열의 429 작업 시각으로 해서, 쉬는 중에도 60개씩 가져가 하루씩 미루는 바람에 휴식이 끝없이 연장됐다) | `DATABASE_URL` |
| `run-discovery` | `discovery_worker.py` | YouTube 설명란·공개 디렉터리 링크에서 후보 발견. 대기열 보안 규칙(RLS)은 YouTube를 `UC…` 채널 ID로만 받으므로 `@핸들` 링크와 규칙에 맞지 않는 주소는 건너뛰고 `skipped`로 센다(2026-12-16, 전에는 이 한 줄 때문에 작업 전체가 실패해 실패 메일이 왔다) | `DATABASE_URL`, `YOUTUBE_API_KEY` |
| `run-meta-followers` | `monid_social_worker.py`, `meta_follower_worker.py`, `monid_adapters.py`, `monid_budget.py` | Monid 키 없으면 기존 Meta 워커, 있으면 순차 TikTok 무료·명시적 무료 할당량 초과 시에만 유료 백업, Instagram Meta 우선·실패 시 Monid 백업. Instagram 비즈니스 조회 API. 오류 시 1시간 휴식(`free_run_state` 키 `meta_cooldown`). 시작 점검에서 수집용 계정(`META_IG_BUSINESS_ID`) 조회가 실패하면 조회 0건으로 끝내고 대기열은 건드리지 않는다(2026-12-16, 전에는 그대로 조회해 모든 요청이 400(code 100, subcode 33)으로 실패하고, 정상 계정들이 `provider_http_400`으로 수집 불가 표시·차단됐다) | `DATABASE_URL`, `META_ACCESS_TOKEN`, `META_IG_BUSINESS_ID`, `META_GRAPH_VERSION`, `MONID_API_KEY` |

- **Monid REST (2026-12-18 승인 범위):** `monid_adapters.py`에서 `sft /free/tiktok/profile` ($0), `litescrape /tiktok/profile` ($0.00015), `tikhub /api/v1/instagram/v1/fetch_user_info_by_username` ($0.001)만 허용. 고정 계약 `/v1/inspect`에서 USD PER_CALL 단가와 입력 스키마가 일치할 때만 `/v1/run`을 요청한다. 응답 원문·키 출력 금지; 일반 429는 유료 전환 금지, 402·429·5xx는 재시도 없이 종료/스킵. `monid_budget.py`는 기존 `free_run_state`의 `monid:` 접두어 키와 정수 cursor에 UTC 일/월/시간 및 GitHub run ID 기준 요청 전 예약을 원자적으로 기록(실패 포함). 일 100000·월 3000000 마이크로달러, 유료 합계 50/실행, 무료 50/실행·50/시간·200/일. 최근 24시간 정상 팔로워 관측은 대기열 선정 및 요청 직전 제외. 기존 `save_free`만 사용하고 0/NULL/오류 및 식별 충돌은 저장하지 않는다. DB 스키마에는 팔로워 이외 프로필 게시물·좋아요·이미지 컬럼이 없어 별도 필드 추가하지 않는다. 수동 `monid_validation=true` 옵션은 승인된 테스트 전용(TikTok 무료 2＋유료 1, Instagram Meta 우선 2; 실제 무료 할당량과 무관한 유료 1건은 이 명시적 수동 검증에 한정), 기존 예약 작업에는 적용하지 않는다. 테스트 `test_monid.py`.

- 예약 수집 작업 4개에는 `continue-on-error: true`가 걸려 있어 한 작업이 오류가 나도 실행 전체는 성공으로 끝나고 실패 메일이 가지 않는다(2026-12-16, 사용자 요청: 실패 메일 없이). 대신 오류는 작업 로그에만 남으므로, 점검할 때 실행 목록의 초록불만 보지 말고 각 작업 결과·로그를 확인한다.
- `.github/workflows/bulk_import.yml` — 수동 전용 "INFLUM bulk import"(`bulk_import.py`). 입력 `write=0`(건수만 출력, 기본) / `1`(DB 기록), `fresh_days`(기본 365), `step`(`all` 기본 / `links` / `ids` / `exclude` / `names`), `platforms`·`min_sitelinks`(ids 전용, 인지도 하한 기본 3). `step=links`는 수집된 YouTube 채널 설명란 전체(channels.list, 50개당 1단위)에서 Instagram·TikTok 프로필 주소를 찾아 대기열에 넣는다(2026-12-15 실행: 채널 12,310개에서 TikTok 171·Instagram 663개 발견, 신규 TikTok 20·Instagram 94 — TikTok 확보 수단으로는 수율이 낮음). `step=ids`는 월드 차트용: Wikidata에서 계정 ID가 있는 생존 인물·음악 그룹을 위키백과 언어판 수(sitelinks, 인지도) 순으로 플랫폼별 최대 12,000개 가져온다. YouTube는 채널 ID를 대기열(priority 75)에, Instagram·TikTok은 팔로워 없는 행으로 `profiles_v31`에 넣고, 모두 `world_members`에 기록한다(2026-12-16 실행). `step=exclude`는 직업이 정치인·정치가·외교관(P106)인 인물을 `world_members.excluded=true`로 숨긴다(월드 차트에서 정치인 제외, 사용자 결정). `step=names`는 영어 이름(`name_en`)이 빈 회원을 Wikidata 라벨 API(wbgetentities, 50개씩)로 채운다(영어 월드 페이지용). Instagram은 SPARQL 조회가 자주 시간 초과되므로 이름 보충은 이 단계로 한다.
- `step=all`이 하는 일:
  - `data/youtube_missing_counts.json`의 구독자 수 빈 채널을 YouTube 대기열에 추가
  - Wikidata 팔로워 기록을 한 번에 훑어 Instagram·TikTok 추가
- `.github/workflows/supabase-migrate.yml` — 비밀값이 없어 현재 아무것도 반영하지 않는다.
- 공통 어댑터: `social_adapters.py`(Wikidata 질의·파싱, Meta 오류 마스킹, 링크 판별), 테스트 `test_social_adapters.py`(워크플로에서 `py_compile`·`unittest` 실행).
- 실행 확인: `gh api repos/818mediakr-design/influm-worker/actions/runs`로 실행 목록, 작업 로그에서 `[YT]`, `[DISCOVERY]`, `[SOCIAL]`, `[META]`, `[BULK]` 줄을 본다. 수동 실행은 `gh api -X POST .../actions/workflows/<파일>/dispatches -f ref=main`.

## 3. DB (influm_worker 스키마)

- `profiles_v31` — 수집 결과(사이트 랭킹이 `public.influm_follower_rows`로 읽음). YouTube 키 `platform_user_id`(UC…), Instagram·TikTok 키 `username`.
- `collection_jobs` — 대기열(`provider`: `direct`=YouTube, `wikidata_public`, `apify_metrics`=비활성·blocked). 상태 `pending`/`running`/`retry`/`completed`/`blocked`.
- `world_members` — 월드 차트 소속 계정(platform, key, name, fame=sitelinks, added, excluded, source, qid). `excluded=true`는 월드 차트에서 숨김(정치인). `added=true`는 월드 가져오기로만 생긴 행이라 한국 랭킹(`influm_follower_rows`)에서 제외된다. 월드 차트는 `public.influm_world_rows()`(팔로워 순 → 인지도 순, 플랫폼별 최대 10,000개)로 읽는다. 10,000개를 넘는 회원은 예비로 남아 팔로워가 확인되면 순위에 들어온다. 2026-12-16 현재 세 플랫폼 모두 10,000개(TikTok은 `min_sitelinks=1`로 3,602개 추가).
- `social_source_observations`, `social_metric_observations`, `social_discovery_cursor`, `discovery_edges`, `canonical_id_aliases`, `meta_request_log`, `free_run_state`, `social_metric_budget`.
- `rpc_cache` — 공개 순위 함수(`influm_follower_rows`, `influm_world_rows`)의 미리 계산한 결과. pg_cron `influm-rpc-cache-refresh`가 하루 2번(03:10·15:10 KST, 사용자 결정) `influm_worker.refresh_rpc_cache()`로 갱신한다. 계산 본체는 `influm_worker.build_follower_rows()`·`build_world_rows()`(약 3초, anon 3초 제한 때문에 직접 호출 금지). 가져오기·정리 작업 직후 바로 반영하려면 `select influm_worker.refresh_rpc_cache();`를 실행한다.
- 사이트 방문 기록(`daily_visits`, `visit_log`)은 사이트 쪽 기능이다. 수집기와 무관하다.

## 4. 현황 (2026-12-15)

- YouTube: 약 6,400개 채널, 매일 수백 개 증가. 가장 안정적인 경로.
- Instagram: Meta 수집 중단. 토큰은 Meta 시스템 사용자 `influm-collector`(만료 없음)로 교체 완료(권한 6개 확인). 수집용 Instagram 프로필이 Meta 계정 무결성 제한을 받아 할당 불가 → 제한 해제 또는 다른 프로페셔널 계정으로 `META_IG_BUSINESS_ID` 교체 필요. 대기열 약 8,335개.
- 2026-12-16 점검: 수집용 Instagram 계정 조회가 여전히 400(code 100, subcode 33)이고 연결된 다른 계정도 없다. Meta 경로는 계정 문제가 풀릴 때까지 조회 0건으로 대기한다.
- TikTok: Wikidata 확인 계정만. 다른 사람 팔로워 수를 주는 무료 공식 API는 없다.
- 2026-12-15 수동 시드: 위키백과 "가장 많이 팔로우된 계정" 목록(CC BY-SA)에서 TikTok 상위 50·Instagram 상위 50을 `profiles_v31`에 반영(`supabase/migrations/20261215150000_manual_seed_top_tiktok_instagram.sql`). 수동 수집 출처 원칙: 위키백과·공식 발표·언론 기사만, 다른 랭킹 사이트 목록 통째 복제와 플랫폼 페이지 자동 열람은 금지.
- Wikidata 전체를 훑어도 팔로워 기록은 Instagram 151개·TikTok 69개(10년 기준)뿐이라 대량 확보 수단이 아니다.
