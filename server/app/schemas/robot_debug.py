"""Development-only telemetry; deliberately outside the persisted robot protocol."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from app.schemas.robot_protocol import Finite, Input, Position

TrackID = Annotated[int, Field(ge=0, le=2**64 - 1, strict=True)]
UnitFloat = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Pixel = Annotated[int, Field(ge=-(2**31), le=2**31 - 1, strict=True)]


class Stamp(Input):
    sec: int
    nanosec: Annotated[int, Field(ge=0, lt=1_000_000_000, strict=True)]


class XYZ(Position):
    z: Finite


class DebugTrack(Input):
    track_id: TrackID
    class_id: int
    class_name: str = Field(max_length=128)
    confidence: UnitFloat
    bbox: list[Pixel] = Field(min_length=4, max_length=4)
    depth_m: Finite
    depth_sample_ratio: UnitFloat
    observed: bool
    last_seen: Stamp
    position: XYZ


class DebugFrame(Input):
    stamp: Stamp
    frame_id: str = Field(max_length=128)
    image_frame_id: str = Field(max_length=128)
    jpeg: str = Field(repr=False, min_length=4, max_length=1_333_336)
    tracks: list[DebugTrack] = Field(max_length=256)
    active_track_id: TrackID | None = None


class DebugMessage(Input):
    type: Literal["debug_frame"]
    message_id: UUID
    occurred_at: AwareDatetime
    data: DebugFrame
