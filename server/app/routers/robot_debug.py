"""Opt-in robot developer dashboard and explicitly enabled patrol tests."""

import time
from pathlib import Path

from fastapi import APIRouter, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field

from app.core.config import get_settings
from app.core.errors import AppError
from app.routers.patrol import Admin, DB
from app.routers.robot_protocol import RobotID
from app.services.robot_api import owned_robot
from app.services.auth import require_super_admin
from app.services import robot_commands
from app.schemas.robot_protocol import Input, Position

router = APIRouter(prefix="/debug", tags=["robot-debug"])
PAGE = Path(__file__).resolve().parents[1] / "static" / "robot_debug.html"
PATROL_PAGE = PAGE.with_name("robot_patrol_debug.html")


class DebugPoint(Position):
    seq: int = Field(ge=0, le=32767, strict=True)


class DebugPatrol(Input):
    routeId: str = Field(pattern=r"^[1-9][0-9]*$")
    home: Position
    points: list[DebugPoint] = Field(min_length=1, max_length=100)


def ensure_enabled():
    if not get_settings().robot_debug_enabled:
        raise AppError(404, "개발용 디버깅 기능이 비활성화되어 있어요", code="debug_disabled")


@router.get("/robots", include_in_schema=False)
def page():
    ensure_enabled()
    # Only the empty login UI is public; every data request requires admin authentication.
    return FileResponse(PAGE, headers={"Cache-Control": "no-store"})


def ensure_control(user):
    ensure_enabled()
    if not get_settings().robot_debug_control_enabled:
        raise AppError(404, "개발용 주행 기능이 비활성화되어 있어요", code="debug_control_disabled")
    require_super_admin(user)


@router.get("/patrol", include_in_schema=False)
def patrol_page():
    ensure_enabled()
    return FileResponse(PATROL_PAGE, headers={"Cache-Control": "no-store"})


@router.get("/robots/{robot_id}/patrol/plan")
def patrol_plan(robot_id: RobotID, db: DB, user: Admin):
    ensure_control(user)
    return robot_commands.debug_plan(db, user, robot_id)


@router.post("/robots/{robot_id}/patrol/start")
async def patrol_start(robot_id: RobotID, body: DebugPatrol, db: DB, user: Admin, request: Request):
    ensure_control(user)
    return await robot_commands.start(
        db, user, robot_id, request.app.state.robot_connections,
        debug_coordinates=body.model_dump(),
    )


@router.get("/robots/{robot_id}/telemetry")
async def telemetry(
    robot_id: RobotID, db: DB, user: Admin, request: Request,
    after: str | None = Query(default=None, max_length=36),
):
    ensure_enabled()
    owned_robot(db, user, robot_id)
    connection = request.app.state.robot_connections.connections.get(robot_id)
    ready = bool(connection and connection.ready)
    result = {
        "connected": ready,
        "heartbeat_age_seconds": max(0.0, time.monotonic() - connection.last_seen) if connection else None,
        "pending_commands": len(connection.pending) if connection else 0,
        "frame_id": None, "frame": None, "frame_age_seconds": None,
        "frame_count": 0, "dropped_frames": 0, "last_status_at": None, "events": [],
    }
    if ready:
        result.update(connection.debug.snapshot(after))
    return JSONResponse(result, headers={"Cache-Control": "no-store"})
