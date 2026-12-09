/* global __dirname */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const point = (latitude, longitude) => ({ latitude, longitude });
const ahead = [point(1, 2), point(3, 4)];
const full = [point(98, 98), point(99, 99)];
const trail = [point(0, 0), point(0.2, 0.1)];
const saved = {
  points: [{ id: '1', name: 'A', position: point(99, 99) }],
  station: point(98, 98),
  robotId: '7',
  robotName: 'Jubbot',
  position: point(1, 1),
};
function renderMap(indoor, route, past = false) {
  const jsx = (type, props) => ({ type, props });
  const components = Object.fromEntries(
    ['Button', 'FilterBar', 'FilterChip', 'Header', 'Icon', 'ParkMap', 'Text'].map((name) => [name, name]),
  );
  const dependencies = {
    'react/jsx-runtime': { jsx, jsxs: jsx },
    react: {
      useState: (v) => [past && v === 'live' ? 'past' : v, () => {}],
      useMemo: (fn) => fn(),
      useRef: () => ({}),
      useCallback: (fn) => fn,
    },
    'react-native': {
      View: 'View',
      Pressable: 'Pressable',
      ScrollView: 'ScrollView',
      StyleSheet: { create: (s) => s },
    },
    'react-native-safe-area-context': { SafeAreaView: 'SafeAreaView' },
    '@react-navigation/native': { useFocusEffect: () => {} },
    '@/components': components,
    '@/hooks/useClassroomDemo': {
      useClassroomDemoPark: () => null,
      useClassroomRobots: () => ({ robots: [{ id: '7', status: 'working' }] }),
      useClassroomRoute: () => ({ route: saved }),
      useClassroomDetections: () => ({ detections: [] }),
    },
    '@/hooks/useLivePaths': {
      useLivePaths: () => ({ 7: { route: full, plan: route, trail } }),
      livePathCoords: (p) => p ?? [],
    },
    '@/hooks/useMap': {
      useSavedRouteMap: () => ({
        data: { routes: [saved], stations: [], detections: [], updatedAt: '2026-12-08T00:00:00Z' },
      }),
    },
    '@/hooks/usePatrols': { usePatrolPath: () => ({ data: { points: trail, errors: [], detections: [] } }) },
    '@/theme': { colors: { brand: 'blue', textSub: 'gray' }, space: {}, radius: {}, layout: {} },
    '@/icons': { icons: {} },
    '@/config/classroomDemo': { classroomDemo: {} },
    '@/utils/classroomCoordinates': { referenceTargets: () => [], isRobotFresh: () => true },
    '@/utils/date': { formatTime: () => '' },
    '@/utils/route': { loopPath: () => [point(98, 98), point(99, 99)] },
  };
  const output = {};
  const file = indoor ? 'map/ClassroomMapScreen.tsx' : 'MapScreen.tsx';
  vm.runInNewContext(
    ts.transpileModule(fs.readFileSync(__dirname + '/../src/screens/' + file, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
    }).outputText,
    {
      exports: output,
      require: (name) => {
        if (dependencies[name]) return dependencies[name];
        if (name.endsWith('/usePastPatrol'))
          return { usePastPatrol: () => ({ patrols: [], selected: { id: '42', hasPath: true } }) };
        if (name.endsWith('/pastPatrol')) return { pathCoords: () => trail, patrolHeadline: () => '' };
        if (name === './ClassroomCanvas') return { ClassroomCanvas: 'ClassroomCanvas' };
        return { MapRefreshArea: 'MapRefreshArea' };
      },
    },
  );
  let tree = indoor ? output.ClassroomMapScreen({ park: {} }) : output.MapScreen({ navigation: {} });
  if (!indoor) tree = tree.type(tree.props);
  function find(node) {
    if (!node || typeof node !== 'object') return;
    if (node.type === (indoor ? 'ClassroomCanvas' : 'ParkMap')) return node.props;
    for (const child of [node.props?.children].flat(Infinity)) {
      const found = find(child);
      if (found) return found;
    }
  }
  return find(tree);
}
for (const indoor of [true, false]) {
  test(
    (indoor ? 'indoor' : 'outdoor') + ' live map shows both routes and an unnamed robot position, without trail',
    () => {
      const map = renderMap(indoor, ahead);
      if (indoor) {
        assert.deepEqual(map.planned, ahead);
        assert.deepEqual(map.patrolRoute, full);
        assert.equal(map.walked, undefined);
        assert.equal(map.robots[0].id, '7');
      } else {
        assert.deepEqual(map.routes[0].coords, full);
        assert.deepEqual(map.routes[1].coords, ahead);
        assert.notEqual(map.routes[0].color, map.routes[1].color);
        assert.equal(map.routes.length, 2);
        const robot = map.markers.find((marker) => marker.kind === 'robot');
        assert.ok(robot);
        assert.equal(robot.label, undefined);
        assert.equal(robot.showLabel, false);
      }
      const empty = renderMap(indoor, []);
      if (indoor) assert.equal(empty.planned.length, 0);
      else {
        assert.equal(empty.routes.length, 1);
        assert.deepEqual(empty.routes[0].coords, full);
      }
    },
  );
  test((indoor ? 'indoor' : 'outdoor') + ' past patrol still shows recorded trail', () => {
    const map = renderMap(indoor, ahead, true);
    if (indoor) {
      assert.deepEqual(map.walked, trail);
      assert.equal(map.planned, undefined);
      assert.equal(map.patrolRoute, undefined);
    } else {
      assert.deepEqual(map.routes[0].coords, trail);
      assert.equal(map.routes[0].solid, true);
    }
  });
}
