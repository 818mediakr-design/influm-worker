# CLAUDE.md — INFLUM 수집기 (influm-worker) 작업 지도

작업 전에 이 파일을 먼저 읽고, 아래 지도에 나온 파일만 고친다. 사이트(influm.app) 코드는 `818mediakr-design/influm-web`의 `live-source` 브랜치에 있고, 그 저장소의 `CLAUDE.md`가 사이트 지도다.

## 1. 작업 규칙

- 비용 0원 원칙: 유료 수집 서비스(Apify 등)는 코드에 남아 있어도 비활성 상태로 둔다. 네이버 도메인은 모든 수집 경로에서 제외한다.
- 플랫폼 약관을 지킨다. 로그인 우회, 공개 프로필 크롤링, 프록시·IP 회전은 하지 않는다. 429·차단 응답은 우회하지 않고 쉰다.
- 같은 Supabase 프로젝트(`aiseadvdcyzvbiqsfxzu`)를 818 NEWS와 함께 쓴다. `news_worker` 스키마와 818 NEWS 테이블은 절대 건드리지 않고, `influm_worker` 스키마와 `public.influm_*` 함수만 다룬다.
- **DB 조회(SELECT)는 Supabase 커넥터로 바로 실행한다. DB를 바꾸는 작업(쓰기 모드 실행, DDL)은 SQL·영향 범위를 보여주고 승인 후 실행한다.**
- 이 저장소에는 `SUPABASE_ACCESS_TOKEN`이 없어 `supabase/migrations/`가 자동 반영되지 않는다(워크플로는 건너뜀). DDL은 Supabase 커넥터 `apply_migration`으로 실행한다.
- 저장소는 비공개라 GitHub Actions 무료 실행 시간(월 2,000분)을 쓴다. 실행 시간을 늘리는 변경은 사용량을 먼저 고려한다.
- 사용자에게 토큰 발급·재등록을 요구하지 않는다.

## 2. 실행 구조

- `.github/workflows/influm_worker.yml` — 예약 `7,22,37,52 * * * *`(실제로는 GitHub 지연으로 1.5~2시간 간격) + 수동 실행 + 수집 코드 push 시. 작업 4개가 병렬 실행:

| 작업 | 파일 | 내용 | 비밀값 |
|---|---|---|---|
| `run-worker` | `influm_worker.py` | YouTube 채널 갱신·관련 채널 발견. 50개 묶음, 실행당 최대 15분·120묶음(`INFLUM_YT_RUN_SECONDS`, `INFLUM_YT_MAX_BATCHES`) | `DATABASE_URL`, `YOUTUBE_API_KEY` |
| `run-public-social` | `social_public_worker.py`, `free_profile_sources.py` | Instagram·TikTok을 Wikidata(P2003·P7085, P8687 팔로워 기록)로 확인. 플랫폼당 실행마다 60개 | `DATABASE_URL` |
| `run-discovery` | `discovery_worker.py` | YouTube 설명란·공개 디렉터리 링크에서 후보 발견 | `DATABASE_URL`, `YOUTUBE_API_KEY` |
| `run-meta-followers` | `meta_follower_worker.py` | Instagram 비즈니스 조회 API. 오류 시 1시간 휴식(`free_run_state` 키 `meta_cooldown`) | `DATABASE_URL`, `META_ACCESS_TOKEN`, `META_IG_BUSINESS_ID`, `META_GRAPH_VERSION` |

- `.github/workflows/bulk_import.yml` — 수동 전용 "INFLUM bulk import"(`bulk_import.py`). 입력 `write=0`(건수만 출력, 기본) / `1`(DB 기록), `fresh_days`(기본 365). 하는 일:
  - `data/youtube_missing_counts.json`의 구독자 수 빈 채널을 YouTube 대기열에 추가
  - Wikidata 팔로워 기록을 한 번에 훑어 Instagram·TikTok 추가
- `.github/workflows/supabase-migrate.yml` — 비밀값이 없어 현재 아무것도 반영하지 않는다.
- 공통 어댑터: `social_adapters.py`(Wikidata 질의·파싱, Meta 오류 마스킹, 링크 판별), 테스트 `test_social_adapters.py`(워크플로에서 `py_compile`·`unittest` 실행).
- 실행 확인: `gh api repos/818mediakr-design/influm-worker/actions/runs`로 실행 목록, 작업 로그에서 `[YT]`, `[DISCOVERY]`, `[SOCIAL]`, `[META]`, `[BULK]` 줄을 본다. 수동 실행은 `gh api -X POST .../actions/workflows/<파일>/dispatches -f ref=main`.

## 3. DB (influm_worker 스키마)

- `profiles_v31` — 수집 결과(사이트 랭킹이 `public.influm_follower_rows`로 읽음). YouTube 키 `platform_user_id`(UC…), Instagram·TikTok 키 `username`.
- `collection_jobs` — 대기열(`provider`: `direct`=YouTube, `wikidata_public`, `apify_metrics`=비활성·blocked). 상태 `pending`/`running`/`retry`/`completed`/`blocked`.
- `social_source_observations`, `social_metric_observations`, `social_discovery_cursor`, `discovery_edges`, `canonical_id_aliases`, `meta_request_log`, `free_run_state`, `social_metric_budget`.
- 사이트 방문 기록(`daily_visits`, `visit_log`)은 사이트 쪽 기능이다. 수집기와 무관하다.

## 4. 현황 (2026-12-15)

- YouTube: 약 6,400개 채널, 매일 수백 개 증가. 가장 안정적인 경로.
- Instagram: Meta 수집 중단. 토큰은 Meta 시스템 사용자 `influm-collector`(만료 없음)로 교체 완료(권한 6개 확인). 수집용 Instagram 프로필이 Meta 계정 무결성 제한을 받아 할당 불가 → 제한 해제 또는 다른 프로페셔널 계정으로 `META_IG_BUSINESS_ID` 교체 필요. 대기열 약 8,335개.
- TikTok: Wikidata 확인 계정만. 다른 사람 팔로워 수를 주는 무료 공식 API는 없다.
- Wikidata 전체를 훑어도 팔로워 기록은 Instagram 151개·TikTok 69개(10년 기준)뿐이라 대량 확보 수단이 아니다.
