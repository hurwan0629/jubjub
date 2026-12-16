import { useIsFocused } from '@react-navigation/native';
import { useEffect, useState } from 'react';
import { AppState, ScrollView, StyleSheet, View } from 'react-native';

import { Button, FilterChip, Text } from '@/components';
import { useRobotCamera } from '@/hooks/useRobotCamera';
import { colors, space } from '@/theme';

import { CameraStream } from './CameraStream';

type Props = { robots: { id: string; name: string }[]; selectedId?: string; onSelect?: (id: string) => void };

export function RobotCameraPanel({ robots, selectedId, onSelect }: Props) {
  const focused = useIsFocused();
  const [foreground, setForeground] = useState(AppState.currentState === 'active');
  const [localId, setLocalId] = useState<string>();
  useEffect(() => {
    const subscription = AppState.addEventListener('change', (state) => setForeground(state === 'active'));
    return () => subscription.remove();
  }, []);
  const robot = robots.find((item) => item.id === (selectedId ?? localId)) ?? robots[0];
  return (
    <View style={s.root}>
      <ScrollView horizontal style={s.selector} contentContainerStyle={s.row}>
        {robots.map((item) => (
          <FilterChip
            key={item.id}
            label={item.name}
            selected={item.id === robot?.id}
            onPress={() => {
              setLocalId(item.id);
              onSelect?.(item.id);
            }}
          />
        ))}
      </ScrollView>
      {!robot ? (
        <View style={s.notice}>
          <Text variant="15-bold">연결할 로봇이 없어요</Text>
        </View>
      ) : focused && foreground ? (
        <CameraFeed key={robot.id} robotId={robot.id} />
      ) : (
        <View style={s.notice}>
          <Text variant="13-regular">카메라가 일시 정지됐어요</Text>
        </View>
      )}
    </View>
  );
}

function CameraFeed({ robotId }: { robotId: string }) {
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const { url, error } = useRobotCamera(robotId, attempt);
  return (
    <View style={s.feed}>
      {error || failed ? (
        <View style={s.notice}>
          <Text variant="15-bold">영상을 불러오지 못했어요</Text>
          <Text variant="13-regular" color="textSub">
            {error || '로봇 카메라와 네트워크 연결을 확인해 주세요.'}
          </Text>
          <Button
            label="다시 연결"
            onPress={() => {
              setFailed(false);
              setAttempt((value) => value + 1);
            }}
          />
        </View>
      ) : url ? (
        <CameraStream key={`${robotId}:${attempt}`} url={url} onError={() => setFailed(true)} />
      ) : (
        <View style={s.notice}>
          <Text variant="13-regular">카메라 연결 중…</Text>
        </View>
      )}
    </View>
  );
}
const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: colors.bg },
  feed: { flex: 1, backgroundColor: colors.bgPhoto },
  selector: { flexGrow: 0 },
  row: { padding: space[16], gap: space[8] },
  notice: { flex: 1, alignItems: 'center', justifyContent: 'center', padding: space[24], gap: space[12] },
});
