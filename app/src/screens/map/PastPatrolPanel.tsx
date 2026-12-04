// A-02 지도 - 지난 순찰: 아래 시트 (날짜 이동 + 그날 순찰 목록). 실외 공원 지도와 실내 시연 지도가 같이 써요.
import { useState } from 'react';
import { Pressable, ScrollView, StyleSheet, View } from 'react-native';
import type { StyleProp, ViewStyle } from 'react-native';

import type { PatrolSummary } from '@/api/types';
import { Badge, Button, Icon, Text } from '@/components';
import { icons } from '@/icons';
import { colors, layout, radius, softShadow, space } from '@/theme';
import { formatTime } from '@/utils/date';

import { addDays, dateLabel, patrolMeta, RESULT_BADGE, startOfDay } from './pastPatrol';
import { PatrolDateSheet } from './PatrolDateSheet';

type Props = {
  date: Date;
  today: Date;
  onDateChange: (date: Date) => void;
  patrols: PatrolSummary[] | undefined;
  error?: Error;
  onRetry: () => void;
  selectedId?: string;
  onSelect: (id: string) => void;
  style?: StyleProp<ViewStyle>;
};

export function PastPatrolPanel({
  date,
  today,
  onDateChange,
  patrols,
  error,
  onRetry,
  selectedId,
  onSelect,
  style,
}: Props) {
  const [picking, setPicking] = useState(false);
  const isToday = startOfDay(date).getTime() >= startOfDay(today).getTime();

  return (
    <View style={[s.sheet, style]}>
      <View style={s.handle} />
      <View style={s.dateRow}>
        <Pressable
          style={s.dateButton}
          onPress={() => onDateChange(addDays(date, -1))}
          accessibilityRole="button"
          accessibilityLabel="전날"
        >
          <Icon source={icons.datePrev} size={20} />
        </Pressable>
        <Text variant="17-bold" style={s.dateText}>
          {dateLabel(date, today)}
        </Text>
        <Pressable
          style={[s.dateButton, isToday ? s.off : null]}
          onPress={() => onDateChange(addDays(date, 1))}
          disabled={isToday}
          accessibilityRole="button"
          accessibilityLabel="다음 날"
        >
          <Icon source={icons.dateNext} size={20} />
        </Pressable>
        <Pressable
          style={s.dateButton}
          onPress={() => setPicking(true)}
          accessibilityRole="button"
          accessibilityLabel="달력에서 날짜 고르기"
        >
          <Icon source={icons.calendar} size={20} />
        </Pressable>
      </View>

      {error && !patrols ? (
        <View style={s.empty}>
          <Text variant="13-regular" color="error">
            {error.message}
          </Text>
          <Button size="small" variant="soft" label="다시 불러오기" onPress={onRetry} />
        </View>
      ) : !patrols ? (
        <View style={s.empty}>
          <Text variant="13-regular" color="textSub">
            순찰 기록을 불러오고 있어요
          </Text>
        </View>
      ) : patrols.length === 0 ? (
        <View style={s.empty}>
          <Text variant="15-bold">이 날은 순찰이 없었어요</Text>
          <Text variant="13-regular" color="textSub">
            날짜를 바꿔서 다른 날 순찰을 볼 수 있어요
          </Text>
        </View>
      ) : (
        <>
          <Text variant="13-medium" color="textSub">
            순찰 {patrols.length}회 · 누르면 경로를 보여 줘요
          </Text>
          <ScrollView style={s.list} contentContainerStyle={s.listContent}>
            {patrols.map((p) => {
              const selected = p.id === selectedId;
              const badge = RESULT_BADGE[p.result];
              return (
                <Pressable
                  key={p.id}
                  style={[s.row, selected ? s.rowOn : null]}
                  onPress={() => onSelect(p.id)}
                  accessibilityRole="button"
                  accessibilityState={{ selected }}
                  accessibilityLabel={`${formatTime(new Date(p.startedAt))} 순찰, ${badge.label}, ${patrolMeta(p)}`}
                >
                  <Text variant="16-bold">{formatTime(new Date(p.startedAt))}</Text>
                  <View style={s.badge}>
                    <Badge label={badge.label} tone={badge.tone} />
                  </View>
                  <Text variant="13-regular" color="textSub" style={s.meta} numberOfLines={1}>
                    {patrolMeta(p)}
                  </Text>
                  <Icon source={icons.chevronRight} size={18} />
                </Pressable>
              );
            })}
          </ScrollView>
        </>
      )}

      <PatrolDateSheet
        key={`${picking}`}
        visible={picking}
        value={date}
        today={today}
        onClose={() => setPicking(false)}
        onPick={(d) => {
          setPicking(false);
          onDateChange(d);
        }}
      />
    </View>
  );
}

const s = StyleSheet.create({
  sheet: {
    backgroundColor: colors.card,
    borderTopLeftRadius: radius[20],
    borderTopRightRadius: radius[20],
    paddingHorizontal: space[16],
    paddingTop: 10,
    paddingBottom: space[16],
    gap: 10,
    ...softShadow,
  },
  handle: { alignSelf: 'center', width: 36, height: 4, borderRadius: 2, backgroundColor: colors.border },
  dateRow: { flexDirection: 'row', alignItems: 'center', gap: space[4] },
  dateButton: {
    width: layout.touchMin,
    height: layout.touchMin,
    borderRadius: 12,
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: colors.bgBrandSoft,
  },
  off: { opacity: 0.35 },
  dateText: { flex: 1, textAlign: 'center' },
  empty: { alignItems: 'center', gap: 6, paddingVertical: space[24] },
  list: { maxHeight: 196 },
  listContent: { gap: space[8] },
  row: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    minHeight: 56,
    paddingHorizontal: 14,
    borderRadius: 14,
    borderWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.card,
  },
  rowOn: { backgroundColor: colors.bgSelected, borderColor: colors.brand, borderWidth: 2 },
  badge: { justifyContent: 'center' },
  meta: { flex: 1 },
});
