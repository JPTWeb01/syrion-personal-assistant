"""Settings → Backups (ADR-0052): GET /api/backup says where backups go, the newest one and
whether the last automatic run failed, for a dashboard session. Read-only: the folder is chosen,
and backups made or restored, only at the PC with ``syrion backup``. The relay has no message for
it.
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Request
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, CurrentSession
from syrion_runtime.storage.backup import BackupService

router = APIRouter(prefix="/api/backup", responses=ERRORS)


class NewestBackup(BaseModel):
    name: str
    bytes: int
    created_at: int  # Unix seconds, UTC
    manual: bool


class BackupStatusResponse(BaseModel):
    folder: str | None  # None until `syrion backup set`
    folder_ok: bool  # the folder is there (a drive may be unplugged)
    keep: int  # automatic backups kept
    every_hours: int
    count: int
    total_bytes: int
    newest: NewestBackup | None
    stale: bool  # a folder is set but the newest backup is more than 3 days old
    last_error: str | None  # the last automatic run's error code, if it failed
    last_error_at: int | None


@router.get("", operation_id="getBackupStatus", response_model=BackupStatusResponse)
def backup_status(request: Request, _: CurrentSession) -> BackupStatusResponse:
    service: BackupService = request.app.state.backups
    return BackupStatusResponse.model_validate(service.status())


def install(app: FastAPI) -> None:
    app.include_router(router)
