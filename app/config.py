from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    app_port: int
    data_dir: Path
    config_dir: Path
    ssh_key_dir: Path
    restore_dir: Path
    timezone: ZoneInfo
    app_title: str
    app_tagline: str
    default_job_enabled: bool
    default_job_id: str
    default_job_name: str
    default_job_description: str
    default_job_schedule_cron: str
    default_job_host: str
    default_job_port: int
    default_job_username: str
    default_job_ssh_key_path: str
    default_job_workspace_name: str
    default_job_prepare_command: str
    default_job_remote_artifact_path: str
    default_job_cleanup_command: str
    default_job_local_subdir: str
    default_job_retention_keep: int

    def default_job_payload(self) -> dict[str, object]:
        return {
            "id": self.default_job_id,
            "name": self.default_job_name,
            "description": self.default_job_description,
            "enabled": self.default_job_enabled,
            "schedule_cron": self.default_job_schedule_cron,
            "host": self.default_job_host,
            "port": self.default_job_port,
            "username": self.default_job_username,
            "ssh_key_path": self.default_job_ssh_key_path,
            "workspace_name": self.default_job_workspace_name,
            "prepare_command": self.default_job_prepare_command,
            "remote_artifact_path": self.default_job_remote_artifact_path,
            "cleanup_command": self.default_job_cleanup_command,
            "local_subdir": self.default_job_local_subdir,
            "retention_keep": self.default_job_retention_keep,
        }


def load_settings() -> Settings:
    timezone_name = os.getenv("APP_DEFAULT_TIMEZONE", "UTC")
    data_dir = Path(os.getenv("APP_DATA_DIR", "/app/data"))
    config_dir = Path(os.getenv("APP_CONFIG_DIR", "/app/config"))
    ssh_key_dir = Path(os.getenv("APP_SSH_KEY_DIR", "/run/keys"))
    restore_dir = Path(os.getenv("APP_RESTORE_DIR", str(data_dir / "restores")))

    data_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)
    restore_dir.mkdir(parents=True, exist_ok=True)

    return Settings(
        app_port=int(os.getenv("APP_PORT", "8877")),
        data_dir=data_dir,
        config_dir=config_dir,
        ssh_key_dir=ssh_key_dir,
        restore_dir=restore_dir,
        timezone=ZoneInfo(timezone_name),
        app_title=os.getenv("APP_TITLE", "Pull Docker Backup Manager"),
        app_tagline=os.getenv(
            "APP_TAGLINE",
            "Backup control center for remote Docker environments",
        ),
        default_job_enabled=_env_bool("DEFAULT_JOB_ENABLED", False),
        default_job_id=os.getenv("DEFAULT_JOB_ID", "sample-pull-backup-job"),
        default_job_name=os.getenv("DEFAULT_JOB_NAME", "Sample Remote Docker Backup"),
        default_job_description=os.getenv(
            "DEFAULT_JOB_DESCRIPTION",
            "Example pull-backup job for a remote Docker host. Update the connection details and commands for your own environment.",
        ),
        default_job_schedule_cron=os.getenv("DEFAULT_JOB_SCHEDULE_CRON", "0 3 * * *"),
        default_job_host=os.getenv("DEFAULT_JOB_HOST", "vps.example.com"),
        default_job_port=int(os.getenv("DEFAULT_JOB_PORT", "22")),
        default_job_username=os.getenv("DEFAULT_JOB_USERNAME", "backup"),
        default_job_ssh_key_path=os.getenv("DEFAULT_JOB_SSH_KEY_PATH", "id_backup"),
        default_job_workspace_name=os.getenv("DEFAULT_JOB_WORKSPACE_NAME", "remote-vps"),
        default_job_prepare_command=os.getenv(
            "DEFAULT_JOB_PREPARE_COMMAND",
            "bash /usr/local/bin/prepare_backup.sh",
        ),
        default_job_remote_artifact_path=os.getenv(
            "DEFAULT_JOB_REMOTE_ARTIFACT_PATH",
            "/tmp/pull-docker-backup-manager/latest-backup.tar.gz",
        ),
        default_job_cleanup_command=os.getenv(
            "DEFAULT_JOB_CLEANUP_COMMAND",
            "bash -lc 'rm -rf /tmp/pull-docker-backup-manager'",
        ),
        default_job_local_subdir=os.getenv("DEFAULT_JOB_LOCAL_SUBDIR", "remote-vps"),
        default_job_retention_keep=int(os.getenv("DEFAULT_JOB_RETENTION_KEEP", "14")),
    )
