// ZoomMeetings helper. Wayland doesn't let ordinary programs raise windows or draw over the screen,
// so this exposes D-Bus methods the meeting tools call:
//   FocusByTitle(title)  bring a window (matched by title) to the front
//   Box(json)            the corner camera box while presenting: a 1px #ccc outline on the host's real
//                        screen exactly where OBS puts the host's camera (OBS's screen capture picks the
//                        outline up, so it is also the border attendees see). Over the outline:
//                          drag          move it (snaps to the edges when close)
//                          scroll        bigger / smaller, down to a smallest size (never disappears)
//                          Shift+scroll  circle -> tall -> wide -> square
//                        Every change is sent back as the BoxChanged(json) signal; tools/box_sync.py
//                        moves the camera in OBS to match and remembers it.
//   Pen(kind)            "red" pen or "yellow" highlighter on/off (Page Up / Page Down). While on,
//                        the pointer is a red or yellow pen; drag with the left button to draw. The ink stays
//                        until a scroll up/down (wipes it, pen stays on) or the pen goes off. Esc, any Shift+key,
//                        right-click, pressing the wheel, the same key again, or 2 min unused turns it off.
//   Timer(json)          the meeting timer: a dark pill counting down on the host's screen (OBS's screen capture
//                        picks it up, so attendees see it too while the host presents). Over it:
//                          drag          move it (snaps to the edges when close)
//                          click         start / pause
//                          right-click   back to the set time
//                          scroll        bigger / smaller, down to a smallest size (never disappears)
//                          Shift+scroll  a minute more / less (also while it runs)
//                        Amber for the last TIMER_WARN_S seconds; past zero it blinks, turns red and counts
//                        the overrun (+1:23). Changes go back as TimerChanged(json); tools/box_sync.py saves them.
//   TimerKey()           timer on / off (no longer on a key; the clock replaced it).
//   Clock(json)          the meeting clock: #fff hour ticks and a minute hand with a faint shadow,
//                        nothing else; the minute hand is the real time and the heavier tick marks the end. Quiet
//                        on purpose so it stays visible without drawing attention: no seconds, no
//                        colours, nothing happens at the end. Sits above the camera box and moves with it
//                        ("docked"); drag it away and it stays put, drag it back next to the box and it docks
//                        again; scroll over it for bigger / smaller. Clock('') returns its state as JSON.
//                        Changes go back as ClockChanged(json); tools/box_sync.py saves them.
//   ClockKey()           Shift+Page Down: clock on / off.
//   Copies(file)         while a meeting is on the record: every text the host copies (Ctrl+C, right-click
//                        Copy, Zoom's "Copy link") goes into file, one JSON line each: time, app, text. Copies a
//                        password manager marks as secret are skipped; the same text twice running is noted once.
//                        Wayland lets no ordinary program watch the clipboard, the shell can. Copies('') = stop.
// Box, timer and clock coordinates are OBS canvas pixels (1920x1080), which map onto the primary monitor.
import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE = `<node><interface name="org.local.ZoomMeetings">
  <method name="FocusByTitle"><arg type="s" direction="in" name="title"/><arg type="b" direction="out" name="found"/></method>
  <method name="Pen"><arg type="s" direction="in" name="kind"/><arg type="s" direction="out" name="now"/></method>
  <method name="Box"><arg type="s" direction="in" name="json"/></method>
  <signal name="BoxChanged"><arg type="s" name="json"/></signal>
  <method name="Timer"><arg type="s" direction="in" name="json"/></method>
  <method name="TimerKey"><arg type="b" direction="out" name="on"/></method>
  <signal name="TimerChanged"><arg type="s" name="json"/></signal>
  <method name="Clock"><arg type="s" direction="in" name="json"/><arg type="s" direction="out" name="now"/></method>
  <method name="ClockKey"><arg type="b" direction="out" name="on"/></method>
  <signal name="ClockChanged"><arg type="s" name="json"/></signal>
  <method name="Copies"><arg type="s" direction="in" name="file"/></method>
</interface></node>`;

const INKS = {   // width is a share of the screen height; ink stays until a scroll or the pen goes off, then fades
    red: {rgba: [0.86, 0.08, 0.08, 0.95], width: 0.0075, fadeMs: 500, pointer: [0.86, 0.08, 0.08]},
    yellow: {rgba: [1.0, 0.86, 0.0, 0.38], width: 0.03, fadeMs: 600, pointer: [1.0, 0.86, 0.0]},
};
const IDLE_OFF_MS = 120000;   // backstop: a pen left unused this long switches itself off (and wipes its ink)
const OUTLINE = [0.8, 0.8, 0.8, 1];   // #ccc
const STEP = 1.12;            // one scroll notch = 12% bigger / smaller
const TIMER_ASPECT = 2.6;     // pill width / height
const TIMER_WARN_S = 120;     // amber for the last two minutes
const TIMER_DEFAULT = {canvas: [1920, 1080], margin: 24, min_h: 40, max_h: 360,
    timer: {x: 1920 - 24 - 234, y: 56, h: 90, minutes: 10, on: false}};   // y clears the top bar
const TIMER_TEXT = {idle: [1, 1, 1, 0.85], run: [1, 1, 1, 1], paused: [1, 1, 1, 0.55],
    warn: [1, 0.72, 0, 1], over: [0.96, 0.26, 0.22, 1]};
