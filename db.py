import json
from typing import Any
import asyncpg


class Database:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(dsn=self._dsn, ssl="require")
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS test_results (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    full_name TEXT NOT NULL,
                    test_type VARCHAR(20) NOT NULL,
                    result_code VARCHAR(32) NOT NULL,
                    scales_json JSONB NOT NULL,
                    answers_json JSONB,
                    created_at TIMESTAMPTZ DEFAULT NOW()
                );
                """
            )
            await conn.execute(
                """
                ALTER TABLE test_results
                    ALTER COLUMN test_type TYPE VARCHAR(20),
                    ALTER COLUMN result_code TYPE VARCHAR(32),
                    ADD COLUMN IF NOT EXISTS answers_json JSONB;
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS candidate_summaries (
                    user_id BIGINT PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    full_summary TEXT NOT NULL,
                    short_summary TEXT,
                    tests_fingerprint TEXT NOT NULL,
                    updated_at TIMESTAMPTZ DEFAULT NOW()
                );
                """
            )

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    async def save_result(
        self,
        user_id: int,
        username: str | None,
        full_name: str,
        test_type: str,
        result_code: str,
        scales_data: dict,
        answers_data: list | dict | None = None,
    ) -> None:
        if not self._pool:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO test_results
                    (user_id, username, full_name, test_type, result_code, scales_json, answers_json)
                VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7::jsonb);
                """,
                user_id,
                username,
                full_name,
                test_type,
                result_code,
                json.dumps(scales_data, ensure_ascii=False),
                json.dumps(answers_data, ensure_ascii=False) if answers_data is not None else None,
            )

    async def get_all_candidates(self, limit: int = 30) -> list[dict[str, Any]]:
        """Возвращает список уникальных пользователей, отсортированный по дате последнего теста."""
        if not self._pool:
            return []
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT
                    user_id,
                    (ARRAY_AGG(full_name ORDER BY created_at DESC))[1] AS full_name,
                    (ARRAY_AGG(username ORDER BY created_at DESC))[1] AS username,
                    COUNT(DISTINCT test_type) AS tests_count,
                    MAX(created_at) AS last_at
                FROM test_results
                GROUP BY user_id
                ORDER BY last_at DESC
                LIMIT $1;
                """,
                limit,
            )
            return [dict(r) for r in rows]

    async def get_candidate_results(self, user_id: int) -> list[dict[str, Any]]:
        """Возвращает последний результат по каждому пройденному тесту для конкретного user_id."""
        if not self._pool:
            return []
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT DISTINCT ON (test_type)
                    user_id,
                    username,
                    full_name,
                    test_type,
                    result_code,
                    scales_json,
                    answers_json,
                    created_at
                FROM test_results
                WHERE user_id = $1
                ORDER BY test_type, created_at DESC;
                """,
                user_id,
            )
            results = []
            for r in rows:
                item = dict(r)
                if isinstance(item["scales_json"], str):
                    item["scales_json"] = json.loads(item["scales_json"])
                if isinstance(item.get("answers_json"), str):
                    item["answers_json"] = json.loads(item["answers_json"])
                results.append(item)
            return results

    async def get_candidate_summary(self, user_id: int) -> dict[str, Any] | None:
        """Возвращает запомненную полную сводку и выжимку кандидата."""
        if not self._pool:
            return None
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT user_id, full_name, full_summary, short_summary, tests_fingerprint, updated_at
                FROM candidate_summaries
                WHERE user_id = $1;
                """,
                user_id,
            )
            return dict(row) if row else None

    async def save_candidate_summary(
        self,
        user_id: int,
        full_name: str,
        full_summary: str,
        tests_fingerprint: str,
    ) -> None:
        """Сохраняет полную сводку кандидата и сбрасывает старую выжимку."""
        if not self._pool:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO candidate_summaries (user_id, full_name, full_summary, short_summary, tests_fingerprint, updated_at)
                VALUES ($1, $2, $3, NULL, $4, NOW())
                ON CONFLICT (user_id) DO UPDATE SET
                    full_name = EXCLUDED.full_name,
                    full_summary = EXCLUDED.full_summary,
                    short_summary = NULL,
                    tests_fingerprint = EXCLUDED.tests_fingerprint,
                    updated_at = NOW();
                """,
                user_id,
                full_name,
                full_summary,
                tests_fingerprint,
            )

    async def save_candidate_short_summary(
        self,
        user_id: int,
        short_summary: str,
    ) -> None:
        """Сохраняет краткую выжимку, построенную по полной сводке."""
        if not self._pool:
            return
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE candidate_summaries
                SET short_summary = $2, updated_at = NOW()
                WHERE user_id = $1;
                """,
                user_id,
                short_summary,
            )
