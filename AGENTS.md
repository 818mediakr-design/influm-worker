# AGENTS.md — INFLUM 수집기 (influm-worker) 공통 작업 지도

작업 규칙은 이 파일로 통일한다. 세부 지도는 아래 경로에서 작업에 해당하는 절만 읽는다.

## 0. 시작 전 필수 (짧게, 반드시)

1. 이 파일을 끝까지 읽고, 아래 연결된 지도에 나온 파일만 고친다. 저장소 전체 탐색은 지도에 없을 때만 한다.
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

- 비용 0원 원칙: 유료 수집 서비스(Apify 등)는 코드에 남아 있어도 비활성 상태로 둔다. **2026-12-18 최종 사용자 지시:** Monid 완전 무료 전용. 유료 호출 및 크레딧 사용 금지. 고정 TikTok 무료 프로필만 허용. 키·단가·잔액 확인 실패 시 호출하지 않는다. 네이버 도메인은 모든 수집 경로에서 제외한다.
- 플랫폼 약관을 지킨다. 로그인 우회, 공개 프로필 크롤링, 프록시·IP 회전은 하지 않는다. 429·차단 응답은 우회하지 않고 쉰다.
- **2026-12-17부터 DB는 별도 계정의 `influm-seoul`(`wqbljllasakmzrxmfozp`, 서울)이다** — 818 NEWS 공용 DB(`aiseadvdcyzvbiqsfxzu`)에서 분리했다. 접속은 세션 풀러 `aws-1-ap-northeast-2.pooler.supabase.com:5432`, 사용자 `influm_worker.wqbljllasakmzrxmfozp`(INFLUM 객체 권한만). 코드의 `EXPECTED_PROJECT`(`influm_worker.py`)가 이 프로젝트가 아니면 실행을 멈춘다.
- **DB 조회(SELECT)는 Supabase 커넥터로 바로 실행한다. DB를 바꾸는 작업(쓰기 모드 실행, DDL)은 SQL·영향 범위를 보여주고 승인 후 실행한다.**
- 이 저장소에는 `SUPABASE_ACCESS_TOKEN`이 없어 `supabase/migrations/`가 자동 반영되지 않는다(워크플로는 건너뜀). DDL은 Supabase 커넥터 `apply_migration`으로 실행한다.
- 저장소는 비공개라 GitHub Actions 무료 실행 시간(월 2,000분)을 쓴다. 실행 시간을 늘리는 변경은 사용량을 먼저 고려한다.
- 사용자에게 토큰 발급·재등록을 요구하지 않는다.

## 작업별 상세 지도 — PROJECT_MAP.md

- L1 2. 실행 구조
- L23 3. DB (influm_worker 스키마)
- L32 4. 현황 (2026-12-15)

.github/workflows/influm_worker.yml은 같은 실행에서 공통 테스트 통과가 확인된 경우에만 마지막 작업의 중복 테스트를 생략한다. push·수동 검증·앞 단계 실패 시에는 재검증한다. 수집 주기와 무료 한도는 유지한다.

기능·구조·DB 변경 시 이 파일과 관련 지도 항목을 같은 커밋에서 갱신한다. 이전 커밋은 Git 이력에서 확인한다. 작업 전후 main SHA를 대조하고 다른 변경을 덮어쓰지 않는다.

유튜브 직접 수집은 만료된 실행권을 신규 대기보다 먼저 회수한다. 동시 실행 잠금과 호출 상한은 유지한다.
