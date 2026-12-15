// Exercise disable/enable with new instances, without a GNOME session.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../gnome-extension/zoommeetings@local/extension.js', import.meta.url), 'utf8')
    .replace(/^import .*;\n/gm, '')
    .replace('export default class', 'class');
const listeners = new Map();
const files = new Map();
const stateFile = '/project/.state.json';
const folder = '/project/meetings/test';
files.set(stateFile, JSON.stringify({folder, recording: true}));
let id = 0;
const selection = {
    connect(name, callback) { listeners.set(++id, callback); return id; },
    disconnect(key) { listeners.delete(key); },
};
const context = {
    TextDecoder,
    Extension: class {},
    Gio: {DBus: {session: {}}, DBusExportedObject: {wrapJSObject: () => ({export() {}, unexport() {}})},
        File: {new_for_path: path => ({load_contents() {
            if (!files.has(path))
                throw new Error('missing file');
            return [true, new TextEncoder().encode(files.get(path))];
        }})}},
    global: {display: {get_selection: () => selection}},
    Main: {layoutManager: {primaryMonitor: {width: 1920, x: 0, y: 0}},
        uiGroup: {set_child_above_sibling() {}}},
};
vm.runInNewContext(source + '\nglobalThis.Helper = ZoomMeetingsHelper;', context);
function actor() {
    return {visible: false, set_position(x, y) { this.position = [x, y]; }, set_size() {},
        queue_repaint() {}, show() { this.visible = true; }, hide() { this.visible = false; },
        destroy() { this.destroyed = true; this.visible = false; }};
}
function instance() {
    const helper = new context.Helper();
    helper._penOff = () => {};
    helper._timerTick = on => { helper.timerTicking = on; };
    helper._clockTick = on => { helper.clockTicking = on; };
    helper._makeOutline = () => { helper._outline = actor(); };
    helper._makeTimer = () => { helper._timerActor = actor(); };
    helper._makeClock = () => { helper._clockActor = actor(); };
    helper._copied = () => { helper.copied = true; };
    return helper;
}
let helper = instance();
helper.enable();
helper.Copies(`${folder}/copies.jsonl`);
helper.Box(JSON.stringify({canvas: [1920, 1080], visible: true, shapes: {circle: 1},
    state_file: stateFile, folder,
    box: {shape: 'circle', x: 1600, y: 800, h: 150, on: true}}));
helper.Timer(JSON.stringify({timer: {on: true}}));
helper.Clock(JSON.stringify({clock: {on: true}, end: 1234567890}));
// Retain the last positions, including changes made after the D-Bus calls.
helper._box.x = 1400;
helper._c.h = 120;
helper._trun.running = true;
const oldOutline = helper._outline;
helper.disable();
assert.equal(listeners.size, 0);
assert.equal(oldOutline.destroyed, true);
helper = instance();
helper.enable();
assert.equal(listeners.size, 1);
assert.equal(helper._copiesFile, `${folder}/copies.jsonl`);
[...listeners.values()][0]();
assert.equal(helper.copied, true);
assert.equal(helper._box.x, 1400);
assert.equal(helper._outline.visible, true);
assert.equal(helper._c.h, 120);
assert.equal(helper._cend, 1234567890);
assert.equal(helper._clockActor.visible, true);
assert.equal(helper.clockTicking, true);
assert.equal(helper._timerActor.visible, true);
assert.equal(helper.timerTicking, true);
console.log('PASS: unlock restores copies, current layouts and clock/timer ticks while still recording');

// The controller cannot reach the disabled extension during a screen lock.
for (const [label, state] of [
    ['meeting ended while locked', undefined],
    ['another meeting started while locked', JSON.stringify({folder: `${folder}-other`, recording: true})],
    ['state unreadable while locked', 'invalid JSON'],
    ['old snapshot has no state path', JSON.stringify({folder, recording: true})],
]) {
    helper.disable();
    if (label === 'old snapshot has no state path')
        delete helper._cfg.state_file;
    if (state === undefined)
        files.delete(stateFile);
    else
        files.set(stateFile, state);
    helper = instance();
    helper.enable();
    assert.equal(listeners.size, 0, label);
    assert.equal(helper._copiesFile, undefined, label);
    assert.equal(helper._outline, undefined, label);
    assert.equal(helper._clockActor, undefined, label);
    assert.equal(helper._timerActor, undefined, label);
    // A second enable must not resurrect a rejected snapshot even if the state now permits it.
    files.set(stateFile, JSON.stringify({folder, recording: true}));
    helper = instance();
    helper.enable();
    assert.equal(listeners.size, 0, label);
    assert.equal(helper._cfg, undefined, label);
    console.log(`PASS: ${label}: unlock restores nothing and clears the snapshot`);
    helper.Copies(`${folder}/copies.jsonl`);
    helper.Box(JSON.stringify({canvas: [1920, 1080], visible: true, shapes: {circle: 1},
        state_file: stateFile, folder, box: {shape: 'circle', x: 1400, y: 800, h: 150, on: true}}));
    helper.Timer(JSON.stringify({timer: {on: true}}));
    helper.Clock(JSON.stringify({clock: {on: true}, end: 1234567890}));
}

helper._trun.running = true;
helper.disable();
files.set(stateFile, JSON.stringify({folder, recording: false}));
helper = instance();
helper.enable();
assert.equal(listeners.size, 0);
assert.equal(helper._copiesFile, null);
assert.equal(helper._cfg.visible, false);
assert.equal(helper._outline, undefined);
assert.equal(helper._clockActor.visible, true);
assert.equal(helper.clockTicking, true);
assert.equal(helper._timerActor.visible, true);
assert.equal(helper.timerTicking, true);
console.log('PASS: meeting still on, recording off: unlock restores clock and timer, leaving capture and box off');
