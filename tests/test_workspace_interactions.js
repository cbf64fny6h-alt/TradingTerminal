'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const layoutMath = require('../web/workspace_layout.js');

const source = fs.readFileSync(
  path.join(__dirname, '..', 'web', 'app.js'),
  'utf8'
);
const functionStart = source.indexOf(
  '  function setupResizableManualWorkspace()'
);
const functionEnd = source.indexOf(
  '\n\n  function applyManualUiPreferences()',
  functionStart
);
assert.ok(functionStart >= 0 && functionEnd > functionStart);
const functionSource = source.slice(functionStart, functionEnd);

class FakeClassList {
  constructor() {
    this.values = new Set();
  }

  add(...names) {
    names.forEach((name) => this.values.add(name));
  }

  remove(...names) {
    names.forEach((name) => this.values.delete(name));
  }

  contains(name) {
    return this.values.has(name);
  }

  toggle(name, force) {
    const next = force === undefined ? !this.contains(name) : Boolean(force);
    if (next) this.add(name);
    else this.remove(name);
    return next;
  }
}

class FakeNode extends EventTarget {
  constructor(axis = null) {
    super();
    this.attributes = new Map();
    this.capture = null;
    this.classList = new FakeClassList();
    this.dataset = axis ? { resizeAxis: axis } : {};
    this.focusCalls = 0;
    this.rect = {
      left: 100,
      top: 50,
      width: 1220,
      height: 1030,
      right: 1320,
      bottom: 1080
    };
    this.style = {
      setProperty() {}
    };
    this.tabIndex = 0;
  }

  focus() {
    this.focusCalls += 1;
  }

  getBoundingClientRect() {
    return { ...this.rect };
  }

  releasePointerCapture(pointerId) {
    if (this.capture === pointerId) this.capture = null;
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  setPointerCapture(pointerId) {
    this.capture = pointerId;
  }
}

class FakeWindow extends EventTarget {
  constructor() {
    super();
    this.frames = new Map();
    this.frameSequence = 0;
    this.timers = new Map();
    this.timerSequence = 0;
  }

  cancelAnimationFrame(id) {
    this.frames.delete(id);
  }

  clearTimeout(id) {
    this.timers.delete(id);
  }

  flushFrames() {
    const callbacks = [...this.frames.values()];
    this.frames.clear();
    callbacks.forEach((callback) => callback());
  }

  flushTimers() {
    const callbacks = [...this.timers.values()];
    this.timers.clear();
    callbacks.forEach((callback) => callback());
  }

  matchMedia() {
    return { matches: false };
  }

  requestAnimationFrame(callback) {
    this.frameSequence += 1;
    this.frames.set(this.frameSequence, callback);
    return this.frameSequence;
  }

  setTimeout(callback) {
    this.timerSequence += 1;
    this.timers.set(this.timerSequence, callback);
    return this.timerSequence;
  }
}

class FakeDocument extends EventTarget {
  constructor() {
    super();
    this.body = { classList: new FakeClassList() };
    this.hidden = false;
  }
}

class FakeResizeObserver {
  static instances = [];

  constructor(callback) {
    this.callback = callback;
    FakeResizeObserver.instances.push(this);
  }

  observe(target) {
    this.target = target;
  }

