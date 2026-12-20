"""数据库抽象层。本地用 SQLite，Render/生产用 PostgreSQL。

通过环境变量 DATABASE_URL 切换：
  · 有 DATABASE_URL（Render 自动注入）→ psycopg2 + PostgreSQL
  · 没有 → sqlite3 + 本地 exams.db

两者 SQL 接口统一，app.py 调用方无需关心底层。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from datetime import datetime


def _sqlite_backend():
    import sqlite3 as _sqlite3

    DATA = Path(os.environ.get("EE_DATA_DIR", str(Path(__file__).parent / "data")))
    DATA.mkdir(exist_ok=True)
    EXAMS_DB = DATA / "exams.db"

    class SQLiteBackend:
        def __init__(self):
            self.conn = _sqlite3.connect(str(EXAMS_DB), check_same_thread=False)
            self.conn.row_factory = _sqlite3.Row
            self._init_schema()

        def _init_schema(self):
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS exams (
                    exam_id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            self.conn.commit()

        def _row_to_dict(self, row):
            return {k: row[k] for k in row.keys()}

        def execute(self, sql, params=()):
            cur = self.conn.execute(sql, params)
            return cur

        def executemany(self, sql, params_list):
            self.conn.executemany(sql, params_list)

        def commit(self):
            self.conn.commit()

        def query(self, sql, params=()):
            cur = self.conn.execute(sql, params)
            return [self._row_to_dict(r) for r in cur.fetchall()]

        def query_one(self, sql, params=()):
            cur = self.conn.execute(sql, params)
            row = cur.fetchone()
            return self._row_to_dict(row) if row else None

        def close(self):
            self.conn.close()

    return SQLiteBackend()


def _pg_backend(database_url: str):
    """PostgreSQL 后端（psycopg2）。

    把 SQLite `?` 占位符自动转成 `%s`，并把 INSERT OR REPLACE 改成
    PostgreSQL 的 ON CONFLICT DO UPDATE。
    """
    import psycopg2
    from psycopg2.extras import RealDictCursor

    class PGBackend:
        def __init__(self):
            self.conn = psycopg2.connect(database_url, cursor_factory=RealDictCursor)
            self.conn.autocommit = False
            self._init_schema()

        def _init_schema(self):
            with self.conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS exams (
                        exam_id TEXT PRIMARY KEY,
                        data TEXT NOT NULL,
                        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                """)
            self.conn.commit()

        def _translate(self, sql: str) -> str:
            # ? → %s
            sql = sql.replace("?", "%s")
            # INSERT OR REPLACE → INSERT ... ON CONFLICT DO UPDATE
            sql = re.sub(
                r"INSERT\s+OR\s+REPLACE\s+INTO\s+(\w+)\s*\(([^)]+)\)\s*VALUES\s*\(([^)]+)\)",
                lambda m: self._pg_upsert(m),
                sql,
                flags=re.IGNORECASE,
            )
            return sql

        def _pg_upsert(self, m: re.Match) -> str:
            table = m.group(1)
            cols = [c.strip() for c in m.group(2).split(",")]
            vals = m.group(3)
            conflict_col = cols[0]  # 第一列是主键
            update_cols = [c for c in cols[1:] if c != "updated_at"]
            sets = ", ".join(f"{c}=EXCLUDED.{c}" for c in update_cols + ["updated_at"])
            return (
                f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({vals}) "
                f"ON CONFLICT ({conflict_col}) DO UPDATE SET {sets}"
            )

        def execute(self, sql, params=()):
            sql = self._translate(sql)
            with self.conn.cursor() as cur:
                cur.execute(sql, params)
                return cur

        def executemany(self, sql, params_list):
            sql = self._translate(sql)
            with self.conn.cursor() as cur:
                for p in params_list:
                    cur.execute(sql, p)

        def commit(self):
            self.conn.commit()

        def query(self, sql, params=()):
            sql = self._translate(sql)
            with self.conn.cursor() as cur:
                cur.execute(sql, params)
                return [dict(r) for r in cur.fetchall()]

        def query_one(self, sql, params=()):
            sql = self._translate(sql)
            with self.conn.cursor() as cur:
                cur.execute(sql, params)
                row = cur.fetchone()
                return dict(row) if row else None

        def close(self):
            self.conn.close()

    return PGBackend()


# ---------- 懒加载单例 ----------
_backend = None


def get_db():
    global _backend
    if _backend is None:
        url = os.environ.get("DATABASE_URL", "")
        if url and url.startswith(("postgres://", "postgresql://")):
            _backend = _pg_backend(url)
            print("[db] 使用 PostgreSQL (Render)")
        else:
            _backend = _sqlite_backend()
            print("[db] 使用 SQLite (本地)")
    return _backend
