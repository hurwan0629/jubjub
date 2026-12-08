"""Read-only live smoke check for the PC debug hub. Never sends motion."""
import json
from urllib.error import HTTPError
from urllib.request import Request, urlopen


BASE = "http://127.0.0.1:18767"


def get(path):
    with urlopen(BASE + path, timeout=20) as response:
        return response.read()


def main():
    assert b"Jubjub Robot Debug Hub" in get("/")
    assert b"SLAM Patrol Test" in get("/patrol")
    assert b"resolution:" in get("/robot-map/map.yaml")
    assert get("/robot-map/map.pgm").startswith(b"P5")
    status = json.loads(get("/api/robot/status"))
    assert len(status["services"]) == 5
    frame = json.loads(get("/depth/frame?robot=26"))
    assert frame["rgb"] and frame["depth"] and frame["key"]
    corrected = json.loads(get("/depth/correct?robot=26&key=" + frame["key"]))
    assert corrected["key"] == frame["key"] and corrected["model_image"] and corrected["fused_image"]
    # A motion request without the page key must be rejected before reaching the robot.
    request = Request(BASE + "/api/pick", method="POST",
                      data=json.dumps({"robot_id": "26", "track_id": 0, "execute": True}).encode(),
                      headers={"Origin": BASE, "Content-Type": "application/json"})
    try:
        urlopen(request, timeout=5)
    except HTTPError as error:
        assert error.code == 403
    else:
        raise AssertionError("실물 동작 요청이 인증 없이 허용됨")
    print("화면·지도·자원·4종 영상·실물 동작 거부 확인 완료")


if __name__ == "__main__":
    main()
