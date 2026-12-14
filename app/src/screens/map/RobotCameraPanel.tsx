import { useState, type ReactNode } from 'react';
import { Image, ScrollView, StyleSheet, View } from 'react-native';

import type { DebugFrame } from '@/api/robotProtocol';
import { Icon, Text } from '@/components';
import { icons } from '@/icons';
import type { Tone } from '@/theme';
import { colors, radius, softShadow, space, tones } from '@/theme';
import { formatTime } from '@/utils/date';

const PHASE_META: Record<string, { label: string; tone: Tone }> = {
  patrolling: { label: '순찰 주행 중', tone: 'done' },
  approaching: { label: '쓰레기 접근 중', tone: 'brand' },
  confirming: { label: '정지 재확인 중', tone: 'brand' },
  picking: { label: '수거 진행 중', tone: 'brand' },
  side_retry: { label: '대각선 재시도 중', tone: 'warn' },
  lidar_recovering: { label: '라이다 복구 중', tone: 'warn' },
  returning: { label: '홈 복귀 중', tone: 'brand' },
  sorting_bins: { label: '분리배출 중', tone: 'brand' },
  paused: { label: '일시정지', tone: 'warn' },
  error: { label: '로봇 오류', tone: 'error' },
  idle: { label: '대기 중', tone: 'neutral' },
};

const MATERIAL_LABEL: Record<string, string> = {
  plastic: '플라스틱',
  can: '캔',
  glass: '유리',
  general: '일반',
};

type Props = {
  robotName?: string;
  robotStatus?: string;
  batteryFallback?: number | null;
  frame: DebugFrame | null;
  connected: boolean;
  miniMap: ReactNode;
};

type BufferState = {
  front: 0 | 1;
  slots: [string | null, string | null];
  latest: string | null;
};

/** 4Hz Base64 프레임 교체 시 Android fade/디코딩 깜빡임을 막는 더블버퍼 이미지 뷰. */
function LiveCameraImage({ uri }: { uri: string }) {
  const [buf, setBuf] = useState<BufferState>(() => ({
    front: 0,
    slots: [uri, null],
    latest: uri,
  }));

  let state = buf;
  if (uri !== buf.latest) {
    const back: 0 | 1 = buf.front === 0 ? 1 : 0;
    const nextSlots: [string | null, string | null] = back === 0 ? [uri, buf.slots[1]] : [buf.slots[0], uri];
    state = { front: buf.front, slots: nextSlots, latest: uri };
    setBuf(state);
  }

  const handleLoad = (slotIndex: 0 | 1) => {
    setBuf((prev) => {
      if (prev.front === slotIndex || prev.slots[slotIndex] !== prev.latest) return prev;
      return { ...prev, front: slotIndex };
    });
  };

  return (
    <>
      {state.slots[0] ? (
        <Image
          source={{ uri: state.slots[0] }}
          style={[StyleSheet.absoluteFill, s.camImage, { zIndex: state.front === 0 ? 2 : 1 }]}
          resizeMode="stretch"
          fadeDuration={0}
          onLoad={() => handleLoad(0)}
        />
      ) : null}
      {state.slots[1] ? (
        <Image
          source={{ uri: state.slots[1] }}
          style={[StyleSheet.absoluteFill, s.camImage, { zIndex: state.front === 1 ? 2 : 1 }]}
          resizeMode="stretch"
          fadeDuration={0}
          onLoad={() => handleLoad(1)}
        />
      ) : null}
    </>
  );
}