const TIMER_BAR = [0.78, 0.34, 0.18, 0.95];   // #C7572F, the voice meter's rust
// The clock's look is kept in step with tools/clock_face.py, which draws the copy OBS puts on the camera.
const CLOCK_DEFAULT = {canvas: [1920, 1080], margin: 24, min_h: 48, max_h: 360,
    clock: {h: 96, docked: true, dx: -96, dy: -108, x: 1920 - 24 - 96, y: 56, on: true}};
const CLOCK_LINE = [1, 1, 1, 0.9];       // #fff, a touch see-through
const CLOCK_SHADOW = [0, 0, 0, 0.28];    // faint, so the white still reads over light pages
const CLOCK_SHADOW_W = 1.7;              // shadow width as a multiple of the line it sits behind
const CLOCK_REPAINT_S = 10;

// One scroll notch as +1 / -1 (0 while a smooth scroll is still building up); holder keeps the remainder.
function scrollStep(event, holder) {
    const dir = event.get_scroll_direction();
    let step = 0;
    switch (dir) {
    case Clutter.ScrollDirection.UP: step = 1; break;
    case Clutter.ScrollDirection.DOWN: step = -1; break;
    case Clutter.ScrollDirection.LEFT: step = 1; break;
    case Clutter.ScrollDirection.RIGHT: step = -1; break;
    case Clutter.ScrollDirection.SMOOTH: {
        const [dx, dy] = event.get_scroll_delta();
        holder._acc = (holder._acc ?? 0) - (Math.abs(dy) >= Math.abs(dx) ? dy : dx);
        if (Math.abs(holder._acc) >= 1) {
            step = Math.sign(holder._acc);
            holder._acc -= step;
        }
        break;
    }
    }
    return {step, sideways: dir === Clutter.ScrollDirection.LEFT || dir === Clutter.ScrollDirection.RIGHT};
}

function roundedRect(cr, x, y, w, h, r) {
    cr.newSubPath();
    cr.arc(x + w - r, y + r, r, -Math.PI / 2, 0);
    cr.arc(x + w - r, y + h - r, r, 0, Math.PI / 2);
    cr.arc(x + r, y + h - r, r, Math.PI / 2, Math.PI);
    cr.arc(x + r, y + r, r, Math.PI, 1.5 * Math.PI);
    cr.closePath();
}

// Hour ticks, a heavier tick at the end time, and the minute hand (the real time). nowS / endS: unix seconds.
function paintClock(cr, size, nowS, endS) {
    const r = size / 2;
    const now = GLib.DateTime.new_from_unix_local(Math.floor(nowS));
    const end = GLib.DateTime.new_from_unix_local(Math.floor(endS));
    const angle = m => (m * 6 - 90) * Math.PI / 180;
    const ray = (a, from, to, width) => [Math.cos(a) * from, Math.sin(a) * from, Math.cos(a) * to, Math.sin(a) * to, width];
    const strokes = [];
    for (let q = 0; q < 12; q++) {   // the quarters longer
        const quarter = q % 3 === 0;
        strokes.push(ray(angle(q * 5), r * (quarter ? 0.72 : 0.80), r * 0.92, size * (quarter ? 0.05 : 0.03)));
    }
    strokes.push(ray(angle(end.get_minute() + end.get_second() / 60), r * 0.70, r * 0.95, size * 0.075));
    strokes.push(ray(angle(now.get_minute() + now.get_second() / 60), 0, r * 0.82, size * 0.075));
    cr.translate(r, r);
    cr.setLineCap(Cairo.LineCap.ROUND);
    for (const shadow of [true, false]) {
        const k = shadow ? CLOCK_SHADOW_W : 1;
        cr.setSourceRGBA(...(shadow ? CLOCK_SHADOW : CLOCK_LINE));
        for (const [x1, y1, x2, y2, w] of strokes) {
            cr.moveTo(x1, y1);
            cr.lineTo(x2, y2);
            cr.setLineWidth(w * k);
            cr.stroke();
        }
        cr.arc(0, 0, size * 0.05 * k, 0, 2 * Math.PI);    // the hub
        cr.fill();
    }
}

