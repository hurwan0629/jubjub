"""Bounded, per-connection debug snapshots. No database or photo storage writes."""

import base64
import binascii
import time
from collections import deque
from datetime import UTC, datetime

from app.core.config import get_settings
from app.schemas.robot_debug import DebugMessage
from app.services.photos import validate_image


class DebugTelemetry:
    def __init__(self):
        self.frame: dict | None = None
        self.frame_at: float | None = None
        self.frame_count = 0
        self.dropped_frames = 0
        self.last_status_at: str | None = None
        self.events: deque[dict] = deque(maxlen=100)

    def record(self, direction: str, kind: str, message_id=None):
        if not get_settings().robot_debug_enabled:
            return
        now = datetime.now(UTC).isoformat()
        if direction == "rx" and kind in ("hello", "status"):
            self.last_status_at = now
        self.events.append({
            "at": now, "direction": direction, "type": kind,
            "message_id": str(message_id) if message_id is not None else None,
        })

    def accept_frame(self, raw: dict):
        message = DebugMessage.model_validate(raw)
        try:
            jpeg = base64.b64decode(message.data.jpeg, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("Invalid debug JPEG encoding") from None
        if len(jpeg) > 1_000_000:
            raise ValueError("Debug JPEG too large")
        validate_image(jpeg, "image/jpeg")
        self.frame = {
            "message_id": str(message.message_id),
            "occurred_at": message.occurred_at.isoformat(),
            "received_at": datetime.now(UTC).isoformat(),
            "data": message.data.model_dump(mode="json"),
        }
        self.frame_at = time.monotonic()
        self.frame_count += 1

    def snapshot(self, after: str | None):
        frame_id = self.frame["message_id"] if self.frame else None
        return {
            "frame_id": frame_id,
            "frame": self.frame if frame_id != after else None,
            "frame_age_seconds": (
                max(0.0, time.monotonic() - self.frame_at) if self.frame_at is not None else None
            ),
            "frame_count": self.frame_count,
            "dropped_frames": self.dropped_frames,
            "last_status_at": self.last_status_at,
            "events": list(self.events),
        }
