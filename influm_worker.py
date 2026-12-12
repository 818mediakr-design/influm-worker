import asyncio
import os
import json
from datetime import datetime, timezone
import asyncpg
import httpx

DATABASE_URL = os.environ.get("DATABASE_URL")
BATCH_SIZE = 10


async def fetch_profile_metadata(client: httpx.AsyncClient, url: str) -> dict:
    """공개 프로필 페이지의 기본 메타데이터(상태 코드, 타이틀 등)를 수집합니다."""
    if not url:
        return {"ok": False, "error": "empty_url"}

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        )
    }
    try:
        resp = await client.get(url, headers=headers, follow_redirects=True, timeout=15.0)
        return {
            "ok": resp.status_code == 200,
            "status_code": resp.status_code,
            "final_url": str(resp.url),
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


async def main():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL 환경변수가 설정되지 않았습니다.")

    # Supabase Transaction Pooler(포트 6543) 호환을 위해 statement_cache_size=0 필수
    conn = await asyncpg.connect(DATABASE_URL, statement_cache_size=0)
    print("[INFLUM V3.1] Supabase DB 연결 성공")

    try:
        jobs = await conn.fetch(
            """
            SELECT *
            FROM influm_worker.collection_jobs
            WHERE status = 'pending'
            ORDER BY id ASC
            LIMIT $1
            """,
            BATCH_SIZE,
        )

        if not jobs:
            print("[INFLUM V3.1] 처리할 대기 작업(pending)이 없습니다.")
            return

        print(f"[INFLUM V3.1] {len(jobs)}건의 작업을 시작합니다.")

        async with httpx.AsyncClient() as client:
            for job in jobs:
                job_id = job["id"]
                target_url = job.get("target_url") or job.get("url") or ""
                handle = job.get("handle") or job.get("username") or str(job_id)

                try:
                    result = await fetch_profile_metadata(client, target_url)
                    next_status = "completed" if result.get("ok") else "failed"

                    await conn.execute(
                        """
                        UPDATE influm_worker.collection_jobs
                        SET status = $1,
                            updated_at = NOW()
                        WHERE id = $2
                        """,
                        next_status,
                        job_id,
                    )
                    print(f"  - [{next_status.upper()}] {handle}: {json.dumps(result, ensure_ascii=False)}")
                except Exception as job_err:
                    print(f"  - [ERROR] {handle}: {job_err}")
                    await conn.execute(
                        """
                        UPDATE influm_worker.collection_jobs
                        SET status = 'failed',
                            updated_at = NOW()
                        WHERE id = $1
                        """,
                        job_id,
                    )
    finally:
        await conn.close()
        print("[INFLUM V3.1] 워커 실행 종료")


if __name__ == "__main__":
    asyncio.run(main())
