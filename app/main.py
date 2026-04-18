from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.config import load_settings
from app.db import Database
from app.runner import BackupService

settings = load_settings()
db = Database(settings.data_dir / "backup_manager.db")
db.upsert_job(settings.default_job_payload())
backup_service: BackupService | None = None


@asynccontextmanager
async def lifespan(_: FastAPI):
    global backup_service
    backup_service = BackupService(db, settings)
    try:
        yield
    finally:
        if backup_service is not None:
            backup_service.shutdown()


app = FastAPI(title=settings.app_title, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def require_service() -> BackupService:
    if backup_service is None:
        raise HTTPException(status_code=503, detail="Backup service is not ready")
    return backup_service


def _format_bytes(value: int | None) -> str:
    if not value:
        return "0 B"
    suffixes = ["B", "KB", "MB", "GB", "TB"]
    size = float(value)
    for suffix in suffixes:
        if size < 1024 or suffix == suffixes[-1]:
            if suffix == "B":
                return f"{int(size)} {suffix}"
            return f"{size:.1f} {suffix}"
        size /= 1024
    return "0 B"


def _build_dashboard_context(
    request: Request,
    *,
    selected_job_id: str | None = None,
    selected_run_id: str | None = None,
):
    jobs = db.list_jobs()
    runs = db.list_recent_runs(limit=50)
    job_defaults = settings.default_job_payload()

    selected_job = None
    if selected_job_id:
        selected_job = next((job for job in jobs if job["id"] == selected_job_id), None)
    if selected_job is None and jobs:
        selected_job = jobs[0]

    selected_run = None
    if selected_run_id:
        selected_run = db.get_run(selected_run_id)
    if selected_run is None and runs:
        selected_run = db.get_run(runs[0]["id"])

    selected_logs = db.list_logs(selected_run["id"]) if selected_run else []

    completed_runs = [run for run in runs if run["status"] == "completed"]
    failed_runs = [run for run in runs if run["status"] == "failed"]
    protected_bytes = sum(run.get("artifact_size_bytes") or 0 for run in completed_runs)
    latest_success = completed_runs[0] if completed_runs else None

    status = backup_service.get_status() if backup_service else {"active_runs": [], "next_runs": {}}

    return {
        "request": request,
        "jobs": jobs,
        "runs": runs,
        "selected_job": selected_job,
        "selected_run": selected_run,
        "selected_logs": selected_logs,
        "job_defaults": job_defaults,
        "app_title": settings.app_title,
        "app_tagline": settings.app_tagline,
        "timezone": settings.timezone.key,
        "active_runs": status["active_runs"],
        "next_runs": status["next_runs"],
        "stats": {
            "job_count": len(jobs),
            "enabled_jobs": sum(1 for job in jobs if job["enabled"]),
            "completed_runs": len(completed_runs),
            "failed_runs": len(failed_runs),
            "protected_bytes": _format_bytes(protected_bytes),
            "last_success_at": latest_success["finished_at"] if latest_success else "-",
        },
    }


@app.get("/")
def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        _build_dashboard_context(request),
    )


@app.get("/jobs/{job_id}")
def job_details(request: Request, job_id: str):
    context = _build_dashboard_context(request, selected_job_id=job_id)
    if context["selected_job"] is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return templates.TemplateResponse(request, "index.html", context)


@app.get("/runs/{run_id}")
def run_details(request: Request, run_id: str):
    context = _build_dashboard_context(request, selected_run_id=run_id)
    if context["selected_run"] is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return templates.TemplateResponse(request, "index.html", context)


@app.post("/jobs")
def save_job(
    id: str = Form(default=""),
    name: str = Form(...),
    description: str = Form(default=""),
    enabled: str | None = Form(default=None),
    schedule_cron: str = Form(...),
    host: str = Form(...),
    port: int = Form(default=22),
    username: str = Form(...),
    ssh_key_path: str = Form(default=""),
    workspace_name: str = Form(default=""),
    prepare_command: str = Form(...),
    remote_artifact_path: str = Form(...),
    cleanup_command: str = Form(default=""),
    local_subdir: str = Form(...),
    retention_keep: int = Form(default=14),
):
    job_id = db.upsert_job(
        {
            "id": id.strip() or None,
            "name": name,
            "description": description,
            "enabled": enabled == "on",
            "schedule_cron": schedule_cron,
            "host": host,
            "port": port,
            "username": username,
            "ssh_key_path": ssh_key_path,
            "workspace_name": workspace_name,
            "prepare_command": prepare_command,
            "remote_artifact_path": remote_artifact_path,
            "cleanup_command": cleanup_command,
            "local_subdir": local_subdir,
            "retention_keep": retention_keep,
        }
    )
    require_service().sync_jobs()
    return RedirectResponse(f"/jobs/{job_id}", status_code=303)


@app.post("/jobs/{job_id}/run")
def run_job(job_id: str):
    service = require_service()
    run_id = service.run_job(job_id, trigger_type="manual")
    return RedirectResponse(f"/runs/{run_id}", status_code=303)


@app.post("/jobs/{job_id}/delete")
def delete_job(job_id: str):
    db.delete_job(job_id)
    require_service().sync_jobs()
    return RedirectResponse("/", status_code=303)


@app.post("/runs/{run_id}/restore")
def restore_run(run_id: str):
    require_service().restore_run(run_id)
    return RedirectResponse(f"/runs/{run_id}", status_code=303)


@app.get("/api/status")
def api_status():
    service = require_service()
    status = service.get_status()
    return JSONResponse(
        content={
            "active_runs": [
                {k: v for k, v in run.items()} for run in status["active_runs"]
            ],
            "next_runs": status["next_runs"],
        }
    )


@app.get("/health")
def health():
    return {"status": "ok"}
