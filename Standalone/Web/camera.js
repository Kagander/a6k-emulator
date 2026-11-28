// Camera body (Rear / Top), LCD view, hotspots, dials, gestures and the camera bar.
// Port of CameraBody.swift, CameraInteraction.swift and CameraBar in Workbench.swift.
(function () {
  'use strict';

  const A6K = window.A6K;

  // CameraAngle.dimensions
  const DIM = { Rear: [1686, 933], Top: [1774, 887], LCD: [640, 480] };
  const PHOTO = { Rear: '/static/camera-rear.png', Top: '/static/camera-top.png' };

  // CameraControl tables: name, x, y, width, height, command
  const REAR = [
    ['Diopter adjustment dial', 490, 210, 106, 106, 'diopter'],
    ['Flash pop-up', 858, 220, 146, 82, 'h'],
    ['MENU', 1047, 219, 139, 77, 'm'],
    ['AEL / exposure lock', 1241, 207, 125, 125, 'a'],
    ['MOVIE / record', 1585, 227, 49, 83, 'r'],
    ['Fn / function menu', 1255, 391, 100, 100, 'f'],
    ['DISP / up', 1348, 511, 79, 47, 'up'],
    ['ISO / right', 1430, 601, 50, 77, 'right'],
    ['Exposure compensation / down', 1348, 681, 77, 45, 'down'],
    ['Drive mode / left', 1264, 601, 50, 77, 'left'],
    ['Turn control wheel left', 1286, 532, 49, 45, 'bracket_left'],
    ['Turn control wheel right', 1408, 532, 49, 45, 'bracket_right'],
    ['Center / OK', 1348, 597, 110, 110, 'ret'],
    ['Playback', 1255, 803, 105, 103, 'p'],
    ['C2 / delete', 1411, 800, 97, 97, 'backspace'],
    ['Eye sensor', 382, 170, 34, 94, 'eye'],
    ['Mode dial', 1233, 71, 201, 84, 'mode'],
    ['Control dial counterclockwise', 1460, 70, 83, 84, 'control-ccw'],
    ['Control dial clockwise', 1543, 70, 83, 84, 'control-cw'],
  ].map(control);

  const TOP = [
    ['Shutter release', 1346, 225, 112, 112, 'spc'],
    ['ON/OFF power lever', 1331, 327, 117, 49, 'power'],
    ['C1 / custom button', 1528, 218, 81, 81, 'c'],
    ['Mode dial', 1300, 586, 239, 239, 'mode'],
    ['Control dial counterclockwise', 1508, 594, 104, 184, 'control-ccw'],
    ['Control dial clockwise', 1610, 594, 104, 184, 'control-cw'],
  ].map(control);

  function control(r) { return { name: r[0], x: r[1], y: r[2], w: r[3], h: r[4], command: r[5] }; }

  // CameraControl.shortcut
  const SHORTCUT = {
    m: 'M', f: 'F', a: 'A', h: 'H', r: 'R', p: 'P', c: 'C',
    ret: '↵', backspace: '⌫', up: '↑', down: '↓', left: '←', right: '→', spc: 'Space',
    power: 'O', eye: 'V', mode: 'PgUp/PgDn', bracket_left: '[', bracket_right: ']',
    'control-ccw': ',', 'control-cw': '.',
  };

  // CameraBody.zones(_:) — rect x, y, width, height
  const ZONES = {
    Top: [
      { kind: 'power', x: 1240, y: 288, w: 204, h: 82 },
      { kind: 'mode', x: 1180, y: 466, w: 240, h: 240 },
      { kind: 'topDial', x: 1449, y: 485, w: 218, h: 218 },
    ],
    Rear: [
      { kind: 'mode', x: 1130, y: 21, w: 205, h: 102 },
      { kind: 'topDial', x: 1415, y: 21, w: 174, h: 102 },
      { kind: 'rearWheel', x: 1238, y: 487, w: 220, h: 220, ring: true },
    ],
  };

  const WHEEL_CENTER = [1348, 597];
  const SECTOR = { right: 0, down: 90, left: 180, up: 270 };

  const reduceQuery = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  const reduceMotion = () => !!(reduceQuery && reduceQuery.matches);

  // ---------------------------------------------------------------- helpers

  function el(tag, cls, props) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (props) for (const k in props) {
      if (k === 'style') Object.assign(e.style, props[k]);
      else if (k === 'text') e.textContent = props[k];
      else if (k.startsWith('on')) e.addEventListener(k.slice(2), props[k]);
      else e.setAttribute(k, props[k]);
    }
    return e;
  }

  function icon(name, size) {
    try { if (A6K && A6K.icon) return A6K.icon(name, size || 14); } catch (_) { /* fall through */ }
    return el('span');
  }

  function keyBadge(value) { return el('span', 'keybadge', { text: value }); }

  function act(name, params) {
    if (!A6K || !A6K.act) return;
    A6K.act(name, params || {}).catch(() => {});
  }

  function now() { return performance.now(); }

  // Native buttons are not keyboard focusable by default; keep the camera keys (Space, Enter) from clicking them.
  function noFocus(button) {
    button.tabIndex = -1;
    button.addEventListener('mousedown', (e) => e.preventDefault());
  }

  // ---------------------------------------------------------------- module state

  let cam = {};
  let frameURL = null;
  let root, stage, space, bar;
  let angle = null;            // angle currently built
  let scale = 1;
  let hovered = '';            // hoveredPhysicalControl (view concern, local)
  let suppressUntil = 0;       // allowsRotaryClick, local copy
  let localCollar = null;      // collar preview while this page drags the lever
  let hw = null;               // refs of the built hardware view
  let lcdView = null;          // refs of the built LCD view
  let barRefs = null;
  let popover = null;          // mode dial popover
  let drag = null;
  let scrollAcc = 0, scrollKind = null, scrollLast = 0;

  const allowsRotaryClick = () => now() >= suppressUntil;
  const collarPreview = () => (localCollar != null ? localCollar : (cam.collarPreview != null ? cam.collarPreview : null));
  const pressed = (code) => Array.isArray(cam.pressed) && cam.pressed.includes(code);
  const shownFrame = () => (cam.powerOn && !cam.viewfinderOnly && cam.hasFrame !== false ? frameURL : null);

  // ---------------------------------------------------------------- mount

  function mount(container) {
    root = container;
    root.classList.add('cam-root');
    root.textContent = '';
    stage = el('div', 'cam-stage');
    space = el('div', 'cam-space');
    stage.appendChild(space);
    bar = buildBar();
    root.append(stage, bar);

    const observer = new ResizeObserver(() => layout(false));
    observer.observe(space);

    space.addEventListener('pointerdown', onPointerDown, true);
    space.addEventListener('wheel', onWheel, { passive: false });
    window.addEventListener('resize', closePopover);

    frameURL = A6K && A6K.frameURL || null;
    if (A6K && A6K.on) {
      A6K.on('camera', (s) => {
        cam = s || {};
        if ((cam.angle || 'Rear') !== angle) { closePopover(); layout(true); }
        update();
      });
      A6K.on('frame', (url) => { frameURL = url || null; updateFrames(); });
    }
    if (!hw && !lcdView) layout(true);
  }

  function currentAngle() { return cam.angle === 'Top' || cam.angle === 'LCD' ? cam.angle : 'Rear'; }

  // Builds (or re-lays out) the view for the current angle.
  function layout(force) {
    if (!space) return;
    const a = currentAngle();
    const W = space.clientWidth, H = space.clientHeight;
    if (a === 'LCD') {
      if (force || angle !== a || !lcdView) buildLCD(a !== angle && angle !== null);
      angle = a;
      layoutLCD();
      update();
      return;
    }
    const [pw, ph] = DIM[a];
    const s = Math.max(0.0001, Math.min(W / pw, H / ph));
    if (force || angle !== a || !hw || Math.abs(s - scale) > 1e-6) {
      const animate = angle !== null && angle !== a;
      scale = s;
      buildHardware(a, animate);
      angle = a;
      closePopover();
    }
    if (hw) {
      hw.body.style.left = Math.round((W - pw * scale) / 2) + 'px';
      hw.body.style.top = Math.round((H - ph * scale) / 2) + 'px';
    }
    update();
  }

  function fadeIn(node) {
    if (reduceMotion()) return;
    node.classList.add('cam-fade');
  }

  // ---------------------------------------------------------------- hardware (Rear / Top)

  function photoPatch(node, a, cx, cy, w, h, dy) {
    const [cw, ch] = DIM[a];
    node.style.backgroundImage = `url("${PHOTO[a]}")`;
    node.style.backgroundSize = `${cw * scale}px ${ch * scale}px`;
    node.style.backgroundPosition = `${-(cx * scale - w / 2)}px ${-(cy * scale - h / 2) + (dy || 0)}px`;
  }

  // rotatePhoto(_:center:diameter:degrees:scale:ringWidth:)
  function rotatePhoto(a, cx, cy, diameter, degrees, ringWidth) {
    const size = diameter * scale;
    const node = el('div', 'cam-rot');
    Object.assign(node.style, {
      width: size + 'px', height: size + 'px',
      left: (cx * scale - size / 2) + 'px', top: (cy * scale - size / 2) + 'px',
    });
    photoPatch(node, a, cx, cy, size, size);
    if (ringWidth) {
      const inner = Math.max(0, size / 2 - ringWidth * scale);
      const mask = `radial-gradient(circle closest-side at center, transparent ${inner}px, #000 ${inner}px)`;
      node.style.webkitMaskImage = mask;
      node.style.maskImage = mask;
    }
    return { node, degrees };
  }

  function buildHardware(a, animate) {
    lcdView = null;
    space.textContent = '';
    const [pw, ph] = DIM[a];
    const body = el('div', 'cam-body');
    body.style.width = pw * scale + 'px';
    body.style.height = ph * scale + 'px';
    const img = el('img', 'cam-photo', { src: PHOTO[a], alt: '', draggable: 'false', 'aria-hidden': 'true' });
    body.appendChild(img);

    const refs = { angle: a, body, rotations: [], hotspots: [], lcd: null, mini: null, sector: null };

    if (a === 'Top') {
      refs.rotations.push(rotatePhoto('Top', 1558, 594, 206, () => cam.dialRotation || 0));
      refs.rotations.push(rotatePhoto('Top', 1300, 586, 224, () => cam.modeRotation || 0));
      refs.rotations.push(rotatePhoto('Top', 1346, 225, 220,
        () => { const p = collarPreview(); return -35 * (p != null ? p : (cam.powerOn ? 0 : 1)); }, 53));
    } else {
      refs.rotations.push(rotatePhoto('Rear', WHEEL_CENTER[0], WHEEL_CENTER[1], 217, () => cam.wheelRotation || 0, 32));
    }
    for (const r of refs.rotations) body.appendChild(r.node);

    if (a === 'Rear') {
      refs.lcd = display(948 * scale, 508 * scale, 624 * scale, 589.5 * scale, 0);
      body.appendChild(refs.lcd.node);
      refs.mini = display(170 * scale, 118 * scale, 254 * scale, 160 * scale, 7 * scale);
      body.appendChild(refs.mini.node);
      refs.sector = buildSector();
      body.appendChild(refs.sector.node);
    }

    for (const c of (a === 'Rear' ? REAR : TOP)) {
      const h = buildHotspot(c, a);
      refs.hotspots.push(h);
      body.appendChild(h.button);
    }

    space.appendChild(body);
    hw = refs;
    let stillHovered = '';
    for (const h of refs.hotspots) {
      let inside = false;
      try { inside = h.button.matches(':hover'); } catch (_) { /* ignore */ }
      h.hover = inside;
      if (inside && h.c.command !== 'mode') stillHovered = h.c.command;
    }
    hovered = stillHovered;
    if (animate) fadeIn(body);
  }

  // CameraDisplay
  function display(w, h, cx, cy, radius) {
    const node = el('div', 'cam-display', { 'aria-label': 'Live camera display', role: 'img' });
    Object.assign(node.style, {
      width: w + 'px', height: h + 'px', left: (cx - w / 2) + 'px', top: (cy - h / 2) + 'px',
      borderRadius: radius ? radius + 'px' : '',
    });
    const img = el('img', '', { alt: '', draggable: 'false' });
    img.hidden = true;
    node.appendChild(img);
    return { node, img };
  }

  function setDisplay(d, url) {
    if (!d) return;
    if (url) { if (d.img.getAttribute('src') !== url) d.img.src = url; d.img.hidden = false; }
    else { d.img.hidden = true; d.img.removeAttribute('src'); }
    d.img.style.imageRendering = cam.lcdScaling === 1 ? 'pixelated' : 'auto';
  }

  // WheelSector: 62° of the ring between radius 0.53·r and r
  function buildSector() {
    const size = 222 * scale;
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'cam-sector');
    svg.setAttribute('width', size);
    svg.setAttribute('height', size);
    svg.setAttribute('viewBox', `0 0 ${size} ${size}`);
    svg.setAttribute('aria-hidden', 'true');
    Object.assign(svg.style, { left: (WHEEL_CENTER[0] * scale - size / 2) + 'px', top: (WHEEL_CENTER[1] * scale - size / 2) + 'px' });
    const path = document.createElementNS(ns, 'path');
    svg.appendChild(path);
    return { node: svg, path, size, direction: null };
  }

  function sectorPath(size, direction) {
    const c = size / 2, outer = size / 2, inner = outer * 0.53;
    const rad = (d) => d * Math.PI / 180;
    const s = rad(direction - 31), e = rad(direction + 31);
    const p = (r, t) => `${(c + r * Math.cos(t)).toFixed(2)} ${(c + r * Math.sin(t)).toFixed(2)}`;
    return `M ${p(outer, s)} A ${outer} ${outer} 0 0 1 ${p(outer, e)} L ${p(inner, e)} A ${inner} ${inner} 0 0 0 ${p(inner, s)} Z`;
  }

  // CameraHotspot
  function buildHotspot(c, a) {
    const w = c.w * scale, hgt = c.h * scale;
    const shortcut = SHORTCUT[c.command] || null;
    const isMode = c.command === 'mode';
    const usesPhoto = !isMode && !['power', 'control-ccw', 'control-cw'].includes(c.command);

    const button = el('button', 'cam-hs', { type: 'button', 'aria-label': c.name });
    button.title = [c.name, shortcut].filter(Boolean).join(' · ');
    Object.assign(button.style, {
      left: (c.x * scale - w / 2) + 'px', top: (c.y * scale - hgt / 2) + 'px',
      width: w + 'px', height: hgt + 'px',
    });
    noFocus(button);

    const press = el('div', 'cam-hs-press');
    const inner = el('div', 'cam-hs-in');
    let patch = null;
    if (usesPhoto) {
      patch = el('div', 'cam-hs-patch');
      photoPatch(patch, a, c.x, c.y, w, hgt, 1.5);
      inner.appendChild(patch);
    }
    const hl = el('div', 'cam-hs-hl');
    const R = Math.max(1, w * 0.6);
    hl.style.setProperty('--r', R + 'px');
    const glint = el('div', 'cam-hs-glint');
    glint.style.width = w * 0.55 + 'px';
    hl.appendChild(glint);
    inner.appendChild(hl);
    press.appendChild(inner);
    const label = el('div', 'cam-hs-label', { 'aria-hidden': 'true' });
    button.append(press, label);

    const h = {
      c, button, label, shortcut, hover: false, flashing: false, active: false, timer: 0, endTimer: 0, disabled: false,
      labelKey: '',
    };

    button.addEventListener('mouseenter', () => {
      h.hover = true;
      if (!isMode) hovered = c.command;
      refreshHotspot(h);
      if (!isMode) updateHover();
    });
    button.addEventListener('mouseleave', () => {
      h.hover = false;
      if (!isMode && hovered === c.command) hovered = '';
      refreshHotspot(h);
      if (!isMode) updateHover();
    });
    button.addEventListener('click', (e) => {
      e.preventDefault();
      if (h.disabled) return;
      flash(h);
      if (isMode) {
        if (!allowsRotaryClick()) return;
        clearNotice();
        togglePopover(h);
      } else {
        activate(c);
      }
    });
    return h;
  }

  function flash(h) {
    clearTimeout(h.timer);
    clearTimeout(h.endTimer);
    h.button.classList.remove('ending');
    h.flashing = true;
    refreshHotspot(h);
    h.timer = setTimeout(() => {
      h.button.classList.add('ending');
      h.flashing = false;
      refreshHotspot(h);
      h.endTimer = setTimeout(() => h.button.classList.remove('ending'), 320);
    }, 240);
  }

  function refreshHotspot(h) {
    const keyboardPressed = h.c.command !== 'mode' && pressed(h.c.command);
    const active = h.flashing || keyboardPressed;
    const highlighted = active || h.hover;
    if (active !== h.active) {
      h.active = active;
      if (!h.button.classList.contains('ending')) {
        h.button.classList.add('snap');
        requestAnimationFrame(() => requestAnimationFrame(() => h.button.classList.remove('snap')));
      }
    }
    h.button.classList.toggle('active', active);
    h.button.classList.toggle('lit', highlighted);
    h.button.classList.toggle('hovered', h.hover);
    h.button.classList.toggle('disabled', h.disabled);
    h.button.setAttribute('aria-disabled', h.disabled ? 'true' : 'false');
    h.button.style.zIndex = hovered === h.c.command ? 2 : 1;

    const showLabel = h.hover || (!!cam.shortcutsVisible && !!h.shortcut);
    const key = showLabel ? (h.hover ? 'n' : '') + (h.shortcut || '') : '';
    if (key !== h.labelKey) {
      h.labelKey = key;
      if (showLabel) {
        h.label.textContent = '';
        if (h.hover) h.label.appendChild(el('span', '', { text: h.c.name }));
        if (h.shortcut) h.label.appendChild(keyBadge(h.shortcut));
      }
    }
    h.label.classList.toggle('shown', showLabel);
  }

  function isDisabled(command) {
    if (command === 'power') return !!cam.starting;
    return (!cam.ready || !cam.powerOn) && command !== 'eye' &&
      !(cam.idleSleep && ['m', 'p', 'spc'].includes(command));
  }

  function clearNotice() {
    if (cam.controlNotice != null) { cam.controlNotice = null; act('cam.notice', { text: null }); updateBar(); }
  }

  // CameraBody.activate(_:)
  function activate(c) {
    if (!allowsRotaryClick()) return;
    switch (c.command) {
      case 'diopter': {
        const text = `${c.name} is not modeled by the emulator.`;
        cam.controlNotice = text;
        act('cam.notice', { text });
        updateBar();
        return;
      }
      default: clearNotice();
    }
    switch (c.command) {
      case 'power': act('cam.power', {}); break;
      case 'spc': case 's': act('cam.tap', { code: c.command, duration: 0.6 }); break;
      case 'control-ccw': act('cam.dial', { clockwise: false }); break;
      case 'control-cw': act('cam.dial', { clockwise: true }); break;
      case 'bracket_left': act('cam.wheel', { ticks: -1, top: false }); break;
      case 'bracket_right': act('cam.wheel', { ticks: 1, top: false }); break;
      case 'eye': act('view.viewfinder', { on: !cam.viewfinderOnly }); break;
      default: act('cam.tap', { code: c.command });
    }
  }

  // ---------------------------------------------------------------- mode dial popover

  function togglePopover(h) {
    if (popover && popover.owner === h) { closePopover(); return; }
    closePopover();
    const node = el('div', 'cam-popover', { role: 'dialog', 'aria-label': 'Mode dial' });
    const arrow = el('div', 'cam-popover-arrow');
    const list = el('div', 'cam-popover-list');
    node.append(arrow, list);
    document.body.appendChild(node);
    popover = { node, list, arrow, owner: h };
    fillPopover();
    placePopover();
    setTimeout(() => {
      if (!popover || popover.node !== node) return;
      popover.outside = (e) => { if (!node.contains(e.target) && !h.button.contains(e.target)) closePopover(); };
      popover.key = (e) => { if (e.key === 'Escape') closePopover(); };
      document.addEventListener('pointerdown', popover.outside, true);
      document.addEventListener('keydown', popover.key, true);
    }, 0);
    if (!reduceMotion()) node.classList.add('cam-pop-in');
  }

  function fillPopover() {
    if (!popover) return;
    const list = popover.list;
    list.textContent = '';
    for (const m of (cam.modes || [])) {
      const row = el('button', 'cam-popover-row', { type: 'button' });
      noFocus(row);
      row.appendChild(el('span', 'name', { text: m[1] }));
      row.appendChild(el('span', 'spacer'));
      if (cam.mode === m[0]) row.appendChild(icon('checkmark', 13));
      row.addEventListener('click', () => { act('cam.mode', { value: m[0] }); closePopover(); });
      list.appendChild(row);
    }
    popover.modesKey = JSON.stringify([cam.modes, cam.mode]);
  }

  function placePopover() {
    if (!popover) return;
    const r = popover.owner.button.getBoundingClientRect();
    const node = popover.node;
    const pw = node.offsetWidth, ph = node.offsetHeight;
    const gap = 11;
    let above = r.top - gap - ph >= 4;
    if (!above && r.bottom + gap + ph > window.innerHeight - 4) above = r.top > window.innerHeight - r.bottom;
    const cx = r.left + r.width / 2;
    const left = Math.max(4, Math.min(window.innerWidth - pw - 4, cx - pw / 2));
    const top = above ? r.top - gap - ph : r.bottom + gap;
    node.style.left = left + 'px';
    node.style.top = top + 'px';
    node.classList.toggle('above', above);
    popover.arrow.style.left = Math.max(14, Math.min(pw - 14, cx - left)) + 'px';
  }

  function closePopover() {
    if (!popover) return;
    if (popover.outside) document.removeEventListener('pointerdown', popover.outside, true);
    if (popover.key) document.removeEventListener('keydown', popover.key, true);
    popover.node.remove();
    popover = null;
  }

  // ---------------------------------------------------------------- gestures (CameraGestureSurface)

  function zoneAt(clientX, clientY) {
    if (!hw) return null;
    const r = hw.body.getBoundingClientRect();
    const px = clientX - r.left, py = clientY - r.top;
    if (px < 0 || py < 0 || px > r.width || py > r.height) return null;
    for (const z of ZONES[hw.angle]) {
      const x = (px / scale - (z.x + z.w / 2)) / (z.w / 2);
      const y = (py / scale - (z.y + z.h / 2)) / (z.h / 2);
      const d = x * x + y * y;
      if (d <= 1 && (!z.ring || d >= 0.35)) return z;
    }
    return null;
  }

  function turn(kind, ticks) {
    if (!ticks) return;
    switch (kind) {
      case 'rearWheel': act('cam.wheel', { ticks, top: false }); break;
      case 'topDial': act('cam.wheel', { ticks, top: true }); break;
      case 'mode': if (cam.powerOn && cam.ready) act('cam.stepMode', { step: ticks }); break;
      default: break;
    }
  }

  function onWheel(e) {
    const z = zoneAt(e.clientX, e.clientY);
    if (!z || z.kind === 'power' || !cam.powerOn || !cam.ready) return;
    e.preventDefault();
    const t = now();
    // No scroll phases in the browser: a pause of 250 ms stands in for a new gesture (phase == .began).
    if (scrollKind !== z.kind || t - scrollLast > 250) scrollAcc = 0;
    scrollKind = z.kind;
    scrollLast = t;
    let delta = -e.deltaY;
    if (e.deltaMode === 1) delta *= 16; else if (e.deltaMode === 2) delta *= 400;
    const legacy = e.wheelDeltaY;
    const precise = e.deltaMode === 0 && !(legacy && legacy % 120 === 0);
    if (precise) {
      scrollAcc += delta;
      const ticks = Math.trunc(scrollAcc / 13);
      if (ticks !== 0) { scrollAcc -= ticks * 13; turn(z.kind, ticks); }
    } else if (delta !== 0) {
      turn(z.kind, delta > 0 ? 1 : -1);
    }
  }

  function onPointerDown(e) {
    if (e.button !== 0 || !e.isPrimary) return;
    const z = zoneAt(e.clientX, e.clientY);
    if (!z) { drag = null; return; }
    drag = { zone: z, x: e.clientX, y: e.clientY, ticks: 0, meaningful: false, id: e.pointerId, sent: undefined };
    window.addEventListener('pointermove', onPointerMove, true);
    window.addEventListener('pointerup', onPointerUp, true);
    window.addEventListener('pointercancel', onPointerUp, true);
  }

  function onPointerMove(e) {
    if (!drag || e.pointerId !== drag.id) return;
    if (drag.zone.kind === 'power') {
      const delta = e.clientX - drag.x;
      if (Math.abs(delta) >= 5 || drag.meaningful) {
        drag.meaningful = true;
        const initial = cam.powerOn ? 0 : 1;
        localCollar = Math.min(1, Math.max(0, initial + delta / 28));
        const rounded = Math.round(localCollar * 100) / 100;
        if (rounded !== drag.sent) { drag.sent = rounded; act('cam.collar', { value: localCollar }); }
        updateRotations();
      }
    } else {
      const ticks = Math.trunc((drag.y - e.clientY) / 15);
      if (ticks !== drag.ticks) {
        drag.meaningful = true;
        turn(drag.zone.kind, ticks - drag.ticks);
        drag.ticks = ticks;
      }
    }
  }

  function onPointerUp(e) {
    if (!drag || e.pointerId !== drag.id) return;
    window.removeEventListener('pointermove', onPointerMove, true);
    window.removeEventListener('pointerup', onPointerUp, true);
    window.removeEventListener('pointercancel', onPointerUp, true);
    const current = drag;
    drag = null;
    if (current.meaningful) {
      suppressUntil = now() + 150;
      act('cam.rotarySuppress');
      if (current.zone.kind === 'power' && localCollar != null) {
        const preview = localCollar;
        localCollar = null;
        act('cam.collar', { value: null });
        act('cam.power', { on: preview < 0.5 });
        updateRotations();
      }
    }
  }

  // ---------------------------------------------------------------- LCD view (LCDZoom)

  function buildLCD(animate) {
    hw = null;
    space.textContent = '';
    const view = el('div', 'cam-lcdview');
    const area = el('div', 'cam-lcd-area');
    const holder = el('div', 'cam-lcd-holder');
    const screen = el('div', 'cam-lcd-screen');
    const disp = display(0, 0, 0, 0, 0);
    disp.node.style.cssText = '';
    disp.node.classList.add('fill');
    const vf = el('div', 'cam-lcd-vf', { text: 'Viewfinder active' });
    screen.append(disp.node, vf);
    holder.appendChild(screen);
    area.appendChild(holder);

    const padBox = el('div', 'cam-pads');
    const row1 = el('div', 'cam-pad-row');
    const row2 = el('div', 'cam-pad-row');
    const pads = [];
    const pad = (name, code, key, iconName, action) => {
      const b = el('button', 'btn lg cam-pad', { type: 'button', 'aria-label': name });
      b.title = `${name} · ${key}`;
      noFocus(b);
      const content = el('span', 'cam-pad-content');
      if (iconName) content.appendChild(icon(iconName, 14)); else content.appendChild(el('span', '', { text: name }));
      const badge = keyBadge(key);
      content.appendChild(badge);
      b.appendChild(content);
      b.addEventListener('click', () => { if (action) action(); else act('cam.tap', { code }); });
      pads.push({ b, code, badge });
      return b;
    };
    const divider = () => el('div', 'vhair cam-divider');
    const modeName = el('span', 'cam-mode-name', { title: 'Mode dial' });

    row1.append(
      pad('MENU', 'm', 'M'), pad('Fn', 'f', 'F'), pad('AEL', 'a', 'A'), pad('C1', 'c', 'C'),
      divider(),
      pad('Playback', 'p', 'P', 'play-rect'), pad('Delete / C2', 'backspace', '⌫', 'trash'),
      divider(),
      pad('Mode dial', 'mode-', 'PgDn', 'chevron-left-circle', () => act('cam.stepMode', { step: -1 })),
      modeName,
      pad('Mode dial', 'mode+', 'PgUp', 'chevron-right-circle', () => act('cam.stepMode', { step: 1 })),
    );
    row2.append(
      pad('Turn control wheel left', 'bracket_left', '[', 'undo-arrow', () => act('cam.wheel', { ticks: -1, top: false })),
      pad('Drive', 'left', '←', 'chevron-left'),
      pad('DISP', 'up', '↑', 'chevron-up'),
      pad('OK', 'ret', '↵'),
      pad('Exposure compensation', 'down', '↓', 'chevron-down'),
      pad('ISO', 'right', '→', 'chevron-right'),
      pad('Turn control wheel right', 'bracket_right', ']', 'redo-arrow', () => act('cam.wheel', { ticks: 1, top: false })),
      divider(),
      pad('Control dial left', 'control-ccw', ',', 'minus', () => act('cam.dial', { clockwise: false })),
      el('span', 'cam-dial-label', { text: 'Dial' }),
      pad('Control dial right', 'control-cw', '.', 'plus', () => act('cam.dial', { clockwise: true })),
    );
    padBox.append(row1, row2);
    view.append(area, padBox);
    space.appendChild(view);
    lcdView = { view, area, screen, disp, vf, padBox, pads, modeName };
    if (animate) fadeIn(view);
  }

  function layoutLCD() {
    if (!lcdView) return;
    const W = lcdView.area.clientWidth, H = lcdView.area.clientHeight;
    const width = Math.max(0, Math.min(W, H * 16 / 9, 1080));
    lcdView.screen.style.width = width + 'px';
    lcdView.screen.style.height = width * 9 / 16 + 'px';
  }

  // ---------------------------------------------------------------- camera bar (CameraBar)

  function buildBar() {
    const b = el('div', 'cam-bar');

    const focus = el('div', 'cam-focus', { role: 'button', 'aria-label': 'Focus' });
    focus.title = 'Focus · hold for half-press, click to lock, or hold S';
    const focusIcon = el('span', 'cam-focus-icon');
    focus.append(focusIcon, el('span', '', { text: 'Focus' }));
    let focusPointer = null;
    focus.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || focus.classList.contains('disabled') || focusPointer != null) return;
      e.preventDefault();
      focusPointer = e.pointerId;
      try { focus.setPointerCapture(e.pointerId); } catch (_) { /* ignore */ }
      act('cam.focusBegin');
    });
    const endFocus = (e) => {
      if (focusPointer == null || e.pointerId !== focusPointer) return;
      focusPointer = null;
      act('cam.focusEnd');
    };
    focus.addEventListener('pointerup', endFocus);
    focus.addEventListener('pointercancel', endFocus);
    focus.addEventListener('lostpointercapture', endFocus);

    const shutter = el('button', 'btn', { type: 'button' });
    shutter.title = 'Shutter · Space';
    shutter.append(icon('shutter', 14), document.createTextNode('Shutter'));
    noFocus(shutter);
    shutter.addEventListener('click', () => act('cam.tap', { code: 'spc', duration: 0.6 }));

    const evf = el('button', 'btn', { type: 'button', text: 'EVF' });
    evf.title = 'Viewfinder-only display · V';
    noFocus(evf);
    evf.addEventListener('click', () => act('view.viewfinder', { on: !cam.viewfinderOnly }));

    const shot = el('button', 'btn', { type: 'button' });
    shot.title = 'Download the LCD image · ⌘S';
    shot.append(icon('screenshot', 14), document.createTextNode('Screenshot'));
    noFocus(shot);
    shot.addEventListener('click', () => { if (A6K && A6K.download) A6K.download('/download/screenshot'); });

    const keys = el('button', 'btn', { type: 'button', 'aria-label': 'Show keycaps' });
    keys.title = 'Show keyboard keys on the camera · ? or ⌘/';
    keys.appendChild(icon('keyboard', 14));
    noFocus(keys);
    keys.addEventListener('click', () => act('view.shortcuts', { on: !cam.shortcutsVisible }));

    const spacer = el('div', 'cam-bar-spacer');
    const text = el('div', 'cam-bar-text');

    b.append(focus, shutter, evf, shot, keys, spacer, text);
    barRefs = { focus, focusIcon, focusLocked: null, shutter, evf, shot, keys, text, full: null };
    new ResizeObserver(() => fitMiddle()).observe(b);
    return b;
  }

  // Text(...).lineLimit(1).truncationMode(.middle)
  function fitMiddle() {
    const r = barRefs;
    if (!r || r.full == null) return;
    const t = r.text, full = r.full;
    t.textContent = full;
    if (t.scrollWidth <= t.clientWidth || full.length < 2) return;
    let lo = 0, hi = full.length - 1;
    const cut = (k) => full.slice(0, Math.ceil(k / 2)) + '…' + (Math.floor(k / 2) ? full.slice(full.length - Math.floor(k / 2)) : '');
    while (lo < hi) {
      const mid = Math.ceil((lo + hi) / 2);
      t.textContent = cut(mid);
      if (t.scrollWidth <= t.clientWidth) lo = mid; else hi = mid - 1;
    }
    t.textContent = cut(lo);
  }

  function updateBar() {
    const r = barRefs;
    if (!r) return;
    const locked = !!cam.focusLocked;
    if (r.focusLocked !== locked) {
      r.focusLocked = locked;
      r.focusIcon.textContent = '';
      r.focusIcon.appendChild(icon(locked ? 'lock' : 'focus', 14));
    }
    r.focus.classList.toggle('held', !!cam.focusHeld);
    r.focus.classList.toggle('disabled', !cam.ready || (!cam.powerOn && !cam.idleSleep));
    r.focus.setAttribute('aria-pressed', locked ? 'true' : 'false');

    r.shutter.disabled = !cam.ready || (!cam.powerOn && !cam.idleSleep);
    r.evf.classList.toggle('on', !!cam.viewfinderOnly);
    r.evf.setAttribute('aria-pressed', cam.viewfinderOnly ? 'true' : 'false');
    r.shot.disabled = !cam.powerOn || !cam.hasFrame;
    r.keys.classList.toggle('tint', !!cam.shortcutsVisible);
    r.keys.setAttribute('aria-pressed', cam.shortcutsVisible ? 'true' : 'false');

    const notice = cam.controlNotice != null ? cam.controlNotice
      : (cam.sequenceRunning != null ? `Running “${cam.sequenceRunning}”` : 'Camera firmware 3.21');
    if (r.full !== notice) { r.full = notice; fitMiddle(); }
    r.text.classList.toggle('alert', cam.controlNotice != null || cam.sequenceRunning != null);
  }

  // ---------------------------------------------------------------- updates

  function updateRotations() {
    if (!hw) return;
    const instant = reduceMotion() || collarPreview() != null;
    for (const r of hw.rotations) {
      r.node.style.transition = instant ? 'none' : 'transform 0.19s cubic-bezier(0, 0, 0.58, 1)';
      r.node.style.transform = `rotate(${r.degrees()}deg)`;
    }
  }

  function updateFrames() {
    if (hw) {
      setDisplay(hw.lcd, shownFrame());
      if (hw.mini) {
        const on = !!cam.viewfinderOnly && !!cam.powerOn;
        hw.mini.node.hidden = !on;
        setDisplay(hw.mini, on && cam.hasFrame !== false ? frameURL : null);
      }
    }
    if (lcdView) {
      setDisplay(lcdView.disp, shownFrame());
      lcdView.vf.hidden = !cam.viewfinderOnly;
    }
  }

  function updateHover() {
    if (!hw) return;
    if (hw.sector) {
      const d = SECTOR[hovered];
      if (d === undefined) hw.sector.node.style.display = 'none';
      else {
        if (hw.sector.direction !== d) { hw.sector.path.setAttribute('d', sectorPath(hw.sector.size, d)); hw.sector.direction = d; }
        hw.sector.node.style.display = '';
      }
    }
    for (const h of hw.hotspots) h.button.style.zIndex = hovered === h.c.command ? 2 : 1;
  }

  function update() {
    updateBar();
    if (hw) {
      updateRotations();
      for (const h of hw.hotspots) { h.disabled = isDisabled(h.c.command); refreshHotspot(h); }
      updateHover();
    }
    if (lcdView) {
      const off = !cam.powerOn || !cam.ready;
      lcdView.padBox.classList.toggle('disabled', off);
      for (const p of lcdView.pads) {
        p.b.disabled = off;
        const on = pressed(p.code);
        p.b.classList.toggle('tint', on);
        p.b.classList.toggle('cam-down', on);
        p.badge.hidden = !cam.shortcutsVisible;
      }
      const m = (cam.modes || []).find((x) => x[0] === cam.mode);
      lcdView.modeName.textContent = m ? m[1] : '';
      layoutLCD();
    }
    updateFrames();
    if (popover) {
      if (popover.owner.disabled) closePopover();
      else if (popover.modesKey !== JSON.stringify([cam.modes, cam.mode])) { fillPopover(); placePopover(); }
    }
  }

  if (A6K) {
    A6K.modules = A6K.modules || {};
    A6K.modules.camera = { mount };
  }
})();
