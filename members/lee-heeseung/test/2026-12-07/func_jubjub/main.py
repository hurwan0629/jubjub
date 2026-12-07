# [실행] 창 1개로 로봇 켜기 · 준비 대기 · 안전 종료
# 실행: export ROBOT_SERVER_URL=... ROBOT_ID=... ROBOT_TOKEN=...  후  python3 -m func_jubjub.main

import asyncio
import os
import signal

import rclpy
from rclpy.signals import SignalHandlerOptions

from .jubjub_manager import JubjubManager
from .navigator import Navigator, set_speed, start_nav2, stop_nav2
from .robot_inputs import RobotInputs
from .server import Server


# ===== 1. ROS 센서 받기 · 출발 준비 =====
async def spin_ros(node):   # 센서와 Nav2 응답을 계속 받아옴
    while rclpy.ok():
        rclpy.spin_once(node, timeout_sec=0.01)
        await asyncio.sleep(0)   # 다른 작업(순찰·명령)에 잠깐 순서 양보


async def run(inputs, navigator, manager, server):   # 준비 완료 후 서버 연결·명령 대기
    print('위치, 배터리, Nav2 기다리는 중...')
    while not (manager.status() and navigator.ready()):
        await asyncio.sleep(1.0)
        if inputs.pose() is None:   # 위치가 아직 없으면 원점(0, 0)으로 알림
            inputs.set_initial_pose()
    await set_speed()               # 최대 주행 속도 제한
    server.start(manager.status)    # 서버 연결 시작 (2초마다 상태 보고)
    print('준비 끝. 서버 명령 기다리는 중')
    await manager.command_loop()


# ===== 2. 전체 조립 · 안전 종료 =====
async def main():
    server = Server(os.environ['ROBOT_SERVER_URL'], int(os.environ['ROBOT_ID']), os.environ['ROBOT_TOKEN'])
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)   # Ctrl+C 때 직접 안전 종료하기 위해 ROS 자동 종료 끔
    inputs = RobotInputs()
    navigator = Navigator(inputs)
    manager = JubjubManager(server, navigator, inputs)

    # Ctrl+C나 터미널 닫힘 신호가 오면 stop을 켬
    stop = asyncio.Event()
    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(s, stop.set)

    nav2 = start_nav2(inputs)   # Nav2가 꺼져 있으면 자동 실행
    spin = asyncio.create_task(spin_ros(inputs))
    work = asyncio.create_task(run(inputs, navigator, manager, server))
    stopper = asyncio.create_task(stop.wait())
    try:
        # 셋 중 하나라도 끝나면(보통 Ctrl+C) 종료 정리로 이동
        done, _ = await asyncio.wait([spin, work, stopper], return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    finally:
        # 로봇을 먼저 세운 뒤에 ROS와 Nav2를 순서대로 종료
        manager.shutdown()
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        patrol = manager.patrol_task
        try:
            await asyncio.wait_for(navigator.cancel(), 6.0)        # 주행 취소
            await asyncio.wait_for(navigator.idle.wait(), 10.0)    # 완전히 멈출 때까지 대기
            if patrol and not patrol.done():
                await asyncio.wait_for(asyncio.shield(patrol), 15.0)
        except Exception as e:
            print('멈췄는지 확인 못 함. 로봇이 섰는지 직접 확인!', repr(e))
        rest = [spin, stopper] + ([patrol] if patrol else [])
        for t in rest:
            t.cancel()
        await asyncio.gather(*rest, return_exceptions=True)
        inputs.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
        stop_nav2(nav2)


if __name__ == '__main__':
    asyncio.run(main())
