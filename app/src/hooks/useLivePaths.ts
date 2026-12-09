import { getLivePath } from '@/api/robotProtocol';
import type { LivePath, LivePathPoint } from '@/api/robotProtocol';
import type { AssignedRobot, LatLng } from '@/api/types';

import { useApi } from './useApi';

/** 순찰 중 경로를 다시 불러오는 간격. 로봇은 0.2 m마다 지나간 경로를 보내요. */
const LIVE_PATH_MS = 3000;

/** 순찰 중(working · returning · paused)인 로봇만 경로를 불러와요. 멈춘 동안에도 남은 경로를 보여 줘요. */
export const isPatrolling = (status: AssignedRobot['status'] | undefined) =>
  status === 'working' || status === 'returning' || status === 'paused';

/**
 * A-02 지도 - 실시간: 순찰 중인 로봇들의 지나갈 경로 · 지나간 경로 (GET /robots/{id}/live-path).
 * 못 불러온 로봇은 경로 없이 넘어가요 (지도는 기존처럼 저장된 순찰 경로를 보여 줘요).
 */
export function useLivePaths(robotIds: string[]) {
  const key = robotIds.join(',');
  const { data } = useApi<Record<string, LivePath>>(
    async () => {
      const ids = key ? key.split(',') : [];
      const entries = await Promise.all(
        ids.map((id) =>
          getLivePath(id).then(
            (path) => [id, path] as const,
            () => null,
          ),
        ),
      );
      return Object.fromEntries(entries.filter((entry) => entry !== null));
    },
    [key],
    { refreshMs: key ? LIVE_PATH_MS : undefined },
  );
  return data ?? NONE;
}
const NONE: Record<string, LivePath> = {};

/** 위경도가 있는 점만 지도 좌표로 바꿔요. */
export function livePathCoords(points: LivePathPoint[] | undefined): LatLng[] {
  return (points ?? []).flatMap((p) =>
    p.latitude != null && p.longitude != null ? [{ latitude: p.latitude, longitude: p.longitude }] : [],
  );
}
