from pathlib import Path
import ast
from reportlab.pdfgen import canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.colors import HexColor
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'members/lee-heeseung/test/2026-12-10-choice'
OUT = ROOT / 'output/pdf/jubjub_function_guide.pdf'
OUT.parent.mkdir(parents=True, exist_ok=True)
pdfmetrics.registerFont(TTFont('KR', 'C:/Windows/Fonts/malgun.ttf'))
pdfmetrics.registerFont(TTFont('KRB', 'C:/Windows/Fonts/malgunbd.ttf'))

DATA = {
'slam.py': ('지도 생성 실행', '''generate_launch_description|SLAM 실행·지도 설정'''),
'main.py': ('전체 프로그램 실행', '''spin_ros|ROS 센서·주행 응답 처리
run|준비 후 서버 연결·명령 대기
main|전체 실행 및 종료 정리'''),
'navigator.py': ('복도 탐색 · 경로 계산 · 이동', '''make_keepout|진입 금지 구역 지도 생성
start_nav2|Nav2 실행
set_speed|속도·회전·도착 기준 설정
stop_nav2|직접 실행한 Nav2 종료
_runs|연속된 빈 공간 구간 찾기
find_corridor|중앙 통로·책상 사이 복도 찾기
corridor_route|복도를 따라갈 경유지 계산
lane|가장 가까운 가로 복도 선택
wait_ros|ROS 비동기 결과 대기
done|ROS 결과·오류 전달
ready|주행 명령 수신 준비 확인
plan|전체 순찰 예정 경로 생성
go_to|복도 경유지를 따라 목적지 이동
line|필요 시 선회 후 직선 구간 주행
send|Nav2 목표 전송·결과 확인
cancel|현재 주행 취소'''),
'jubjub_manager.py': ('서버 명령 판단 · 순찰 진행', '''_num|유효한 숫자인지 검사
read_route|순찰 좌표 검사·순번 정렬
status|로봇 상태 보고 데이터 생성
shutdown|새 명령 차단·중단 처리
reset|순찰 정보 초기화·상태 변경
command_loop|서버 명령 반복 확인
answer|명령 수락·거절 응답
_switch|중지·재개·복귀 상태 전환
handle|수신 명령에 맞는 동작 처리
handle_pose_reset|위치 초기화·반영 확인
run_patrol|지정 횟수만큼 순찰 진행
go_home|출발지 복귀·종료 보고
halt|오류 보고·정지 처리
_patrol_done|순찰 종료 시 예외 확인
problem|멈춰야 하는 이상 상태 확인
wait_sensor|센서 연결 복구 대기
go|이동 중 이상·일시정지 감시'''),
'robot_inputs.py': ('센서 수신 · 위치 · 경로 기록', '''_on_battery|배터리 수신값을 V로 변환
_on_camera|카메라 수신 시각 기록
_on_plan|Nav2 경로를 추려 저장
check_lidar|라이다 멈춤 감지·재시작 유도
pose|현재 위치·방향 조회
volt|배터리 전압 조회
broken|연결이 끊긴 센서 확인
battery_low|배터리 부족 판단
to_pose|좌표를 ROS 위치 형식으로 변환
_pub_path|좌표 목록을 경로로 발행
show_route|예정 경로 표시·이전 기록 초기화
take_plan|갱신된 실시간 경로 가져오기
add_trail|지나온 경로 기록
set_initial_pose|로봇 초기 위치·방향 설정'''),
'server.py': ('서버 연결 · 메시지 송수신', '''message|공통 형식의 메시지 생성
start|서버 통신 스레드 시작
run|서버 연결·끊김 시 재연결
hello|최초 상태 전송·응답 확인
listen|서버 메시지 송수신 처리
put|정상 명령을 대기열에 저장
send|메시지 즉시 전송
ack|명령 수락·거절 응답 전송
event|도착·종료·오류 보고·재전송 등록
path|전송할 경로 데이터 저장'''),
'nav2_keepout.launch.py': ('금지구역 적용 실행', '''generate_launch_description|Nav2·금지구역 노드 실행 설정'''),
'viewer.html': ('지도 · 로봇 · 순찰 경로 화면', '''info|연결 상태 안내 표시
sub|ROS 토픽 구독
points|경로 메시지에서 좌표 추출
px|지도 좌표를 화면 좌표로 변환
makeMapImg|지도 데이터를 이미지로 변환
line|두 점 사이 선 그리기
polyline|여러 점을 연결한 경로 그리기
draw|지도·로봇·경로 화면 갱신
toMap|마우스 좌표를 지도 좌표로 변환
setPose|선택한 초기 위치·방향 전송''')}

