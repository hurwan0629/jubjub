// A-02 시연 장소 지도 (실시간 · 지난 순찰). 서버 기준점으로 기존 순찰 지점을 자동 변환해요.
import { useMemo, useState } from 'react';
import { ScrollView, StyleSheet, View } from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';

import type { ManagedPark } from '@/api/types';
import { Button, FilterBar, FilterChip, Header, Text } from '@/components';
import { classroomDemo } from '@/config/classroomDemo';
import { useClassroomRobots, useClassroomRoute, useClassroomDetections } from '@/hooks/useClassroomDemo';
import { usePatrolPath } from '@/hooks/usePatrols';
import { colors, space } from '@/theme';
import { geoToCanvas, isRobotFresh, referenceTargets } from '@/utils/classroomCoordinates';
import { formatTime } from '@/utils/date';
import { loopPath } from '@/utils/route';

import { ClassroomCanvas } from './ClassroomCanvas';
import { errorText, geoOf, pathCoords, patrolHeadline } from './pastPatrol';
import { PastPatrolPanel } from './PastPatrolPanel';
import { usePastPatrol } from './usePastPatrol';

type Props = { park: ManagedPark; onBack: () => void; onEditRoute: () => void };
export function ClassroomMapScreen({ park, onBack, onEditRoute }: Props) {
  const { robots, error, now } = useClassroomRobots(park);
  const [selectedId, setSelectedId] = useState<string>();
  const robot = robots.find((item) => item.id === selectedId) ?? robots[0];
  const { route, error: routeError } = useClassroomRoute(park, robot?.id);
  const markers = route ? referenceTargets(route) : [];
  const { detections } = useClassroomDetections(robot?.id);
  const [layer, setLayer] = useState<'live' | 'past'>('live');
  const pastOn = layer === 'past';
  const past = usePastPatrol(pastOn);
  const planned = useMemo(() => (route ? loopPath(route.points, route.station) : []), [route]);
  const { data: pastPath } = usePatrolPath(pastOn && past.selected?.hasPath ? past.selected.id : undefined, planned);
  const stops = [
    ...(pastPath?.errors ?? []).map((e, i) => ({
      id: `error-${i}`,
      position: geoOf(e),
      label: `${formatTime(new Date(e.time))} ${errorText(e.code)}`,
    })),
    ...(pastPath?.detections ?? [])
      .filter((d) => d.pickupResult === 'failed')
      .map((d) => ({
        id: `detection-${d.id}`,
        position: geoOf(d),
        label: `${formatTime(new Date(d.time))} 못 주움`,
      })),
  ].flatMap(({ position, ...stop }) => (position ? [{ ...stop, position }] : []));
  const outside = markers.some((marker) => !geoToCanvas(park.bounds, classroomDemo, marker.position).inside);
  const robotOutside =
    robot?.lat != null &&
    robot.lng != null &&
    !geoToCanvas(park.bounds, classroomDemo, { latitude: robot.lat, longitude: robot.lng }).inside;
  return (
    <SafeAreaView style={s.screen} edges={['top']}>
      <Header title={`${park.name} · 실내 시연`} onBack={onBack} />
      <FilterBar>
        <FilterChip label="실시간" selected={!pastOn} onPress={() => setLayer('live')} minWidth={104} />
        <FilterChip label="지난 순찰" selected={pastOn} onPress={() => setLayer('past')} minWidth={104} />
      </FilterBar>
      <ClassroomCanvas
        key={classroomDemo.mapId}
        bounds={park.bounds}
        robots={pastOn ? [] : robots}
        selectedRobotId={robot?.id}
        markers={markers}
        detections={pastOn ? [] : detections}
        now={now}
        planned={pastOn ? planned : undefined}
        walked={pastOn ? pathCoords(pastPath) : undefined}
        stops={pastOn ? stops : undefined}
      />
      {pastOn ? (
        <View style={s.pastBadge}>
          <Text variant="12-semibold" color="brandText">
            {patrolHeadline(past.selected, pastPath, past.patrols)}
          </Text>
        </View>
      ) : null}
      {pastOn ? (
        <PastPatrolPanel
          date={past.date}
          today={past.today}
          onDateChange={past.changeDate}
          patrols={past.patrols}
          error={past.error}
          onRetry={past.reload}
          selectedId={past.selected?.id}
          onSelect={past.select}
        />
      ) : (
        <ScrollView style={s.panel} contentContainerStyle={s.panelContent}>
          <Text variant="12-semibold" color="brandText">
            시연용 배경 · 실제 로봇 위치 · 기존 순찰 지점
          </Text>
          {robots.length > 1 && (
            <ScrollView horizontal contentContainerStyle={s.row}>
              {robots.map((item) => (
                <FilterChip
                  key={item.id}
                  label={item.name}
                  selected={robot?.id === item.id}
                  onPress={() => setSelectedId(item.id)}
                />
              ))}
            </ScrollView>
          )}
          {robot ? (
            <Text variant="13-regular">
              {robot.name} · x {robot.slamX?.toFixed(2) ?? '—'}m · y {robot.slamY?.toFixed(2) ?? '—'}m ·{' '}
              {robot.slamX == null || robot.slamY == null
                ? '좌표 미수신'
                : !isRobotFresh(robot, now)
                  ? '연결 지연 · 마지막 위치'
                  : '위치 수신 중'}
            </Text>
          ) : (
            <Text variant="13-regular">배정된 로봇의 위치 수신을 기다리고 있어요.</Text>
          )}
          {(error || routeError) && (
            <Text variant="13-regular" color="error">
              {routeError?.message || error?.message}
            </Text>
          )}
          {route && (
            <Text variant="12-regular" color="textSub">
              S: 분리수거장 · 번호: 순찰 지점 · 빨간 점: 탐지 · 점선: 순찰 순서
            </Text>
          )}
          {(outside || robotOutside) && (
            <Text variant="13-regular" color="error">
              지도 밖 좌표가 있어요. 로봇 지도와 서버 기준점이 같은 지도를 사용하는지 확인해 주세요.
            </Text>
          )}
          <Button size="small" variant="soft" label="기존 순찰 설정 보기" onPress={onEditRoute} />
        </ScrollView>
      )}
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.bg },
  panel: { flexGrow: 0, maxHeight: 220, backgroundColor: colors.card },
  panelContent: { padding: space[16], gap: space[12] },
  row: { flexDirection: 'row', gap: space[8] },
  pastBadge: {
    paddingHorizontal: space[16],
    paddingVertical: space[8],
    backgroundColor: colors.bgBrandSoft,
  },
});
