from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.utcnow().replace(microsecond=0).isoformat() + "Z"


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self.connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    schedule_cron TEXT NOT NULL,
                    host TEXT NOT NULL,
                    port INTEGER NOT NULL DEFAULT 22,
                    username TEXT NOT NULL,
                    ssh_key_path TEXT NOT NULL DEFAULT '',
                    workspace_name TEXT NOT NULL DEFAULT '',
                    prepare_command TEXT NOT NULL,
                    remote_artifact_path TEXT NOT NULL,
                    cleanup_command TEXT NOT NULL DEFAULT '',
                    local_subdir TEXT NOT NULL,
                    retention_keep INTEGER NOT NULL DEFAULT 14,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    job_id TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    local_artifact_path TEXT,
                    remote_artifact_path TEXT,
                    artifact_size_bytes INTEGER,
                    artifact_sha256 TEXT,
                    restore_directory TEXT,
                    error_message TEXT,
                    FOREIGN KEY(job_id) REFERENCES jobs(id)
                );

                CREATE TABLE IF NOT EXISTS run_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    FOREIGN KEY(run_id) REFERENCES runs(id)
                );
                """
            )

    def list_jobs(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM jobs ORDER BY enabled DESC, name ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                "SELECT * FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        return dict(row) if row else None

    def upsert_job(self, payload: dict[str, Any]) -> str:
        now = utc_now()
        job_id = payload.get("id") or str(uuid.uuid4())
        existing = self.get_job(job_id)
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, name, description, enabled, schedule_cron, host, port, username,
                    ssh_key_path, workspace_name, prepare_command, remote_artifact_path,
                    cleanup_command, local_subdir, retention_keep, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    description = excluded.description,
                    enabled = excluded.enabled,
                    schedule_cron = excluded.schedule_cron,
                    host = excluded.host,
                    port = excluded.port,
                    username = excluded.username,
                    ssh_key_path = excluded.ssh_key_path,
                    workspace_name = excluded.workspace_name,
                    prepare_command = excluded.prepare_command,
                    remote_artifact_path = excluded.remote_artifact_path,
                    cleanup_command = excluded.cleanup_command,
                    local_subdir = excluded.local_subdir,
                    retention_keep = excluded.retention_keep,
                    updated_at = excluded.updated_at
                """,
                (
                    job_id,
                    payload["name"],
                    payload.get("description", ""),
                    1 if payload.get("enabled", True) else 0,
                    payload["schedule_cron"],
                    payload["host"],
                    int(payload.get("port", 22)),
                    payload["username"],
                    payload.get("ssh_key_path", ""),
                    payload.get("workspace_name", ""),
                    payload["prepare_command"],
                    payload["remote_artifact_path"],
                    payload.get("cleanup_command", ""),
                    payload["local_subdir"],
                    int(payload.get("retention_keep", 14)),
                    existing["created_at"] if existing else now,
                    now,
                ),
            )
        return job_id

    def delete_job(self, job_id: str) -> None:
        with self.connect() as connection:
            connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))

    def create_run(self, job_id: str, trigger_type: str) -> str:
        run_id = str(uuid.uuid4())
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO runs (id, job_id, trigger_type, status, started_at)
                VALUES (?, ?, ?, 'running', ?)
                """,
                (run_id, job_id, trigger_type, utc_now()),
            )
        return run_id

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [run_id]
        with self.connect() as connection:
            connection.execute(f"UPDATE runs SET {assignments} WHERE id = ?", values)

    def add_log(self, run_id: str, level: str, message: str) -> None:
        with self.connect() as connection:
            connection.execute(
                """
                INSERT INTO run_logs (run_id, created_at, level, message)
                VALUES (?, ?, ?, ?)
                """,
                (run_id, utc_now(), level, message),
            )

    def list_recent_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT runs.*, jobs.name AS job_name
                FROM runs
                JOIN jobs ON jobs.id = runs.job_id
                ORDER BY runs.started_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            row = connection.execute(
                """
                SELECT runs.*, jobs.name AS job_name
                FROM runs
                JOIN jobs ON jobs.id = runs.job_id
                WHERE runs.id = ?
                """,
                (run_id,),
            ).fetchone()
        return dict(row) if row else None

    def get_active_runs(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                """
                SELECT runs.*, jobs.name AS job_name
                FROM runs
                JOIN jobs ON jobs.id = runs.job_id
                WHERE runs.status = 'running'
                ORDER BY runs.started_at DESC
                """,
            ).fetchall()
        return [dict(row) for row in rows]

    def list_logs(self, run_id: str) -> list[dict[str, Any]]:
        with self.connect() as connection:
            rows = connection.execute(
                "SELECT * FROM run_logs WHERE run_id = ? ORDER BY id ASC",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def seed_jobs(self, seed_path: Path) -> None:
        if not seed_path.exists():
            return
        payload = json.loads(seed_path.read_text(encoding="utf-8-sig"))
        for job in payload:
            self.upsert_job(job)