function timerText(ms) {      // 12:34 counting down, then +0:05 over time
    const s = ms > 0 ? Math.ceil(ms / 1000) : Math.floor(-ms / 1000);
    const sign = ms <= 0 && s > 0 ? '+' : '';
    return `${sign}${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// GNOME creates a new extension instance after unlocking. Keep meeting data across that gap.
let meetingState = null;

function currentMeeting(snapshot) {
    const cfg = snapshot._cfg;
    if (!cfg?.state_file || !cfg.folder)
        return null;
    try {
        const [ok, contents] = Gio.File.new_for_path(cfg.state_file).load_contents(null);
        const state = ok && JSON.parse(new TextDecoder().decode(contents));
        return state.folder === cfg.folder ? state : null;
    } catch (_e) {
        return null;
    }
}

export default class ZoomMeetingsHelper extends Extension {
    enable() {
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, '/org/local/ZoomMeetings');
        const saved = meetingState;
        meetingState = null;
        const state = saved && currentMeeting(saved);
        if (state) {
            Object.assign(this, saved);
            if (state.recording === true) {
                this.Copies(this._copiesFile || '');
            } else {
                this.Copies('');
                this._cfg = {...this._cfg, visible: false};
            }
            this._layoutBox();
            this._layoutTimer();
            this._layoutClock();
        }
    }

    disable() {
        meetingState = {
            _copiesFile: this._copiesFile, _lastCopy: this._lastCopy,
            _cfg: this._cfg, _box: this._box,
            _tcfg: this._tcfg, _t: this._t, _trun: this._trun,
            _ccfg: this._ccfg, _c: this._c, _cend: this._cend,
        };
        this._penOff();
        this._dragGrab?.dismiss();
        this._dragGrab = null;
        this._outline?.destroy();
        this._outline = null;
        this._timerTick(false);
        this._tgrab?.dismiss();
        this._tgrab = null;
        this._timerActor?.destroy();
        this._timerActor = null;
        this._clockTick(false);
        this._cgrab?.dismiss();
        this._cgrab = null;
        this._clockActor?.destroy();
        this._clockActor = null;
        this.Copies('');
        this._dbus?.unexport();
        this._dbus = null;
    }

    FocusByTitle(title) {
        for (const actor of global.get_window_actors()) {
            const win = actor.get_meta_window();
            if ((win.get_title() ?? '').includes(title)) {
                if (win.minimized)
                    win.unminimize();
                win.activate(global.get_current_time());
                return true;
            }
        }
        return false;
    }

    // ---- camera box outline ------------------------------------------------------------------
    Box(json) {
        this._cfg = JSON.parse(json);
        this._box = {...this._cfg.box};
        this._layoutBox();
        this._layoutClock();
    }

    _aspect(shape) {
        return this._cfg.shapes[shape];
    }

    _scale() {   // stage pixels per canvas pixel
        return Main.layoutManager.primaryMonitor.width / this._cfg.canvas[0];
    }

    _layoutBox() {
        const show = this._cfg?.visible && this._box?.on;
        if (!show) {
            this._outline?.hide();
            return;
        }
        if (!this._outline)
            this._makeOutline();
        const mon = Main.layoutManager.primaryMonitor, k = this._scale(), b = this._box;
        this._outline.set_position(Math.round(mon.x + b.x * k), Math.round(mon.y + b.y * k));
        this._outline.set_size(Math.round(b.h * this._aspect(b.shape) * k), Math.round(b.h * k));
        this._outline.queue_repaint();
        this._outline.show();
        Main.uiGroup.set_child_above_sibling(this._outline, null);
        if (this._overlay)
            Main.uiGroup.set_child_above_sibling(this._overlay, null);
    }

    _makeOutline() {
        const o = new St.DrawingArea({reactive: true});
        o.connect('repaint', a => {
            const cr = a.get_context();
            const sw = a.get_width(), sh = a.get_height();
            cr.setSourceRGBA(...OUTLINE);
            cr.setLineWidth(1);
            if (this._box.shape === 'circle') {
                cr.save();
                cr.translate(sw / 2, sh / 2);
                cr.scale((sw - 1) / 2, (sh - 1) / 2);
                cr.arc(0, 0, 1, 0, 2 * Math.PI);
                cr.restore();
            } else {
                const r = Math.min(this._cfg.radius * sw, sw / 2, sh / 2);
                const x0 = 0.5, y0 = 0.5, x1 = sw - 0.5, y1 = sh - 0.5;
                cr.newSubPath();
                cr.arc(x1 - r, y0 + r, r, -Math.PI / 2, 0);
                cr.arc(x1 - r, y1 - r, r, 0, Math.PI / 2);
                cr.arc(x0 + r, y1 - r, r, Math.PI / 2, Math.PI);
                cr.arc(x0 + r, y0 + r, r, Math.PI, 1.5 * Math.PI);
                cr.closePath();
            }
            cr.stroke();
            cr.$dispose();
        });
        o.connect('button-press-event', (_a, event) => {
            if (event.get_button() === Clutter.BUTTON_PRIMARY) {
                const [px, py] = event.get_coords();
                this._drag = {px, py, x: this._box.x, y: this._box.y};
                this._dragGrab = global.stage.grab(o);
            }
            return Clutter.EVENT_STOP;
        });
        o.connect('motion-event', (_a, event) => {
            if (!this._drag)
                return Clutter.EVENT_PROPAGATE;
            const [ex, ey] = event.get_coords(), k = this._scale(), d = this._drag;
            this._moveTo(d.x + (ex - d.px) / k, d.y + (ey - d.py) / k);
            this._changed(false);
            return Clutter.EVENT_STOP;
        });
        o.connect('button-release-event', () => {
            if (!this._drag)
                return Clutter.EVENT_STOP;
            this._drag = null;
            this._dragGrab?.dismiss();
            this._dragGrab = null;
            this._snap();
            this._changed(true);
            return Clutter.EVENT_STOP;
        });
        o.connect('scroll-event', (_a, event) => {
            if (event.is_pointer_emulated())
                return Clutter.EVENT_STOP;
            const {step, sideways} = scrollStep(event, this);
            if (!step)
                return Clutter.EVENT_STOP;
            if (sideways || (event.get_state() & Clutter.ModifierType.SHIFT_MASK))
                this._cycleShape(step);
            else
                this._resize(step);
            this._changed(true);
            return Clutter.EVENT_STOP;
        });
        Main.uiGroup.add_child(o);
        this._outline = o;
    }

    _moveTo(x, y) {
        const [W, H] = this._cfg.canvas, b = this._box, w = b.h * this._aspect(b.shape);
        b.x = Math.min(Math.max(x, 0), W - w);
        b.y = Math.min(Math.max(y, 0), H - b.h);
        this._layoutBox();
        this._layoutClock();        // a docked clock moves with the box
    }

    _snap() {
        const [W, H] = this._cfg.canvas, m = this._cfg.margin, b = this._box, w = b.h * this._aspect(b.shape);
        let {x, y} = b;
        if (x < 2 * m)
            x = m;
        else if (W - (x + w) < 2 * m)
            x = W - w - m;
        if (y < 2 * m)
            y = m;
        else if (H - (y + b.h) < 2 * m)
            y = H - b.h - m;
        this._moveTo(x, y);
    }

    // New shape/height, keeping the corner nearest the screen's edge where it is.
    _reshape(shape, h) {
        const [W, H] = this._cfg.canvas, b = this._box;
        const oldW = b.h * this._aspect(b.shape);
        const right = b.x + oldW / 2 > W / 2, bottom = b.y + b.h / 2 > H / 2;
        h = Math.min(h, H, W / this._aspect(shape));
        const w = h * this._aspect(shape);
        const x = right ? b.x + oldW - w : b.x, y = bottom ? b.y + b.h - h : b.y;
        b.shape = shape;
        b.h = h;
        this._moveTo(x, y);
    }

    _resize(step) {
        // stops at the smallest size: scrolling never makes it disappear
        const h = Math.max(this._box.h * STEP ** step, this._cfg.min_h);
        if (h !== this._box.h)
            this._reshape(this._box.shape, h);
    }

    _cycleShape(step) {
        const order = this._cfg.order, b = this._box;
        const next = order[(order.indexOf(b.shape) + step + order.length) % order.length];
        const area = b.h * b.h * this._aspect(b.shape);       // keep roughly the same size
        this._reshape(next, Math.max(Math.sqrt(area / this._aspect(next)), this._cfg.min_h));
    }

    _changed(done) {
        this._dbus?.emit_signal('BoxChanged', new GLib.Variant('(s)', [JSON.stringify({...this._box, done})]));
    }

    // ---- meeting timer -----------------------------------------------------------------------
    Timer(json) {
        const cfg = JSON.parse(json);
        this._tcfg = {...TIMER_DEFAULT, ...cfg};
        this._t = {...TIMER_DEFAULT.timer, ...cfg.timer};
        if (cfg.reset || !this._trun)
            this._trun = {running: false, leftMs: this._t.minutes * 60000, endAt: 0};
        this._layoutTimer();
    }

    TimerKey() {
        if (!this._t)
            this.Timer('{}');
        this._t.on = !this._t.on;
        this._layoutTimer();
        this._timerChanged(true);
        return this._t.on;
    }

    _timerLeft() {   // ms left; negative once past zero
        const r = this._trun;
        return r.running ? r.endAt - GLib.get_monotonic_time() / 1000 : r.leftMs;
    }

    _timerScale() {
        return Main.layoutManager.primaryMonitor.width / this._tcfg.canvas[0];
    }

    _layoutTimer() {
        if (!this._t?.on) {
            this._timerActor?.hide();
            this._timerTick(false);
            return;
        }
        if (!this._timerActor)
            this._makeTimer();
        const mon = Main.layoutManager.primaryMonitor, k = this._timerScale(), t = this._t;
        this._timerActor.set_position(Math.round(mon.x + t.x * k), Math.round(mon.y + t.y * k));
        this._timerActor.set_size(Math.round(t.h * TIMER_ASPECT * k), Math.round(t.h * k));
        this._timerActor.queue_repaint();
        this._timerActor.show();
        Main.uiGroup.set_child_above_sibling(this._timerActor, null);
        if (this._overlay)
            Main.uiGroup.set_child_above_sibling(this._overlay, null);
        this._timerTick(this._trun.running);
    }

    _makeTimer() {
        const a = new St.DrawingArea({reactive: true});
        a.connect('repaint', area => this._paintTimer(area));
        a.connect('button-press-event', (_a, event) => {
            if (event.get_button() === Clutter.BUTTON_SECONDARY) {
                this._timerReset();
            } else if (event.get_button() === Clutter.BUTTON_PRIMARY) {
                const [px, py] = event.get_coords();
                this._tdrag = {px, py, x: this._t.x, y: this._t.y, moved: false};
                this._tgrab = global.stage.grab(a);
            }
            return Clutter.EVENT_STOP;
        });
        a.connect('motion-event', (_a, event) => {
            const d = this._tdrag;
            if (!d)
                return Clutter.EVENT_PROPAGATE;
            const [ex, ey] = event.get_coords(), k = this._timerScale();
            d.moved ||= Math.hypot(ex - d.px, ey - d.py) > 4;    // a small wobble is still a click
            if (d.moved) {
                this._timerMoveTo(d.x + (ex - d.px) / k, d.y + (ey - d.py) / k);
                this._timerChanged(false);
            }
            return Clutter.EVENT_STOP;
        });
        a.connect('button-release-event', () => {
            const d = this._tdrag;
            if (!d)
                return Clutter.EVENT_STOP;
            this._tdrag = null;
            this._tgrab?.dismiss();
            this._tgrab = null;
            if (d.moved) {
                this._timerSnap();
                this._timerChanged(true);
            } else {
                this._timerToggle();
            }
            return Clutter.EVENT_STOP;
        });
        a.connect('scroll-event', (_a, event) => {
            if (event.is_pointer_emulated())
                return Clutter.EVENT_STOP;
            const {step, sideways} = scrollStep(event, this._tscroll ??= {});
            if (!step)
                return Clutter.EVENT_STOP;
            if (sideways || (event.get_state() & Clutter.ModifierType.SHIFT_MASK))
                this._timerMinutes(step);
            else
                this._timerResize(step);
            this._timerChanged(true);
            return Clutter.EVENT_STOP;
        });
        Main.uiGroup.add_child(a);
        this._timerActor = a;
    }

    _paintTimer(a) {
        const cr = a.get_context(), w = a.get_width(), h = a.get_height();
        const r = this._trun, left = this._timerLeft(), total = this._t.minutes * 60000;
        const started = r.running || left !== total;
        roundedRect(cr, 0.5, 0.5, w - 1, h - 1, h * 0.3);
        cr.setSourceRGBA(0.07, 0.07, 0.08, 0.78);
        cr.fillPreserve();
        cr.setSourceRGBA(...OUTLINE);
        cr.setLineWidth(1);
        cr.stroke();
        if (started) {                // time used: a thin bar along the bottom
            const inset = h * 0.3, used = Math.min(Math.max(1 - left / total, 0), 1);
            cr.setSourceRGBA(...TIMER_BAR);
            cr.rectangle(inset, h * 0.82, (w - 2 * inset) * used, Math.max(2, h * 0.045));
            cr.fill();
        }
        let color = TIMER_TEXT.idle;
        if (left <= 0)
            color = TIMER_TEXT.over;
        else if (started && left <= TIMER_WARN_S * 1000)
            color = TIMER_TEXT.warn;
        else if (r.running)
            color = TIMER_TEXT.run;
        else if (started)
            color = TIMER_TEXT.paused;
        const text = timerText(left);
        cr.selectFontFace('DejaVu Sans', Cairo.FontSlant.NORMAL, Cairo.FontWeight.BOLD);  // equal-width digits
        cr.setFontSize(h * 0.56);
        let ext = cr.textExtents(text);
        if (ext.width > w * 0.8) {    // long overruns (+12:34) shrink to fit
            cr.setFontSize(h * 0.56 * w * 0.8 / ext.width);
            ext = cr.textExtents(text);
        }
        cr.setSourceRGBA(...color);
        cr.moveTo((w - ext.width) / 2 - ext.xBearing, (h * 0.9 - ext.height) / 2 - ext.yBearing);
        cr.showText(text);
        cr.$dispose();
    }

    _timerTick(on) {
        if (on && !this._tick) {
            this._tick = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
                const left = this._timerLeft();
                if (this._lastLeft > 0 && left <= 0)
                    this._timerFlash();
                this._lastLeft = left;
                this._timerActor?.queue_repaint();
                return GLib.SOURCE_CONTINUE;
            });
        } else if (!on && this._tick) {
            GLib.source_remove(this._tick);
            this._tick = 0;
        }
    }

    _timerFlash() {
        const a = this._timerActor;
        a.remove_all_transitions();
        a.ease({opacity: 70, duration: 220, mode: Clutter.AnimationMode.EASE_IN_OUT_QUAD,
            repeatCount: 5, autoReverse: true, onStopped: () => (a.opacity = 255)});
    }

    _timerToggle() {
        const r = this._trun, now = GLib.get_monotonic_time() / 1000;
        if (r.running) {
            r.leftMs = r.endAt - now;
            r.running = false;
        } else {
            r.endAt = now + r.leftMs;
            r.running = true;
            this._lastLeft = r.leftMs;
        }
        this._timerTick(r.running);
        this._timerActor.queue_repaint();
    }

    _timerReset() {
        this._trun = {running: false, leftMs: this._t.minutes * 60000, endAt: 0};
        this._timerTick(false);
        this._timerActor.queue_repaint();
    }

    _timerMinutes(step) {
        const t = this._t, r = this._trun;
        const minutes = Math.min(Math.max(t.minutes + step, 1), 180);
        const d = (minutes - t.minutes) * 60000;
        t.minutes = minutes;
        if (r.running)
            r.endAt += d;
        else
            r.leftMs += d;
        this._timerActor.queue_repaint();
    }

    _timerMoveTo(x, y) {
        const [W, H] = this._tcfg.canvas, t = this._t, w = t.h * TIMER_ASPECT;
        t.x = Math.min(Math.max(x, 0), W - w);
        t.y = Math.min(Math.max(y, 0), H - t.h);
        this._layoutTimer();
    }

    _timerSnap() {
        const [W, H] = this._tcfg.canvas, m = this._tcfg.margin, t = this._t, w = t.h * TIMER_ASPECT;
        let {x, y} = t;
        if (x < 2 * m)
            x = m;
        else if (W - (x + w) < 2 * m)
            x = W - w - m;
        if (y < 2 * m)
            y = m;
        else if (H - (y + t.h) < 2 * m)
            y = H - t.h - m;
        this._timerMoveTo(x, y);
    }

    // Bigger / smaller, keeping the corner nearest the screen's edge where it is.
    _timerResize(step) {
        const [W, H] = this._tcfg.canvas, t = this._t;
        const h = Math.min(Math.max(t.h * STEP ** step, this._tcfg.min_h), this._tcfg.max_h);   // never scrolls away
        const oldW = t.h * TIMER_ASPECT, w = h * TIMER_ASPECT;
        const right = t.x + oldW / 2 > W / 2, bottom = t.y + t.h / 2 > H / 2;
        const x = right ? t.x + oldW - w : t.x, y = bottom ? t.y + t.h - h : t.y;
        t.h = h;
        this._timerMoveTo(x, y);
    }

    _timerChanged(done) {
        this._dbus?.emit_signal('TimerChanged', new GLib.Variant('(s)', [JSON.stringify({...this._t, done})]));
    }

    // ---- meeting clock ------------------------------------------------------------------------
    Clock(json) {
        if (json) {
            const {clock, end, ...rest} = JSON.parse(json);
            this._ccfg = {...CLOCK_DEFAULT, ...this._ccfg, ...rest};
            this._c = {...CLOCK_DEFAULT.clock, ...this._c, ...clock};
            if (end)
                this._cend = end;
            this._layoutClock();
        }
        return JSON.stringify({...this._c, ...this._clockPos(), end: this._cend ?? 0,
            shown: Boolean(this._clockActor?.visible)});
    }

    ClockKey() {
        if (!this._c)
            this.Clock('{}');
        this._c.on = !this._c.on;
        this._layoutClock();
        this._clockChanged(true);
        return this._c.on;
    }

    _clockScale() {
        return Main.layoutManager.primaryMonitor.width / (this._ccfg ?? CLOCK_DEFAULT).canvas[0];
    }

    _boxRect() {     // the camera box in canvas pixels, or null before the first Box()
        const b = this._box;
        return b && this._cfg ? {x: b.x, y: b.y, w: b.h * this._aspect(b.shape), h: b.h} : null;
    }

    _clockPos() {    // where the clock is in canvas pixels: docked = above the box's right edge
        const c = this._c ?? CLOCK_DEFAULT.clock, [W, H] = (this._ccfg ?? CLOCK_DEFAULT).canvas, b = this._boxRect();
        let {x, y} = c;
        if (c.docked && b) {
            x = b.x + b.w + c.dx;
            y = b.y + c.dy;
        }
        return {x: Math.min(Math.max(x, 0), W - c.h), y: Math.min(Math.max(y, 0), H - c.h)};
    }

    _layoutClock() {
        if (!this._c?.on || !this._cend) {
            this._clockActor?.hide();
            this._clockTick(false);
            return;
        }
        if (!this._clockActor)
            this._makeClock();
        const mon = Main.layoutManager.primaryMonitor, k = this._clockScale(), p = this._clockPos();
        const s = Math.round(this._c.h * k);
        this._clockActor.set_position(Math.round(mon.x + p.x * k), Math.round(mon.y + p.y * k));
        this._clockActor.set_size(s, s);
        this._clockActor.queue_repaint();
        this._clockActor.show();
        Main.uiGroup.set_child_above_sibling(this._clockActor, null);
        for (const above of [this._overlay, this._pointer]) {   // a pen in use stays on top
            if (above)
                Main.uiGroup.set_child_above_sibling(above, null);
        }
        this._clockTick(true);
    }

    _makeClock() {
        const a = new St.DrawingArea({reactive: true});
        a.connect('repaint', area => {
            const cr = area.get_context();
            paintClock(cr, area.get_width(), GLib.get_real_time() / 1e6, this._cend);
            cr.$dispose();
        });
        a.connect('button-press-event', (_a, event) => {
            if (event.get_button() === Clutter.BUTTON_PRIMARY) {
                const [px, py] = event.get_coords();
                this._cdrag = {px, py, ...this._clockPos()};
                this._cgrab = global.stage.grab(a);
            }
            return Clutter.EVENT_STOP;
        });
        a.connect('motion-event', (_a, event) => {
            const d = this._cdrag;
            if (!d)
                return Clutter.EVENT_PROPAGATE;
            const [ex, ey] = event.get_coords(), k = this._clockScale();
            Object.assign(this._c, {docked: false, x: d.x + (ex - d.px) / k, y: d.y + (ey - d.py) / k});
            this._layoutClock();
            this._clockChanged(false);
            return Clutter.EVENT_STOP;
        });
        a.connect('button-release-event', () => {
            if (!this._cdrag)
                return Clutter.EVENT_STOP;
            this._cdrag = null;
            this._cgrab?.dismiss();
            this._cgrab = null;
            this._clockDock();
            this._clockChanged(true);
            return Clutter.EVENT_STOP;
        });
        a.connect('scroll-event', (_a, event) => {
            if (event.is_pointer_emulated())
                return Clutter.EVENT_STOP;
            const {step} = scrollStep(event, this._cscroll ??= {});
            if (step) {
                this._clockResize(step);
                this._clockChanged(true);
            }
            return Clutter.EVENT_STOP;
        });
        Main.uiGroup.add_child(a);
        this._clockActor = a;
    }

    // Let go next to the box (within half a clock): docked, so it follows the box. Anywhere else: stays put.
    _clockDock() {
        const c = this._c, p = this._clockPos(), b = this._boxRect();
        Object.assign(c, p, {docked: false});
        if (!b)
            return;
        const gx = Math.max(b.x - (p.x + c.h), p.x - (b.x + b.w), 0);
        const gy = Math.max(b.y - (p.y + c.h), p.y - (b.y + b.h), 0);
        if (Math.hypot(gx, gy) <= c.h / 2)
            Object.assign(c, {docked: true, dx: p.x - (b.x + b.w), dy: p.y - b.y});
    }

    // Bigger / smaller, keeping its bottom-right corner where it is.
    _clockResize(step) {
        const c = this._c, cfg = this._ccfg;
        const h = Math.min(Math.max(c.h * STEP ** step, cfg.min_h), cfg.max_h), d = c.h - h;
        Object.assign(c, {h, dx: c.dx + d, dy: c.dy + d, x: c.x + d, y: c.y + d});
        this._layoutClock();
    }

    _clockTick(on) {
        if (on && !this._ctick) {
            this._ctick = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, CLOCK_REPAINT_S, () => {
                this._clockActor?.queue_repaint();
                return GLib.SOURCE_CONTINUE;
            });
        } else if (!on && this._ctick) {
            GLib.source_remove(this._ctick);
            this._ctick = 0;
        }
    }

    _clockChanged(done) {
        this._dbus?.emit_signal('ClockChanged', new GLib.Variant('(s)', [JSON.stringify({...this._c, done})]));
    }

    // ---- pen and highlighter: a see-through layer catches the mouse; drag to draw -------------
    Pen(kind) {
        if (!INKS[kind])
            return this._overlay ? this._ink : '';
        if (this._overlay && this._ink === kind) {
            this._penOff();
            return '';
        }
        this._ink = kind;
        if (this._overlay)
            this._pointer?.queue_repaint();     // switched pens: recolour the pointer, keep the ink
        else if (!this._penOn())
            return '';
        this._bumpIdle();
        return kind;
    }

    _penOn() {
        const overlay = new St.Widget({reactive: true, can_focus: true, x: 0, y: 0,
            width: global.stage.width, height: global.stage.height});
        Main.uiGroup.add_child(overlay);
        Main.uiGroup.set_child_above_sibling(overlay, null);
        const grab = Main.pushModal(overlay, {actionMode: Shell.ActionMode.NONE});
        this._overlay = overlay;
        this._grab = grab;
        try {
            // GNOME 50 has no Grab.get_seat_state(); older shells use it to report a refused grab
            if (grab.get_seat_state && (grab.get_seat_state() & Clutter.GrabState.POINTER) === 0)
                throw new Error('pointer grab refused');
            this._penSetup(overlay);
        } catch (e) {
            // An error must release the input grab so this overlay cannot lock the desktop.
            // Whatever goes wrong, give the mouse and keyboard back.
            logError(e, 'ZoomMeetings pen');
            Main.popModal(grab);
            overlay.destroy();
            this._overlay = null;
            this._grab = null;
            return false;
        }
        return true;
    }

    _penSetup(overlay) {
        this._stroke = null;
        this._strokes = [];
        this._penSince = GLib.get_monotonic_time();
        // The pointer itself shows which pen is on, as a red or yellow pen
        if (Meta.Cursor)            // GNOME 46
            global.display.set_cursor(Meta.Cursor.CROSSHAIR);
        else                        // GNOME 50: the pointer shape belongs to the actor under it
            overlay.set_cursor_type(Clutter.CursorType.NONE);
        this._pointer = this._newPointer();
        this._movePointer(...global.get_pointer());

        overlay.connect('button-press-event', (_a, event) => {
            if (event.get_button() !== Clutter.BUTTON_PRIMARY) {
                this._penOff();
                return Clutter.EVENT_STOP;
            }
            this._stroke = this._newStroke(INKS[this._ink]);
            this._strokes.push(this._stroke);
            this._addPoint(this._stroke, ...event.get_coords());
            this._bumpIdle();
            return Clutter.EVENT_STOP;
        });
        overlay.connect('motion-event', (_a, event) => {
            const [x, y] = event.get_coords();
            this._movePointer(x, y);
            if (this._stroke)
                this._addPoint(this._stroke, x, y);
            return Clutter.EVENT_STOP;
        });
        overlay.connect('button-release-event', () => {
            this._stroke = null;        // the ink stays until a scroll or the pen goes off
            this._bumpIdle();
            return Clutter.EVENT_STOP;
        });
        overlay.connect('scroll-event', (_a, event) => {
            // scrolling up or down wipes the ink and keeps the pen on; sideways (wheel tilt) is left alone
            const dir = event.get_scroll_direction();
            let up = dir === Clutter.ScrollDirection.UP || dir === Clutter.ScrollDirection.DOWN;
            if (dir === Clutter.ScrollDirection.SMOOTH) {
                const [dx, dy] = event.get_scroll_delta();
                up = Math.abs(dy) > Math.abs(dx);
            }
            if (up)
                this._wipe();
            this._bumpIdle();
            return Clutter.EVENT_STOP;
        });
        overlay.connect('key-press-event', (_a, event) => {
            // ignore the key that turned the pen on still being held (auto-repeat)
            if (GLib.get_monotonic_time() - this._penSince < 400000)
                return Clutter.EVENT_STOP;
            const k = event.get_key_symbol();
            const shift = event.get_state() & Clutter.ModifierType.SHIFT_MASK;
            if (k === Clutter.KEY_Escape || shift)
                this._penOff();
            else if (k === Clutter.KEY_Page_Up || k === Clutter.KEY_Prior)
                this.Pen('red');
            else if (k === Clutter.KEY_Page_Down || k === Clutter.KEY_Next)
                this.Pen('yellow');
            return Clutter.EVENT_STOP;
        });
    }

    _bumpIdle() {
        if (this._idle)
            GLib.source_remove(this._idle);
        this._idle = GLib.timeout_add(GLib.PRIORITY_DEFAULT, IDLE_OFF_MS, () => {
            this._idle = 0;
            this._penOff();
            return GLib.SOURCE_REMOVE;
        });
    }

    _penOff() {
        if (this._idle)
            GLib.source_remove(this._idle);
        this._idle = 0;
        if (!this._overlay)
            return;
        this._wipe();
        Main.popModal(this._grab);
        this._grab = null;
        this._overlay.destroy();
        this._overlay = null;
        this._pointer?.destroy();
        this._pointer = null;
        if (Meta.Cursor)            // on GNOME 50 the crosshair goes with the overlay
            global.display.set_cursor(Meta.Cursor.DEFAULT);
    }

    _newStroke(ink) {
        const area = new St.DrawingArea({reactive: false, x: 0, y: 0,
            width: global.stage.width, height: global.stage.height});
        area._points = [];
        area._ink = ink;
        area.connect('repaint', a => {
            const cr = a.get_context();
            const pts = a._points;
            if (pts.length > 0) {
                cr.setSourceRGBA(...a._ink.rgba);
                cr.setLineWidth(Math.max(3, global.stage.height * a._ink.width));
                cr.setLineCap(Cairo.LineCap.ROUND);
                cr.setLineJoin(Cairo.LineJoin.ROUND);
                cr.moveTo(pts[0][0], pts[0][1]);
                if (pts.length === 1)
                    cr.lineTo(pts[0][0] + 0.1, pts[0][1]);
                // smooth: curve through the midpoints between samples
                for (let i = 1; i < pts.length - 1; i++) {
                    const [x, y] = pts[i], [nx, ny] = pts[i + 1];
                    cr.curveTo(x, y, x, y, (x + nx) / 2, (y + ny) / 2);
                }
                if (pts.length > 1)
                    cr.lineTo(...pts[pts.length - 1]);
                cr.stroke();
            }
            cr.$dispose();
        });
        Main.uiGroup.add_child(area);
        Main.uiGroup.set_child_above_sibling(area, null);
        if (this._overlay)        // keep the input-catching layer on top, and the pen pointer above it
            Main.uiGroup.set_child_above_sibling(this._overlay, null);
        if (this._pointer)
            Main.uiGroup.set_child_above_sibling(this._pointer, null);
        return area;
    }

    _newPointer() {
        // a pen drawn in the current ink's colour, nib at the bottom-left corner where the ink lands
        const s = Math.round(global.stage.height * 0.034);
        const pen = new St.DrawingArea({reactive: false, width: s, height: s});
        pen.connect('repaint', a => {
            const cr = a.get_context();
            cr.setLineCap(Cairo.LineCap.ROUND);
            cr.moveTo(s * 0.24, s * 0.76);
            cr.lineTo(s * 0.86, s * 0.14);
            cr.setSourceRGBA(0, 0, 0, 0.85);       // dark edge so yellow shows on white pages
            cr.setLineWidth(s * 0.30);
            cr.strokePreserve();
            cr.setSourceRGBA(...INKS[this._ink].pointer, 1);
            cr.setLineWidth(s * 0.20);
            cr.stroke();
            cr.moveTo(0, s);                        // the nib
            cr.lineTo(s * 0.108, s * 0.708);
            cr.lineTo(s * 0.292, s * 0.892);
            cr.closePath();
            cr.setSourceRGBA(0, 0, 0, 0.9);
            cr.fill();
            cr.$dispose();
        });
        pen._size = s;
        Main.uiGroup.add_child(pen);
        Main.uiGroup.set_child_above_sibling(pen, null);
        return pen;
    }

    _movePointer(x, y) {
        this._pointer?.set_position(Math.round(x), Math.round(y) - this._pointer._size);
    }

    _wipe() {
        for (const area of this._strokes ?? []) {
            area.ease({opacity: 0, duration: area._ink.fadeMs, mode: Clutter.AnimationMode.EASE_OUT_QUAD,
                onComplete: () => area.destroy()});
        }
        this._strokes = [];
        this._stroke = null;
    }

    _addPoint(area, x, y) {
        const last = area._points[area._points.length - 1];
        if (last && Math.abs(last[0] - x) < 1 && Math.abs(last[1] - y) < 1)
            return;
        area._points.push([x, y]);
        area.queue_repaint();
    }

    // ---- copies: what the host copies while a meeting is on the record --------------------------
    Copies(file) {
        this._copiesFile = file || null;
        const selection = global.display.get_selection();
        if (file && !this._copiesId) {
            this._copiesId = selection.connect('owner-changed', (sel, type, source) => this._copied(type, source));
        } else if (!file && this._copiesId) {
            selection.disconnect(this._copiesId);
            this._copiesId = 0;
            this._lastCopy = null;
        }
    }

    _copied(type, source) {
        if (type !== Meta.SelectionType.SELECTION_CLIPBOARD || !source || !this._copiesFile)
            return;
        // GNOME at once replaces every app's copy with a plain-text copy of its own (so the clipboard outlives the
        // app); that one has lost the password manager's label, so judge the app's original and skip GNOME's
        if (source instanceof Meta.SelectionSourceMemory)
            return;
        if (source.get_mimetypes().includes('x-kde-passwordManagerHint'))   // a password manager's copy: skip
            return;
        const file = this._copiesFile;
        const app = global.display.focus_window?.get_wm_class() ?? '';
        const time = GLib.DateTime.new_now_local().format('%H:%M:%S');
        St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (clipboard, text) => {
            if (!text?.trim() || text === this._lastCopy)
                return;
            this._lastCopy = text;
            try {
                const out = Gio.File.new_for_path(file).append_to(Gio.FileCreateFlags.NONE, null);
                out.write_all(new TextEncoder().encode(`${JSON.stringify({time, app, text})}\n`), null);
                out.close(null);
            } catch (e) {
                logError(e, 'ZoomMeetings copies');
            }
        });
    }
}