# Verify every named Python function except constructors is represented.
for name, (_, data) in DATA.items():
    if not name.endswith('.py'): continue
    path = ROOT / 'members/lee-heeseung/study/slam.py' if name == 'slam.py' else BASE / 'func_jubjub' / name
    expected = [n.name for n in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'))) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name != '__init__']
    actual = [r.split('|')[0] for r in data.splitlines()]
    assert sorted(expected) == sorted(actual), (name, expected, actual)

W, H = 595.28, 841.89
c = canvas.Canvas(str(OUT), pagesize=(W,H))
c.setTitle('JUBJUB 사용자 정의 함수 한눈에 보기')
def txt(x,y,s,size=9,font='KR',color='#203047'):
    c.setFillColor(HexColor(color)); c.setFont(font,size); c.drawString(x,y,s)
def header(page, sub):
    c.setFillColor(HexColor('#132C48')); c.rect(0,H-116,W,116,fill=1,stroke=0)
    txt(30,H-32,'JUBJUB  /  CODE REFERENCE',10,'KRB','#88D7DD')
    txt(30,H-63,'사용자 정의 함수 한눈에 보기',22,'KRB','#FFFFFF')
    txt(30,H-88,sub,10,'KR','#D9E7F1')
    txt(30,29,'범위: study/slam.py + test/2026-12-10-choice',8,color='#66758A')
    txt(W-65,29,f'{page} / 2',9,'KRB')
def card(name,x,y):
    role,data=DATA[name]; rows=[r.split('|') for r in data.splitlines()]
    width=260; height=63+len(rows)*24
    c.setFillColor(HexColor('#F3F6FA')); c.roundRect(x,y-height,width,height,8,fill=1,stroke=0)
    txt(x+12,y-21,name,11,'KRB','#126C79')
    txt(x+12,y-39,role,9,color='#66758A')
    yy=y-61
    for i,(fn,desc) in enumerate(rows):
        txt(x+12,yy,fn+'()',8.5,'KRB')
        txt(x+12,yy-11,desc,8.5)
        yy-=24
    return y-height-14

header(1,'01  이동·복도 탐색과 순찰 판단  |  함수 하나당 기능 하나')
y=card('navigator.py',30,H-134)
y=card('main.py',30,y)
card('slam.py',30,y)
card('jubjub_manager.py',305,H-134)
txt(317,210,'복도 이동 흐름',11,'KRB','#126C79')
for i,s in enumerate(['find_corridor()  복도 찾기','corridor_route()  경유지 계산','go_to()  경유지 순서대로 이동','line()  회전·직선 주행 요청']): txt(317,185-i*24,s,9)
c.showPage()
header(2,'02  센서·서버 통신·화면 표시  |  __init__ 제외, 내부 함수 포함')
y=card('robot_inputs.py',30,H-134)
card('nav2_keepout.launch.py',30,y)
y=card('server.py',305,H-134)
card('viewer.html',305,y)
txt(30,66,'lane·done은 내부 함수입니다. 익명 콜백과 발표 PDF는 목록에서 제외했습니다.',8,color='#66758A')
c.save()
doc=PdfReader(OUT)
assert len(doc.pages)==2
for i,p in enumerate(doc.pages):

    assert '사용자 정의 함수' in p.extract_text()
print(OUT)
print('Verified: 2 pages, all named Python functions covered, Korean text extracted.')


