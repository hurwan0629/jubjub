# 순회 주행: 검은 선(가로줄 5개 + 가운데 세로줄) 위로만 돌고 원점(오른쪽 아래)으로 돌아온다.
# 원점에서 아래 줄 따라 왼쪽을 보고 SLAM을 시작했다고 본다 → 지도 +x = 왼쪽, +y = 아래쪽
# 먼저 Nav2(지도+위치)를 켜 두고 실행: python3 patrol.py

import math
import os                                         # 터미널 명령 실행용
# import subprocess                               # os 대신 권장 방식 (아래 subprocess.run과 같이 쓰기)
import signal

import rclpy
from rclpy.signals import SignalHandlerOptions
from geometry_msgs.msg import PoseStamped, PoseWithCovarianceStamped
from nav2_simple_commander.robot_navigator import BasicNavigator, TaskResult

# ===== 설정 (임시값. SLAM 지도 만든 뒤 RViz에서 보이는 좌표로 바꾸기) =====
LEFT, MID, RIGHT = 4.6, 2.3, 0.0               # 가로줄 왼쪽 끝 / 세로줄 / 오른쪽 끝(원점)의 x (m)
ROWS = [0.0, -0.32, -0.72, -1.16, -1.56]       # 가로줄들의 y (m), 아래 줄부터 위 줄 순서
STEP = 0.5         # 선 위에 이 간격(m)마다 지나갈 점을 찍는다 (촘촘할수록 선에 붙어 감)
TURN_FIRST = 60    # 다음 선이 이 각도(도)보다 옆·뒤면 제자리에서 먼저 돈다 (카메라·라이다는 앞만 봄)
LAPS = 1           # 몇 바퀴 돌지
SPEED = 0.2        # 최대 직진 속도 (m/s)
TURN_SPEED = 1.0   # 최대 회전 속도 (rad/s, 1.0 = 1초에 약 57도)
# ================

robot = {'x': None, 'y': None, 'yaw': 0.0}   # 내 위치 (amcl이 알려줌)


def on_pose(msg):
    p = msg.pose.pose  # 위치와 자세 정보
    robot['x'], robot['y'] = p.position.x, p.position.y
    robot['yaw'] = 2 * math.atan2(p.orientation.z, p.orientation.w)   # 방향 (라디안)
    # orientation은 회전상태
    # math.atan2 x, y 방향의 각도를 구하는 함수 
    # 예시)
    # math.atan2(1, 1)  # π/4 라디안 = 45도
    # math.atan2(1, 0)  # π/2 라디안 = 90도


# (x, y, 도) → Nav2 목적지   (nav2.py와 같음)
def make_goal(nav, x, y, degrees):
    # ROS에서 위치,자세와 그 기준 좌표계, 시간을 담을 메시지 객체를 만드는 코드
    # 즉, 목표 위치와 방향 등을 담을 정해진 형식의 데이터 상자를 만드는 것
    goal = PoseStamped() 
    # 목표 좌표를 지도(map) 기준으로 해석
    goal.header.frame_id = 'map'
    # nav.get_clock(): ROS에서 사용하는 시계를 가져옴
    # to_msg(): 시간을 ROS 메세지 형식으로 변환
    goal.header.stamp = nav.get_clock().now().to_msg()
    goal.pose.position.x = float(x)
    goal.pose.position.y = float(y)
    # 방향을 쿼터니언으로 바꾸기 위한 준비
    half = math.radians(degrees) / 2
    goal.pose.orientation.z = math.sin(half)
    goal.pose.orientation.w = math.cos(half)
    return goal


# 선을 따라 지날 꼭짓점 순서
def make_route():
    bottom = ROWS[0]
    route = [(LEFT, bottom), (MID, bottom)]               # 원점에서 아래 줄
    for y in ROWS[1:]:                                    # 세로줄 타고 한 줄씩 위로
        route += [(MID, y), (RIGHT, y), (LEFT, y), (MID, y)]
    route += [(MID, bottom), (RIGHT, bottom)]             # 세로줄 타고 내려와 원점으로
    return route


# 목표가 옆·뒤에 있으면 제자리에서 돌아 앞을 보게 한다.
def face(nav, x, y):
    want = math.atan2(y - robot['y'], x - robot['x'])
    turn = (want - robot['yaw'] + math.pi) % (2 * math.pi) - math.pi   # -180~180도로
    if abs(math.degrees(turn)) > TURN_FIRST:
        nav.spin(spin_dist=turn)
        while not nav.isTaskComplete():
            pass


# a → b 직선을 STEP 간격 점들로 나눠 그 점들을 지나간다. 도착하면 True
def line(nav, a, b):
    face(nav, *b)
    n = max(1, int(math.dist(a, b) / STEP))               # 몇 조각으로 나눌지
    deg = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))   # 선 방향
    poses = [make_goal(nav, a[0] + (b[0] - a[0]) * k / n,
                            a[1] + (b[1] - a[1]) * k / n, deg) for k in range(1, n + 1)]
    nav.goThroughPoses(poses)
    while not nav.isTaskComplete():
        pass
    return nav.getResult() == TaskResult.SUCCEEDED


def main():
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
    for s in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(s, signal.default_int_handler)
    nav = BasicNavigator()
    nav.create_subscription(PoseWithCovarianceStamped, '/amcl_pose', on_pose, 10)
    try:
        nav.waitUntilNav2Active()
        os.system(f'ros2 param set /velocity_smoother max_velocity "[{SPEED}, 0.0, {TURN_SPEED}]"')   # Nav2에 속도 전달 [앞뒤, 옆, 회전]
        # subprocess.run(['ros2', 'param', 'set', '/velocity_smoother', 'max_velocity',
        #                 f'[{SPEED}, 0.0, {TURN_SPEED}]'])         # 위 os.system과 같은 일 (권장 방식)
        
        while robot['x'] is None:                         # 내 위치 기다리기
            rclpy.spin_once(nav, timeout_sec=0.5)

        here = (robot['x'], robot['y'])

        for lap in range(LAPS):                           # 한 바퀴 끝 = 원점
            for b in make_route():
                if not line(nav, here, b):
                    print(f'{b} 못 감')
                here = b
            print(f'{lap + 1}바퀴 끝, 원점 도착')
            
    except KeyboardInterrupt:
        print('중단')
    finally:
        if not nav.isTaskComplete():
            nav.cancelTask()
        nav.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    main()