export function RobotCameraPanel({ robotName, robotStatus, batteryFallback, frame, connected, miniMap }: Props) {
  const phaseKey = frame?.phase ?? (robotStatus === 'error' ? 'error' : 'idle');
  const meta = PHASE_META[phaseKey] ?? PHASE_META.idle;
  const tone = tones[meta.tone];

  const imgW = frame?.image_width || 640;
  const imgH = frame?.image_height || 360;
  const tracks = frame?.tracks ?? [];
  const activeId = frame?.active_track_id ?? null;

  const telemetry = frame?.telemetry;
  const voltage = telemetry?.battery_voltage ?? batteryFallback ?? null;
  const batteryText = voltage != null ? `${voltage.toFixed(2)} V` : '--';
  const batteryTone: Tone = voltage != null ? (voltage < 10.0 ? 'error' : voltage < 10.3 ? 'warn' : 'done') : 'neutral';

  const lidarText = telemetry?.lidar_healthy === true ? '정상' : telemetry?.lidar_healthy === false ? '복구 중' : '--';
  const lidarTone: Tone =
    telemetry?.lidar_healthy === true ? 'done' : telemetry?.lidar_healthy === false ? 'error' : 'neutral';

  const servoText = telemetry?.servo_ready === true ? '준비됨' : telemetry?.servo_ready === false ? '대기' : '--';
  const servoTone: Tone =
    telemetry?.servo_ready === true ? 'done' : telemetry?.servo_ready === false ? 'warn' : 'neutral';

  const updatedText = frame?.occurred_at ? formatTime(new Date(frame.occurred_at)) : null;

  return (
    <ScrollView style={s.scroll} contentContainerStyle={s.content}>
      {/* 1. 상단: 실시간 카메라 + YOLO bbox 오버레이 */}
      <View style={s.card}>
        <View style={s.camWrap}>
          {frame?.jpeg ? (
            <LiveCameraImage uri={`data:image/jpeg;base64,${frame.jpeg}`} />
          ) : (
            <View style={s.camEmpty}>
              <Icon source={icons.radio} size={24} />
              <Text variant="14-semibold" color="textSub">
                {connected ? '로봇 카메라 프레임 대기 중' : '실시간 스트림 연결 중…'}
              </Text>
              <Text variant="12-regular" color="textDisabled">
                로봇이 연결되면 실시간 화면이 표시돼요.
              </Text>
            </View>
          )}

          <View style={s.camTopBar}>
            <View style={s.livePill}>
              <View style={[s.dot, { backgroundColor: frame ? colors.done : colors.warn }]} />
              <Text variant="11-bold" color="card">
                {robotName ? `${robotName} · ` : ''}
                {frame ? `LIVE ${updatedText ?? ''}` : '대기'}
              </Text>
            </View>
            <View style={s.livePill}>
              <Text variant="11-bold" color="card">
                탐지 {tracks.length}개
              </Text>
            </View>
          </View>

          {frame?.jpeg
            ? tracks.map((t) => {
                const [x1, y1, x2, y2] = t.bbox;
                const left = Math.max(0, Math.min(100, (x1 / imgW) * 100));
                const top = Math.max(0, Math.min(100, (y1 / imgH) * 100));
                const width = Math.max(2, Math.min(100 - left, ((x2 - x1) / imgW) * 100));
                const height = Math.max(2, Math.min(100 - top, ((y2 - y1) / imgH) * 100));
                const isActive = activeId !== null && t.track_id === activeId;
                const matLabel = MATERIAL_LABEL[t.class_name] ?? t.class_name;
                return (
                  <View
                    key={t.track_id}
                    pointerEvents="none"
                    style={[
                      s.bbox,
                      {
                        left: `${left}%`,
                        top: `${top}%`,
                        width: `${width}%`,
                        height: `${height}%`,
                        borderColor: isActive ? colors.brand : colors.done,
                      },
                    ]}
                  >
                    <View style={[s.bboxTag, { backgroundColor: isActive ? colors.brand : colors.done }]}>
                      <Text variant="10-bold" color="card" numberOfLines={1}>
                        {isActive ? '★ ' : ''}ID {t.track_id} · {matLabel} {Math.round(t.confidence * 100)}%
                        {t.depth_m > 0 ? ` · ${t.depth_m.toFixed(2)}m` : ''}
                      </Text>
                    </View>
                  </View>
                );
              })
            : null}
        </View>
      </View>

      {/* 2. 중간: 상태 바 + track_id + 디바이스 헬스 */}
      <View style={[s.card, s.statusBox]}>
        <View style={s.phaseRow}>
          <View style={[s.phaseBadge, { backgroundColor: colors[tone.bg] }]}>
            <Text variant="12-bold" color={tone.fg}>
              {meta.label}
            </Text>
          </View>
          <View style={s.trackPill}>
            <Text variant="12-semibold" color="text">
              {activeId !== null ? `대상 #${activeId}` : '대상 없음'}
            </Text>
          </View>
        </View>

        <Text variant="13-regular" color="textSub">
          {frame?.phase_detail || '실시간 로봇 상태가 여기에 표시돼요.'}
        </Text>

        <View style={s.deviceRow}>
          <View style={s.deviceCard}>
            <Text variant="11-medium" color="textSub">
              배터리
            </Text>
            <Text variant="13-bold" color={tones[batteryTone].fg}>
              {batteryText}
            </Text>
          </View>
          <View style={s.deviceCard}>
            <Text variant="11-medium" color="textSub">
              라이다
            </Text>
            <Text variant="13-bold" color={tones[lidarTone].fg}>
              {lidarText}
            </Text>
          </View>
          <View style={s.deviceCard}>
            <Text variant="11-medium" color="textSub">
              로봇팔 서보
            </Text>
            <Text variant="13-bold" color={tones[servoTone].fg}>
              {servoText}
            </Text>
          </View>
        </View>
      </View>

      {/* 3. 하단: 미니 지도 + 전역/TEB 경로 */}
      <View style={s.card}>
        <View style={s.mapHead}>
          <Text variant="13-bold">미니 지도 · 경로</Text>
          <View style={s.legend}>
            <View style={s.legendItem}>
              <View style={[s.swatch, { backgroundColor: colors.patrolRoute }]} />
              <Text variant="11-medium" color="textSub">
                전역 경로
              </Text>
            </View>
            <View style={s.legendItem}>
              <View style={[s.swatch, { backgroundColor: colors.navPlan }]} />
              <Text variant="11-medium" color="textSub">
                TEB 계획
              </Text>
            </View>
          </View>
        </View>
        <View style={s.miniMapBox}>{miniMap}</View>
      </View>
    </ScrollView>
  );
}

