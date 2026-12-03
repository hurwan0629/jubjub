/** Full SLAM extent: 9.75 x 10.95 m. Runtime positions use park.bounds only. */
export const classroomDemo = {
  enabled: process.env.EXPO_PUBLIC_CLASSROOM_DEMO_ENABLED !== 'false',
  catalogIds: String(process.env.EXPO_PUBLIC_CLASSROOM_DEMO_CATALOG_ID || '2324')
    .split(',')
    .map((id: string) => id.trim()),
  mapId: 'room-04-registered-no-lockers-v6',
  width: 975,
  height: 1095,
  // SLAM (0, 0)의 도면 전체 범위 내 비율. 지점·분리수거장 데이터와 별개예요.
  startRatio: { fx: 1.19 / 9.75, fy: 9.06 / 10.95 },
  floorplanImage: require('../../assets/classroom-demo/classroom-no-lockers.png'),
  // 원본의 벽 안쪽·사물함 앞면·책상 줄을 room_04의 미터 좌표에 맞춰요.
  imageRegistration: {
    width: 1183,
    height: 1329,
    x: { source: [0, 110, 205, 1085, 1183], target: [0, 56, 108, 865, 975] },
    y: { source: [0, 78, 350.5, 538.5, 725.5, 905.5, 1237, 1329], target: [0, 111, 332, 477, 622, 767, 977, 1095] },
  },
  pollMs: 500,
  animationMs: 450,
};
