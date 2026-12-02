"""순찰 기록을 먼저 확정하고 로봇의 수락·종료를 따로 처리해요."""

from datetime import UTC, datetime, timedelta
from math import isfinite

from sqlalchemy import select

from app.core.config import get_settings
from app.core.errors import AppError
from app.models import Park, PatrolPoint, RecyclingStation, RobotTask, Route, RoutePoint
from app.services.robot_api import owned_robot, task_response
from app.services.robot_coordinates import to_slam
from app.services.robot_protocol import active_tasks, notify, robot_record, utc


def _missed(db, task, when):
    task.started_at = task.ended_at = when
    task.result = "missed"
    notify(
        db,
        task.park_id,
        task.robot_id,
        "patrol_missed",
        "순찰을 시작하지 못했어요",
        "연결 상태와 로봇 상태를 확인해 주세요",
        when,
    )


def debug_plan(db, user, robot_id):
    robot = owned_robot(db, user, robot_id)
    route = db.scalar(select(Route).where(
        Route.robot_id == robot.id, Route.park_id == robot.park_id, Route.is_active.is_(True)
    ))
    if route is None:
        raise AppError(409, "활성 순찰 경로를 먼저 저장해 주세요", code="robot_route_required")
    points = db.execute(
        select(RoutePoint.seq, PatrolPoint.name)
        .join(PatrolPoint, RoutePoint.point_id == PatrolPoint.id)
        .where(RoutePoint.route_id == route.id).order_by(RoutePoint.seq)
    ).all()
    return {"routeId": str(route.id), "points": [{"seq": seq, "name": name} for seq, name in points],
            "position": {"x": robot.slam_x, "y": robot.slam_y}, "status": robot.status}


def _debug_data(robot, route, points, coordinates):
    if coordinates["routeId"] != str(route.id):
        raise AppError(409, "경로가 변경됐어요. 다시 조회해 주세요", code="debug_route_changed")
    selected = coordinates["points"]
    seqs = [point["seq"] for point in selected]
    if not seqs or len(seqs) != len(set(seqs)):
        raise AppError(422, "서로 다른 seq를 사용해 주세요", code="debug_point_invalid")
    x, y = robot.slam_x, robot.slam_y
    if (x is None or y is None or not isfinite(x) or not isfinite(y)
            or robot.last_seen_at is None
            or (datetime.now(UTC) - utc(robot.last_seen_at)).total_seconds() > get_settings().robot_heartbeat_timeout_seconds):
        raise AppError(409, "최신 SLAM 위치가 필요해요", code="debug_pose_required")
    for point in [coordinates["home"], *selected]:
        if not all(isfinite(point[key]) for key in ("x", "y")):
            raise AppError(422, "유효한 SLAM 좌표를 입력해 주세요", code="debug_goal_invalid")
    return {"home": coordinates["home"], "points": sorted(selected, key=lambda point: point["seq"])}