  trigger() {
    this.callback([{ target: this.target }]);
  }
}

function event(target, type, values = {}) {
  const dispatched = new Event(type, { cancelable: true });
  Object.entries(values).forEach(([name, value]) => {
    Object.defineProperty(dispatched, name, {
      configurable: true,
      value
    });
  });
  target.dispatchEvent(dispatched);
  return dispatched;
}

const layoutNode = new FakeNode();
const column = new FakeNode('column');
const row = new FakeNode('row');
const center = new FakeNode('both');
const nodes = new Map([
  ['manualLayout', layoutNode],
  ['manualColumnResizeHandle', column],
  ['manualRowResizeHandle', row],
  ['manualCenterResizeHandle', center]
]);
const state = {
  manualLayout: { columnPercent: 64, rowPercent: 66 }
};
const fakeWindow = new FakeWindow();
fakeWindow.ResizeObserver = FakeResizeObserver;
const fakeDocument = new FakeDocument();
const geometry = () => ({
  ...layoutNode.rect,
  paddingLeft: 10,
  paddingRight: 10,
  paddingTop: 10,
  paddingBottom: 10,
  columnGap: 10,
  rowGap: 10,
  leftMinimum: 460,
  rightMinimum: 400,
  topMinimum: 500,
  bottomMinimum: 320
});
const applications = [];
let persistenceCount = 0;
const applyManualLayout = (value) => {
  state.manualLayout = layoutMath.normalizeManualLayout(value);
  applications.push({ ...state.manualLayout });
};
const persistManualUiPreferences = () => {
  persistenceCount += 1;
  return Promise.resolve(null);
};

const setup = new Function(
  '$',
  'state',
  'window',
  'document',
  'manualLayoutGeometry',
  'effectiveManualLayout',
  'layoutLimits',
  'ratiosFromPointer',
  'applyManualLayout',
  'persistManualUiPreferences',
  'DEFAULT_MANUAL_LAYOUT',
  'scheduleManualLayoutPosition',
  'ResizeObserver',
  `'use strict';\n${functionSource}\nreturn setupResizableManualWorkspace;`
)(
  (id) => nodes.get(id) || null,
  state,
  fakeWindow,
  fakeDocument,
  geometry,
  layoutMath.effectiveManualLayout,
  layoutMath.layoutLimits,
  layoutMath.ratiosFromPointer,
  applyManualLayout,
  persistManualUiPreferences,
  layoutMath.DEFAULT_LAYOUT,
  () => {},
  FakeResizeObserver
);

setup();
assert.equal(applications.length, 1);
assert.equal(persistenceCount, 0);
assert.equal(column.tabIndex, 0);
assert.equal(column.attributes.get('aria-hidden'), 'false');
assert.equal(center.tabIndex, -1);
assert.equal(center.attributes.get('aria-hidden'), 'true');

event(column, 'pointerdown', { button: 0, pointerId: 7 });
assert.equal(column.capture, 7);
assert.equal(column.focusCalls, 1);
assert.ok(column.classList.contains('is-active'));
assert.ok(fakeDocument.body.classList.contains('is-resizing-column'));

for (let index = 0; index < 20; index += 1) {
  event(column, 'pointermove', {
    pointerId: 7,
    clientX: 720 + index,
    clientY: 300
  });
}
assert.equal(applications.length, 1, 'moves are coalesced before RAF');
assert.equal(persistenceCount, 0, 'drag does not persist before commit');
fakeWindow.flushFrames();
assert.equal(applications.length, 2, 'one RAF applies the newest pointer');
assert.equal(state.manualLayout.rowPercent, 66);

event(column, 'pointerup', { pointerId: 99 });
assert.equal(persistenceCount, 0, 'a foreign pointer cannot commit');
event(column, 'pointerup', { pointerId: 7 });
assert.equal(persistenceCount, 1);
assert.equal(column.capture, null);
assert.ok(!column.classList.contains('is-active'));
assert.ok(!fakeDocument.body.classList.contains('is-resizing-column'));
event(column, 'lostpointercapture', { pointerId: 7 });
assert.equal(persistenceCount, 1, 'lost capture cannot double-persist');

const beforeKeyboard = applications.length;
event(row, 'keydown', {
  key: 'ArrowDown',
  shiftKey: true
});
assert.equal(applications.length, beforeKeyboard + 1);
assert.equal(persistenceCount, 1);
event(row, 'keyup', { key: 'ArrowDown' });
assert.equal(persistenceCount, 2, 'keyup flushes the debounced change');
fakeWindow.flushTimers();
assert.equal(persistenceCount, 2, 'a cleared timer cannot double-persist');

state.manualLayout = { columnPercent: 58, rowPercent: 71 };
event(center, 'dblclick');
assert.deepEqual(state.manualLayout, layoutMath.DEFAULT_LAYOUT);
assert.equal(persistenceCount, 3);

event(center, 'pointerdown', { button: 0, pointerId: 12 });
event(center, 'pointermove', {
  pointerId: 12,
  clientX: 800,
  clientY: 650
});
event(fakeWindow, 'blur');
assert.equal(persistenceCount, 4);
assert.ok(!fakeDocument.body.classList.contains('is-resizing-both'));

layoutNode.rect.width = 850;
FakeResizeObserver.instances[0].trigger();
assert.ok(layoutNode.classList.contains('is-stacked'));
assert.equal(column.tabIndex, -1);
assert.equal(column.attributes.get('aria-hidden'), 'true');
event(column, 'pointerdown', { button: 0, pointerId: 13 });
assert.equal(column.capture, null);

const savedWhileStacked = { ...state.manualLayout };
layoutNode.rect.width = 1220;
FakeResizeObserver.instances[0].trigger();
assert.ok(!layoutNode.classList.contains('is-stacked'));
assert.equal(column.tabIndex, 0);
assert.deepEqual(state.manualLayout, savedWhileStacked);

layoutNode.rect.width = 950;
FakeResizeObserver.instances[0].trigger();
state.manualLayout = { columnPercent: 64, rowPercent: 66 };
const beforeBoundaryKey = applications.length;
const beforeBoundaryPersist = persistenceCount;
event(column, 'keydown', { key: 'ArrowRight', shiftKey: false });
event(column, 'keyup', { key: 'ArrowRight' });
assert.equal(
  applications.length,
  beforeBoundaryKey,
  'a key against the effective boundary must not apply a fake change'
);
assert.equal(persistenceCount, beforeBoundaryPersist);
assert.deepEqual(
  state.manualLayout,
  { columnPercent: 64, rowPercent: 66 },
  'responsive clamping must not overwrite the saved wide-layout preference'
);

process.stdout.write('workspace interaction vectors: OK\n');