const s = StyleSheet.create({
  scroll: { flex: 1, backgroundColor: colors.bg },
  content: { padding: space[12], gap: space[12], paddingBottom: space[24] },
  card: {
    backgroundColor: colors.card,
    borderRadius: radius[16],
    borderWidth: 1,
    borderColor: colors.border,
    overflow: 'hidden',
    ...softShadow,
  },
  camWrap: {
    width: '100%',
    aspectRatio: 16 / 9,
    backgroundColor: colors.bgPhoto,
    position: 'relative',
    overflow: 'hidden',
  },
  camImage: { width: '100%', height: '100%' },
  camEmpty: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    gap: space[8],
    paddingHorizontal: space[16],
  },
  camTopBar: {
    position: 'absolute',
    zIndex: 10,
    top: space[8],
    left: space[8],
    right: space[8],
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  livePill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: colors.overlay,
    paddingHorizontal: space[8],
    paddingVertical: 4,
    borderRadius: radius.pill,
  },
  dot: { width: 7, height: 7, borderRadius: radius.pill },
  bbox: {
    position: 'absolute',
    zIndex: 8,
    borderWidth: 2,
    borderRadius: 6,
  },
  bboxTag: {
    position: 'absolute',
    top: -18,
    left: -2,
    paddingHorizontal: 5,
    paddingVertical: 1,
    borderRadius: 4,
  },
  statusBox: { padding: space[12], gap: space[8] },
  phaseRow: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', gap: space[8] },
  phaseBadge: { paddingHorizontal: space[12], paddingVertical: 5, borderRadius: radius.pill },
  trackPill: {
    paddingHorizontal: space[8],
    paddingVertical: 4,
    borderRadius: 8,
    backgroundColor: colors.bg,
    borderWidth: 1,
    borderColor: colors.border,
  },
  deviceRow: { flexDirection: 'row', gap: space[8] },
  deviceCard: {
    flex: 1,
    backgroundColor: colors.bg,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: colors.border,
    padding: space[8],
    gap: 2,
  },
  mapHead: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: space[12],
    paddingTop: space[12],
    paddingBottom: space[8],
  },
  legend: { flexDirection: 'row', gap: space[12] },
  legendItem: { flexDirection: 'row', alignItems: 'center', gap: 4 },
  swatch: { width: 12, height: 3, borderRadius: radius.pill },
  miniMapBox: {
    height: 220,
    marginHorizontal: space[12],
    marginBottom: space[12],
    borderRadius: 12,
    overflow: 'hidden',
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.map,
  },
});