def prepare_start(db, user, robot_id, connected, trigger, planned=None, *, debug_coordinates=None):
    try:
        robot = owned_robot(db, user, robot_id, lock=True) if user else robot_record(db, robot_id, lock=True)
        park = db.get(Park, robot.park_id) if robot.park_id else None
        if park is None or park.status != "approved":
            raise AppError(409, "승인된 공원에 로봇을 할당해 주세요", code="robot_park_required")
        route = db.scalar(
            select(Route).where(Route.robot_id == robot.id, Route.park_id == park.id, Route.is_active.is_(True))
        )
        if route is None:
            raise AppError(409, "활성 순찰 경로를 먼저 저장해 주세요", code="robot_route_required")
        when = planned or datetime.now(UTC)
        if planned:
            existing = db.scalar(
                select(RobotTask).where(
                    RobotTask.robot_id == robot.id,
                    RobotTask.trigger == "schedule",
                    RobotTask.started_at >= planned,
                    RobotTask.started_at < planned + timedelta(minutes=1),
                )
            )
            if existing:
                db.rollback()
                return existing.id, None
        busy = bool(active_tasks(db, robot.id)) or robot.status != "idle" or not connected
        if debug_coordinates is not None and busy:
            raise AppError(409, "연결된 대기 로봇만 테스트할 수 있어요", code="debug_robot_busy")
        task = RobotTask(
            park_id=park.id, robot_id=robot.id, task_type="patrol", route_id=route.id, trigger=trigger, started_at=when
        )
        db.add(task)
        db.flush()
        data = None
        if busy:
            _missed(db, task, when)
        else:
            station = db.get(RecyclingStation, route.default_station_id)
            if station is None or station.park_id != park.id or station.deleted_at:
                raise AppError(409, "경로의 분리수거장을 확인해 주세요", code="robot_station_invalid")
            points = db.execute(
                select(RoutePoint.seq, PatrolPoint)
                .join(PatrolPoint, RoutePoint.point_id == PatrolPoint.id)
                .where(RoutePoint.route_id == route.id)
                .order_by(RoutePoint.seq)
            ).all()
            if not points:
                raise AppError(409, "순찰 지점을 먼저 저장해 주세요", code="robot_route_required")
            if debug_coordinates is not None:
                data = {"patrol_id": task.id, **_debug_data(robot, route, points, debug_coordinates)}
                # 도착 이벤트가 요청한 모든 seq를 찾도록 디버그 작업에 비활성 경로를 만들어요.
                debug_route = Route(
                    park_id=park.id, robot_id=robot.id, default_station_id=route.default_station_id,
                    is_active=False, created_by=user.id,
                )
                db.add(debug_route)
                db.flush()
                for point in data["points"]:
                    # shortcut: SLAM 좌표만 정확하고 위경도는 필수 칼럼의 임시값이에요. 위경도 표시가 필요해지면 별도 저장해요.
                    debug_point = PatrolPoint(
                        park_id=park.id, name=f"Debug seq {point['seq']}",
                        lat=points[0][1].lat, lng=points[0][1].lng,
                        slam_x=point["x"], slam_y=point["y"], deleted_at=when,
                    )
                    db.add(debug_point)
                    db.flush()
                    db.add(RoutePoint(route_id=debug_route.id, seq=point["seq"], point_id=debug_point.id))
                task.route_id = debug_route.id
            else:
                data = {
                    "patrol_id": task.id,
                    "home": to_slam(park.anchor_points, station.lat, station.lng),
                    "points": [{"seq": seq, **to_slam(park.anchor_points, point.lat, point.lng)} for seq, point in points],
                }
        db.commit()
        return task.id, data
    except Exception:
        db.rollback()
        raise


def finish_start(db, robot_id, task_id, accepted, *, debug=False):
    try:
        robot = robot_record(db, robot_id, lock=True)
        task = db.get(RobotTask, task_id)
        if accepted:
            route = db.get(Route, task.route_id)
            if not debug and route.applied_at is None:
                route.applied_at = datetime.now(UTC)
            if task.ended_at is None and robot.status == "idle":
                robot.status = "working"
        elif task.ended_at is None:
            _missed(db, task, utc(task.started_at))
        db.commit()
        return task_response(task)
    except Exception:
        db.rollback()
        raise


async def start(db, user, robot_id, connections, trigger="request", planned=None, *, debug_coordinates=None):
    task_id, data = prepare_start(
        db, user, robot_id, connections.connected(robot_id), trigger, planned,
        debug_coordinates=debug_coordinates,
    )
    if data is None:
        return task_response(db.get(RobotTask, task_id))
    # 응답을 받지 못하면 실제 출발했을 수도 있어 기록을 진행 중으로 남겨 재접속 때 대조해요.
    result = await connections.command(robot_id, "patrol_start", data, get_settings().robot_command_timeout_seconds)
    response = finish_start(db, robot_id, task_id, result.result == "accepted", debug=debug_coordinates is not None)
    return {**response, "accepted": result.result == "accepted", "reason": result.reason}


async def stop(db, user, robot_id, connections):
    robot = owned_robot(db, user, robot_id, lock=True)
    tasks = active_tasks(db, robot.id)
    if not tasks:
        db.rollback()
        raise AppError(409, "진행 중인 순찰이 없어요", code="robot_task_not_active")
    task_id = tasks[0].id
    db.rollback()
    result = await connections.command(
        robot_id, "patrol_stop", {"patrol_id": task_id}, get_settings().robot_command_timeout_seconds
    )
    robot = robot_record(db, robot_id, lock=True)
    task = db.get(RobotTask, task_id)
    if result.result == "accepted" and task.ended_at is None:
        robot.status = "returning"
    db.commit()
    return {"taskId": str(task_id), "accepted": result.result == "accepted", "reason": result.reason}
