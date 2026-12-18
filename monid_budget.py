"""Persist only FREE request attempts in existing free_run_state; no schema changes."""
import re

RUN_FREE_CAP = 45
HOUR_FREE_CAP = 50
DAY_FREE_CAP = 200
LOCK = 8182418

def permits(rows, increments):
    return all(rows.get(key, 0) + amount <= cap for key, amount, cap in increments)

class MonidBudget:
    def __init__(self, conn, run_id):
        if not re.fullmatch(r"[0-9]+", run_id or ""):
            raise ValueError("GITHUB_RUN_ID missing or invalid")
        self.conn, self.run_id = conn, run_id

    async def reserve(self):
        """Commit a FREE attempt reservation before the request; failures count toward limits."""
        async with self.conn.transaction():
            await self.conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", LOCK)
            now = await self.conn.fetchval("SELECT clock_timestamp() AT TIME ZONE 'UTC'")
            day, hour = now.strftime("%Y%m%d"), now.strftime("%Y%m%d%H")
            run = self.run_id
            increments = [
                ("monid:free:run:" + run, 1, RUN_FREE_CAP),
                ("monid:free:hour:" + hour, 1, HOUR_FREE_CAP),
                ("monid:free:day:" + day, 1, DAY_FREE_CAP),
            ]
            stop_key = "monid:free:stop:" + run
            keys = [i[0] for i in increments] + [stop_key]
            rows = {r["key"]: r["cursor"] for r in await self.conn.fetch(
                "SELECT key,cursor FROM influm_worker.free_run_state WHERE key=ANY($1::text[])", keys)}
            if rows.get(stop_key, 0) or not permits(rows, increments):
                return None
            for key, amount, _ in increments:
                await self.conn.execute("""
                    INSERT INTO influm_worker.free_run_state(key,cursor,last_run_at)
                    VALUES($1,$2,now()) ON CONFLICT(key) DO UPDATE
                    SET cursor=influm_worker.free_run_state.cursor+EXCLUDED.cursor,last_run_at=now()
                """, key, amount)
            return {key: rows.get(key, 0) + amount for key, amount, _ in increments}

    async def stop(self):
        key = "monid:free:stop:" + self.run_id
        async with self.conn.transaction():
            await self.conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", LOCK)
            await self.conn.execute("""
                INSERT INTO influm_worker.free_run_state(key,cursor,last_run_at) VALUES($1,1,now())
                ON CONFLICT(key) DO UPDATE SET cursor=1,last_run_at=now()
            """, key)
