from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tarfile
from datetime import datetime
from pathlib import Path
from typing import Callable

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import Settings
from app.db import Database, utc_now


class BackupService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.scheduler = BackgroundScheduler(timezone=settings.timezone)
        self.scheduler.start()
        self.sync_jobs()

    def shutdown(self) -> None:
        self.scheduler.shutdown(wait=False)

    def get_status(self) -> dict:
        active_runs = self.db.get_active_runs()
        next_runs: dict[str, str] = {}
        for job in self.scheduler.get_jobs():
            if job.next_run_time:
                next_runs[job.id] = job.next_run_time.isoformat()
        return {"active_runs": active_runs, "next_runs": next_runs}

    def sync_jobs(self) -> None:
        existing_ids = {job.id for job in self.scheduler.get_jobs()}
        db_jobs = self.db.list_jobs()
        desired_ids = {job["id"] for job in db_jobs if job["enabled"]}

        for job_id in existing_ids - desired_ids:
            self.scheduler.remove_job(job_id)

        for job in db_jobs:
            if not job["enabled"]:
                continue
            trigger = CronTrigger.from_crontab(job["schedule_cron"], timezone=self.settings.timezone)
            self.scheduler.add_job(
                self.run_job,
                trigger=trigger,
                id=job["id"],
                replace_existing=True,
                kwargs={"job_id": job["id"], "trigger_type": "scheduled"},
            )

    def run_job(self, job_id: str, trigger_type: str = "manual") -> str:
        job = self.db.get_job(job_id)
        if not job:
            raise ValueError("Job not found")

        run_id = self.db.create_run(job_id, trigger_type)
        logger = self._logger(run_id)
        try:
            local_dir = self.settings.data_dir / "backups" / job["local_subdir"]
            local_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now(self.settings.timezone).strftime("%Y%m%d_%H%M%S")
            local_path = local_dir / f"{job['local_subdir']}_{timestamp}.tar.gz"

            logger("info", f"Starting backup job '{job['name']}'")
            self._run_prepare(job, logger)
            self._download_artifact(job, local_path, logger)
            artifact_hash = self._hash_file(local_path)
            logger("info", f"Downloaded artifact to {local_path}")
            logger("info", f"Computed sha256 {artifact_hash}")
            self._run_cleanup(job, logger)
            self._apply_retention(local_dir, job["retention_keep"], logger)

            self.db.update_run(
                run_id,
                status="completed",
                finished_at=utc_now(),
                local_artifact_path=str(local_path),
                remote_artifact_path=job["remote_artifact_path"],
                artifact_size_bytes=local_path.stat().st_size,
                artifact_sha256=artifact_hash,
            )
            logger("info", "Backup completed successfully")
        except Exception as exc:  # noqa: BLE001
            self.db.update_run(
                run_id,
                status="failed",
                finished_at=utc_now(),
                error_message=str(exc),
            )
            logger("error", f"Backup failed: {exc}")
            raise

        return run_id

    def restore_run(self, run_id: str) -> Path:
        run = self.db.get_run(run_id)
        if not run or not run.get("local_artifact_path"):
            raise ValueError("Backup artifact not found")

        source_path = Path(run["local_artifact_path"])
        if not source_path.exists():
            raise FileNotFoundError(source_path)

        restore_target = self.settings.restore_dir / run_id
        if restore_target.exists():
            shutil.rmtree(restore_target)
        restore_target.mkdir(parents=True, exist_ok=True)

        with tarfile.open(source_path, "r:gz") as archive:
            archive.extractall(restore_target)

        self.db.update_run(run_id, restore_directory=str(restore_target))
        self.db.add_log(run_id, "info", f"Restore extracted to {restore_target}")
        return restore_target

    def _logger(self, run_id: str) -> Callable[[str, str], None]:
        return lambda level, message: self.db.add_log(run_id, level, message)

    def _ssh_base(self, job: dict[str, object]) -> list[str]:
        command = [
            "ssh",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-p",
            str(job["port"]),
        ]
        key_path = self._resolve_ssh_key_path(job)
        if key_path is not None:
            command.extend(["-i", str(key_path)])
        command.append(f"{job['username']}@{job['host']}")
        return command

    def _run_prepare(self, job: dict[str, object], logger: Callable[[str, str], None]) -> None:
        command = self._ssh_base(job) + [str(job["prepare_command"])]
        logger("info", f"Running prepare command on {job['host']}")
        self._run_command(command, logger)

    def _download_artifact(
        self,
        job: dict[str, object],
        local_path: Path,
        logger: Callable[[str, str], None],
    ) -> None:
        command = [
            "scp",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "-P",
            str(job["port"]),
        ]
        key_path = self._resolve_ssh_key_path(job)
        if key_path is not None:
            command.extend(["-i", str(key_path)])
        command.extend(
            [
                f"{job['username']}@{job['host']}:{job['remote_artifact_path']}",
                str(local_path),
            ]
        )
        logger("info", f"Downloading artifact from {job['remote_artifact_path']}")
        self._run_command(command, logger)

    def _run_cleanup(self, job: dict[str, object], logger: Callable[[str, str], None]) -> None:
        cleanup_command = str(job.get("cleanup_command") or "").strip()
        if not cleanup_command:
            return
        command = self._ssh_base(job) + [cleanup_command]
        logger("info", "Running cleanup command on remote host")
        self._run_command(command, logger)

    def _run_command(self, command: list[str], logger: Callable[[str, str], None]) -> None:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={**os.environ, "LC_ALL": "C"},
        )
        assert process.stdout is not None
        for line in process.stdout:
            message = line.rstrip()
            if message:
                logger("info", message)
        return_code = process.wait()
        if return_code != 0:
            raise RuntimeError(f"Command failed with exit code {return_code}: {' '.join(command)}")

    def _resolve_ssh_key_path(self, job: dict[str, object]) -> Path | None:
        ssh_key_path = str(job.get("ssh_key_path") or "").strip()
        if not ssh_key_path:
            return None

        source_path = Path(ssh_key_path)
        if not source_path.is_absolute():
            source_path = self.settings.ssh_key_dir / ssh_key_path

        if not source_path.exists():
            raise FileNotFoundError(f"SSH key not found: {source_path}")

        runtime_dir = self.settings.data_dir / "runtime-keys"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        safe_name = source_path.name.replace("/", "_").replace("\\", "_")
        target_path = runtime_dir / safe_name
        target_path.write_bytes(source_path.read_bytes())
        target_path.chmod(0o600)
        return target_path

    def _hash_file(self, path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _apply_retention(
        self,
        local_dir: Path,
        keep: int,
        logger: Callable[[str, str], None],
    ) -> None:
        artifacts = sorted(local_dir.glob("*.tar.gz"), key=lambda item: item.stat().st_mtime, reverse=True)
        for artifact in artifacts[keep:]:
            artifact.unlink(missing_ok=True)
            logger("info", f"Removed old artifact {artifact.name}")
