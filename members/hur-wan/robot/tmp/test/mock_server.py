"""Local WebSocket protocol simulator; never connects to the production server."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4

from websockets.asyncio.server import ServerConnection, serve

AckMode = Literal["ok", "wrong", "missing"]
logger = logging.getLogger(__name__)


def envelope(kind: str, data: dict, request_id: str | None = None) -> dict:
    message = {
        "type": kind,
        "message_id": str(uuid4()),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }
    if request_id is not None:
        message["request_id"] = request_id
    return message


async def handle_client(socket: ServerConnection, ack_mode: AckMode, patrol: bool) -> None:
    seen: set[str] = set()
    greeted = False
    async for raw in socket:
        msg = json.loads(raw)
        kind = msg["type"]
        message_id = msg["message_id"]
        data = msg["data"]
        logger.info("RECV %s id=%s", kind, message_id)
        if not greeted and kind != "hello":
            await socket.close(code=1008, reason="hello required")
            return
        if kind == "hello":
            if ack_mode == "missing":
                continue
            request_id = message_id if ack_mode == "ok" else str(uuid4())
            await socket.send(json.dumps(envelope("ack", {"result": "ok"}, request_id)))
            logger.info("SEND hello ACK request_id=%s", request_id)
            if ack_mode != "ok":
                continue
            greeted = True
            if patrol:
                await socket.send(json.dumps(envelope("patrol_start", {
                    "patrol_id": 1, "home": {"x": 0.0, "y": 0.0},
                    "points": [{"seq": 0, "x": 1.0, "y": 0.0}],
                })))
        elif kind == "status":
            logger.info("STATE %s pose=%s", data["state"], data["position"])
        elif kind == "debug_frame":
            jpeg = base64.b64decode(data["jpeg"], validate=True)
            logger.info("DEBUG stamp=%s bytes=%d tracks=%d active=%s",
                        data["stamp"], len(jpeg), len(data["tracks"]), data["active_track_id"])
        elif kind == "ack":
            logger.info("COMMAND ACK request_id=%s result=%s", msg["request_id"], data["result"])
        elif kind in ("point_arrived", "patrol_end", "detection", "pick_result", "error"):
            duplicate = message_id in seen
            seen.add(message_id)
            logger.info("EVENT %s duplicate=%s", kind, duplicate)
            await socket.send(json.dumps(envelope("ack", {"result": "ok"}, message_id)))
        else:
            await socket.close(code=1008, reason="unsupported test message")
            return


async def main(port: int, ack_mode: AckMode, patrol: bool) -> None:
    async def handler(socket: ServerConnection) -> None:
        await handle_client(socket, ack_mode, patrol)
    async with serve(handler, "127.0.0.1", port, max_size=2_000_000):
        logger.info("Listening ws://127.0.0.1:%d (test only)", port)
        await asyncio.Future()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--ack", choices=["ok", "wrong", "missing"], default="ok")
    parser.add_argument("--patrol", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(main(args.port, args.ack, args.patrol))
    except KeyboardInterrupt:
        pass
