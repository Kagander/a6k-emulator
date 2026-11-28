/* A6K Emulator web interface: connection, store, the A6K API, toolbar, layout, keyboard, settings and dialogs.
   Ports BenchToolbar / WorkbenchView (Workbench.swift) and CameraSettings / ShortcutList / EmulatorCommands and the
   key monitor of A6KEmulator (Camera.swift). Wire format and API: Standalone/Web/PROTOCOL.md. */
(function () {
  'use strict';

  const A6K = (window.A6K = window.A6K || {});
  const SLICES = ['camera', 'inspector', 'shell', 'apps', 'push', 'studio'];
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || '');

  A6K.state = {};
  A6K.modules = A6K.modules || {};
  A6K.logs = [];
  A6K.term = { lines: [], cur: '', col: 0 };
  A6K.frameURL = null;
  A6K.connection = 'connecting';

  /* ---------------- events ---------------- */

  const listeners = {};
  A6K.on = function (name, fn) {
    (listeners[name] = listeners[name] || []).push(fn);
    let now;
    if (SLICES.includes(name) && A6K.state[name]) now = A6K.state[name];
    else if (name === 'connection') now = A6K.connection;
    else if (name === 'frame' && A6K.frameURL) now = A6K.frameURL;
    if (now !== undefined) { try { fn(now); } catch (e) { console.error(e); } }
    return () => A6K.off(name, fn);
  };
  A6K.off = function (name, fn) {
    const list = listeners[name];
    if (list) { const i = list.indexOf(fn); if (i >= 0) list.splice(i, 1); }
  };
  function emit(name, value) {
    const list = listeners[name];
    if (!list) return;
    for (const fn of list.slice()) { try { fn(value); } catch (e) { console.error('A6K listener ' + name, e); } }
  }
  A6K.emit = emit;

  /* ---------------- helpers ---------------- */

  A6K.h = function h(tag, props, ...children) {
    const el = document.createElement(tag);
    if (props) {
      for (const key of Object.keys(props)) {
        const v = props[key];
        if (v === undefined || v === null || v === false) continue;
        if (key === 'class' || key === 'className') el.className = v;
        else if (key === 'style') {
          if (typeof v === 'string') el.style.cssText = v; else Object.assign(el.style, v);
        } else if (key === 'attrs') {
          for (const a of Object.keys(v)) if (v[a] !== undefined && v[a] !== null && v[a] !== false) el.setAttribute(a, v[a] === true ? '' : v[a]);
        } else if (key === 'dataset') Object.assign(el.dataset, v);
        else if (key.length > 2 && key.startsWith('on') && typeof v === 'function') el.addEventListener(key.slice(2).toLowerCase(), v);
        else if (key in el && !key.includes('-')) { try { el[key] = v; } catch (e) { el.setAttribute(key, v); } }
        else el.setAttribute(key, v === true ? '' : v);
      }
    }
    append(el, children);
    return el;
  };
  function append(el, children) {
    for (const c of children) {
      if (c === null || c === undefined || c === false) continue;
      if (Array.isArray(c)) append(el, c);
      else if (c instanceof Node) el.append(c);
      else el.append(document.createTextNode(String(c)));
    }
  }
  const h = A6K.h;
  const icon = (name, size) => (A6K.icon ? A6K.icon(name, size) : document.createElement('span'));

  // ByteCountFormatter: decimal units for files, binary for memory; KB whole, MB one digit, GB and up two.
  A6K.fmtBytes = function (n, style) {
    n = Number(n) || 0;
    const base = style === 'memory' ? 1024 : 1000;
    if (n === 0) return 'Zero KB';
    const abs = Math.abs(n);
    if (abs < base) return (abs === 1 ? '1 byte' : fmtNum(n, 0) + ' bytes');
    const units = ['KB', 'MB', 'GB', 'TB', 'PB'];
    let value = n / base, i = 0;
    while (Math.abs(value) >= base && i < units.length - 1) { value /= base; i++; }
    const digits = i === 0 ? 0 : i === 1 ? 1 : 2;
    return fmtNum(value, digits) + ' ' + units[i];
  };
  const numberFormats = {};
  function fmtNum(v, digits) {
    const f = numberFormats[digits] || (numberFormats[digits] = new Intl.NumberFormat(undefined, { maximumFractionDigits: digits }));
    return f.format(v);
  }
  A6K.fmtInt = (n) => fmtNum(Math.round(Number(n) || 0), 0);

  A6K.prefs = {
    get(key, fallback) {
      try {
        const raw = localStorage.getItem('a6k:' + key);
        return raw === null ? fallback : JSON.parse(raw);
      } catch (e) { return fallback; }
    },
    set(key, value) {
      try { localStorage.setItem('a6k:' + key, JSON.stringify(value)); } catch (e) { /* private mode */ }
    },
  };

  // The access key comes from the link's fragment (#key=…), which browsers never send to a server. It is kept
  // in this origin's localStorage (origins are separate per port, unlike cookies) and taken out of the address
  // bar. It is presented in the first WebSocket message and in the X-A6K-Key header of uploads and downloads.
  let keyMissing = false;
  let sessionKey = '';
  const KEY_STORE = 'a6k:accessKey';
  function adoptKeyFromLink() {
    const match = /(?:^#|&)key=([0-9a-fA-F]{64})(?:&|$)/.exec(location.hash || '');
    if (!match) return false;
    try { localStorage.setItem(KEY_STORE, match[1].toLowerCase()); } catch (e) { sessionKey = match[1].toLowerCase(); }
    try { history.replaceState(null, '', location.pathname + location.search); } catch (e) { /* ignore */ }
    return true;
  }
  adoptKeyFromLink();
  // The link pasted into a tab that already shows the page only changes the fragment (no reload).
  window.addEventListener('hashchange', () => {
    if (!adoptKeyFromLink()) return;
    if (ws) { try { ws.close(); } catch (e) { /* ignore */ } }   // a socket with an old key reconnects with the new one
    else { backoff = 500; connect(); }
  });
  function accessKey() {
    try { return localStorage.getItem(KEY_STORE) || sessionKey || ''; } catch (e) { return sessionKey || ''; }
  }
  function forgetKey() {
    try { localStorage.removeItem(KEY_STORE); } catch (e) { /* ignore */ }
    sessionKey = '';
  }

  function uuid() {
    if (window.crypto && crypto.randomUUID) { try { return crypto.randomUUID(); } catch (e) { /* insecure context */ } }
    const b = new Uint8Array(16);
    crypto.getRandomValues(b);
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    const x = Array.from(b, (v) => v.toString(16).padStart(2, '0')).join('');
    return `${x.slice(0, 8)}-${x.slice(8, 12)}-${x.slice(12, 16)}-${x.slice(16, 20)}-${x.slice(20)}`.toUpperCase();
  }

  /* ---------------- connection ---------------- */

  let ws = null;
  let nextId = 1;
  const pending = new Map();
  let backoff = 500;
  let failures = 0;
  let everOpen = false;
  let byeReason = null;
  let reconnectTimer = null;

  function setConnection(state) {
    if (A6K.connection === state) return;
    A6K.connection = state;
    emit('connection', state);
    updateBanner();
  }

  function connect() {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
    if (ws) return;
    if (!accessKey()) { keyMissing = true; setConnection('closed'); updateBanner(); return; }
    keyMissing = false;
    setConnection('connecting');
    let socket;
    try {
      socket = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
    } catch (e) {
      scheduleReconnect();
      return;
    }
    ws = socket;
    socket.binaryType = 'arraybuffer';
    socket.onopen = () => {
      if (ws !== socket) return;
      failures = 0;
      backoff = 500;
      byeReason = null;
      everOpen = true;
      socket.send(JSON.stringify({ t: 'auth', key: accessKey() }));
      socket.send(JSON.stringify({ t: 'hello' }));
      setConnection('open');
    };
    socket.onmessage = (event) => {
      if (ws !== socket) return;
      if (typeof event.data === 'string') {
        let msg;
        try { msg = JSON.parse(event.data); } catch (e) { return; }
        handleMessage(msg);
      } else {
        handleFrame(event.data);
      }
    };
    socket.onerror = () => { /* onclose follows */ };
    socket.onclose = (event) => {
      if (ws !== socket) return;
      ws = null;
      for (const p of pending.values()) p.reject(new Error('Not connected to the emulator.'));
      pending.clear();
      if (event && event.code === 4401) {
        // Wrong or replaced access key: stop retrying until a new link is opened.
        forgetKey();
        keyMissing = true;
        setConnection('closed');
        updateBanner();
        return;
      }
      setConnection('closed');
      scheduleReconnect();
    };
  }

  function scheduleReconnect() {
    failures++;
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, backoff);
    backoff = Math.min(backoff * 2, 8000);
    updateBanner();
  }

  A6K.reconnect = function () {
    backoff = 500;
    if (ws) return;
    connect();
  };

  function handleMessage(msg) {
    switch (msg.t) {
      case 'state': {
        if (!SLICES.includes(msg.k)) return;
        A6K.state[msg.k] = msg.s || {};
        if (msg.k === 'camera' && msg.s && msg.s.hasFrame === false && A6K.frameURL) setFrame(null);
        emit(msg.k, A6K.state[msg.k]);
        break;
      }
      case 'ack': {
        const p = pending.get(msg.id);
        if (!p) return;
        pending.delete(msg.id);
        if (msg.ok) p.resolve(msg.r === undefined ? null : msg.r);
        else p.reject(new Error(msg.e || 'The emulator refused ' + p.name + '.'));
        break;
      }
      case 'log': appendLogs(msg.lines || []); break;
      case 'logreset':
        A6K.logs = (msg.lines || []).slice();
        emit('logreset', A6K.logs);
        break;
      case 'term': applyTerm(msg); break;
      case 'bye':
        byeReason = msg.e || 'The emulator closed the connection.';
        updateBanner();
        break;
      default: break;
    }
  }

  // InspectorModel.append: keep at most 6000 lines, trimmed to the newest 5000.
  function appendLogs(lines) {
    if (!lines.length) return;
    for (const line of lines) A6K.logs.push(line);
    if (A6K.logs.length > 6000) {
      A6K.logs.splice(0, A6K.logs.length - 5000);
      emit('logreset', A6K.logs);
    } else {
      emit('log', lines);
    }
  }

  // TerminalBuffer: completed lines (max 6000, trimmed to 5000), the current line and the cursor column.
  function applyTerm(msg) {
    const t = A6K.term;
    if (msg.clr) t.lines = [];
    if (msg.lines && msg.lines.length) {
      for (const line of msg.lines) t.lines.push(line);
      if (t.lines.length > 6000) t.lines.splice(0, t.lines.length - 5000);
    }
    t.cur = msg.cur || '';
    t.col = msg.col || 0;
    emit('term', msg);
  }

  let revokeQueue = [];
  function setFrame(url) {
    const old = A6K.frameURL;
    A6K.frameURL = url;
    emit('frame', url);
    if (old) {
      // Revoke the previous frame once any <img> that was switched to it has had time to decode the new one.
      revokeQueue.push(old);
      setTimeout(() => { const u = revokeQueue.shift(); if (u) URL.revokeObjectURL(u); }, 400);
    }
  }
  function handleFrame(buffer) {
    const bytes = new Uint8Array(buffer);
    if (bytes.length < 2 || bytes[0] !== 1) return;
    // The Mac app sends JPEG, the cross-platform a6k-web server PNG: name the type after the magic bytes.
    const png = bytes.length > 4 && bytes[1] === 0x89 && bytes[2] === 0x50 && bytes[3] === 0x4e && bytes[4] === 0x47;
    const url = URL.createObjectURL(new Blob([bytes.subarray(1)], { type: png ? 'image/png' : 'image/jpeg' }));
    setFrame(url);
  }

  A6K.act = function (name, params) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return Promise.reject(new Error('Not connected to the emulator.'));
    const id = nextId++;
    return new Promise((resolve, reject) => {
      pending.set(id, { resolve, reject, name });
      try {
        ws.send(JSON.stringify({ t: 'act', id, a: name, p: params || {} }));
      } catch (e) {
        pending.delete(id);
        reject(new Error('Not connected to the emulator.'));
      }
    });
  };
  // Fire and forget: errors are logged, not thrown.
  function fire(name, params) {
    return A6K.act(name, params).catch((e) => { console.warn(name, e.message); return null; });
  }
  A6K.fire = fire;

  /* ---------------- uploads, downloads, files ---------------- */

  A6K.upload = async function (files, options) {
    const onProgress = (options && options.onProgress) || null;
    const list = Array.from(files || []);
    if (!list.length) throw new Error('No files to upload.');
    const session = uuid();
    const total = list.reduce((sum, f) => sum + (f.size || 0), 0) || 1;
    let done = 0;
    const report = (value) => { if (onProgress) { try { onProgress(Math.max(0, Math.min(1, value))); } catch (e) { console.error(e); } } };
    report(0);
    for (const file of list) {
      const rel = file.a6kPath || file.webkitRelativePath || file.name;
      await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/upload?session=' + encodeURIComponent(session) + '&name=' + encodeURIComponent(rel));
        xhr.setRequestHeader('X-A6K-Key', accessKey());
        xhr.setRequestHeader('Content-Type', 'application/octet-stream');
        xhr.upload.onprogress = (e) => { if (e.lengthComputable) report((done + e.loaded) / total); };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            done += file.size || 0;
            report(done / total);
            resolve();
          } else {
            let text = '';
            try { const j = JSON.parse(xhr.responseText); text = j.e || j.error || ''; } catch (e) { text = (xhr.responseText || '').replace(/<[^>]*>/g, ' ').trim(); }
            reject(new Error(text || `The upload of “${file.name}” failed (HTTP ${xhr.status}).`));
          }
        };
        xhr.onerror = () => reject(new Error(`The upload of “${file.name}” failed.`));
        xhr.onabort = () => reject(new Error('The upload was cancelled.'));
        xhr.send(file);
      });
    }
    return session;
  };

  /// Downloads carry the key in a header, so they are fetched and saved from a blob. Rejects with the
  /// server's message when there is nothing to download.
  A6K.fetchDownload = function (url) {
    return fetch(url, { headers: { 'X-A6K-Key': accessKey() }, cache: 'no-store', credentials: 'omit' }).then((r) => {
      if (!r.ok) return r.text().then((t) => { throw new Error((t || '').trim() || 'Nothing to download.'); });
      return r;
    });
  };
  A6K.download = function (url) {
    return A6K.fetchDownload(url).then((r) => {
      const disposition = r.headers.get('Content-Disposition') || '';
      let name = 'download';
      const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
      const plain = /filename="([^"]*)"/i.exec(disposition);
      if (star) { try { name = decodeURIComponent(star[1]); } catch (e) { /* keep default */ } }
      else if (plain) name = plain[1];
      return r.blob().then((blob) => {
        const href = URL.createObjectURL(blob);
        const a = h('a', { href, download: name, style: { display: 'none' } });
        document.body.append(a);
        a.click();
        setTimeout(() => { a.remove(); URL.revokeObjectURL(href); }, 1000);
      });
    }).catch((e) => {
      A6K.alert({ title: 'Download failed', text: (e && e.message) || String(e) });
    });
  };

  A6K.pickFiles = function (options) {
    options = options || {};
    return new Promise((resolve) => {
      const input = h('input', { type: 'file', style: { position: 'fixed', left: '-1000px', top: '-1000px', opacity: '0' } });
      if (options.accept) input.accept = options.accept;
      if (options.multiple) input.multiple = true;
      if (options.directory) { input.webkitdirectory = true; input.setAttribute('webkitdirectory', ''); input.multiple = true; }
      let settled = false;
      const finish = (files) => {
        if (settled) return;
        settled = true;
        input.remove();
        resolve(files);
      };
      input.addEventListener('change', () => finish(Array.from(input.files || [])));
      input.addEventListener('cancel', () => finish([]));
      document.body.append(input);
      input.click();
    });
  };

  /** Files of a drop, folders included (each File gets a6kPath = its relative path). */
  A6K.droppedFiles = async function (dataTransfer) {
    const out = [];
    const items = dataTransfer && dataTransfer.items ? Array.from(dataTransfer.items) : [];
    const entries = items.map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null)).filter(Boolean);
    if (!entries.length) return Array.from((dataTransfer && dataTransfer.files) || []);
    const readEntry = (entry, prefix) => new Promise((resolve) => {
      if (entry.isFile) {
        entry.file((file) => { try { file.a6kPath = prefix + file.name; } catch (e) { /* frozen */ } out.push(file); resolve(); }, () => resolve());
      } else if (entry.isDirectory) {
        const reader = entry.createReader();
        const all = [];
        const next = () => reader.readEntries(async (batch) => {
          if (!batch.length) {
            for (const child of all) await readEntry(child, prefix + entry.name + '/');
            resolve();
          } else { all.push(...batch); next(); }
        }, () => resolve());
        next();
      } else resolve();
    });
    for (const entry of entries) await readEntry(entry, '');
    return out;
  };

  /* ---------------- dialogs (NSAlert) ---------------- */

  let dialogChain = Promise.resolve();
  let dialogKeys = null;

  function runDialog(build) {
    const run = () => new Promise((resolve) => {
      const root = document.getElementById('dialog');
      const previous = document.activeElement;
      root.replaceChildren();
      const close = (value) => {
        root.hidden = true;
        root.replaceChildren();
        dialogKeys = null;
        if (previous && previous.focus && document.contains(previous)) { try { previous.focus({ preventScroll: true }); } catch (e) { /* ignore */ } }
        resolve(value);
      };
      const { box, onKey, focus } = build(close);
      root.append(box);
      root.hidden = false;
      dialogKeys = onKey;
      setTimeout(() => focus && focus.focus(), 0);
    });
    const p = dialogChain.then(run, run);
    dialogChain = p.catch(() => {});
    return p;
  }

  A6K.confirm = function (opts) {
    opts = opts || {};
    return runDialog((close) => {
      const cancel = h('button', { class: 'btn', type: 'button', onClick: () => close(false) }, opts.cancel || 'Cancel');
      const ok = h('button', { class: 'btn' + (opts.destructive ? ' danger' : ' primary'), type: 'button', onClick: () => close(true) }, opts.ok || 'OK');
      const box = h('div', { class: 'alert', attrs: { role: 'alertdialog', 'aria-modal': 'true' } },
        h('div', { class: 'alert-icon' }, icon('shutter', 30)),
        h('div', { class: 'alert-title' }, opts.title || ''),
        opts.text ? h('div', { class: 'alert-text' }, opts.text) : null,
        h('div', { class: 'alert-buttons' }, cancel, ok));
      const onKey = (e) => {
        if (e.key === 'Escape') { e.preventDefault(); close(false); }
        else if (e.key === 'Enter') { e.preventDefault(); close(opts.destructive ? document.activeElement === ok : document.activeElement !== cancel); }
      };
      return { box, onKey, focus: opts.destructive ? cancel : ok };
    });
  };

  A6K.alert = function (opts) {
    opts = opts || {};
    return runDialog((close) => {
      const ok = h('button', { class: 'btn primary', type: 'button', onClick: () => close() }, 'OK');
      const box = h('div', { class: 'alert', attrs: { role: 'alertdialog', 'aria-modal': 'true' } },
        h('div', { class: 'alert-icon' }, icon('shutter', 30)),
        h('div', { class: 'alert-title' }, opts.title || ''),
        opts.text ? h('div', { class: 'alert-text' }, opts.text) : null,
        h('div', { class: 'alert-buttons' }, ok));
      const onKey = (e) => { if (e.key === 'Escape' || e.key === 'Enter') { e.preventDefault(); close(); } };
      return { box, onKey, focus: ok };
    }).then(() => undefined);
  };

  /* ---------------- dropdown menu (NSMenu) ---------------- */

  let menuState = null;
  let menuDismissed = null;   // {anchor, t}: a press on the open menu's button closes it without reopening it

  function closeMenu() {
    if (!menuState) return;
    const root = document.getElementById('menu');
    root.hidden = true;
    root.replaceChildren();
    if (menuState.anchor) menuState.anchor.classList.remove('pressed');
    document.removeEventListener('pointerdown', menuState.outside, true);
    window.removeEventListener('resize', closeMenu);
    window.removeEventListener('blur', closeMenu);
    document.removeEventListener('scroll', menuState.scroll, true);
    menuState = null;
  }
  A6K.closeMenu = closeMenu;

  A6K.menu = function (anchor, items) {
    if (menuState && menuState.anchor === anchor) { closeMenu(); return closeMenu; }
    if (menuDismissed && menuDismissed.anchor === anchor && performance.now() - menuDismissed.t < 400) {
      menuDismissed = null;
      return closeMenu;
    }
    closeMenu();
    const root = document.getElementById('menu');
    root.replaceChildren();
    const entries = [];
    for (const item of items || []) {
      if (!item) continue;
      if (item.separator) { root.append(h('div', { class: 'ms', attrs: { role: 'separator' } })); continue; }
      if (item.header) {
        root.append(h('div', { class: 'mh' }, typeof item.header === 'string' ? item.header : (item.label || '')));
        continue;
      }
      const el = h('div', { class: 'mi' + (item.disabled ? ' disabled' : ''), attrs: { role: 'menuitem', 'aria-disabled': item.disabled ? 'true' : null } },
        item.checked ? h('span', { class: 'ck' }, icon('checkmark', 12)) : null,
        h('span', { class: 'ml' }, item.label || ''),
        item.shortcut ? h('span', { class: 'sc' }, item.shortcut) : null);
      if (item.title) el.title = item.title;
      const entry = { el, item };
      entries.push(entry);
      root.append(el);
      el.addEventListener('pointerenter', () => setActive(entry));
      el.addEventListener('pointerleave', () => { if (menuState && menuState.active === entry) setActive(null); });
      el.addEventListener('click', (e) => { e.stopPropagation(); choose(entry); });
    }
    function setActive(entry) {
      if (!menuState) return;
      if (menuState.active) menuState.active.el.classList.remove('active');
      menuState.active = entry;
      if (entry) entry.el.classList.add('active');
    }
    function choose(entry) {
      if (!entry || entry.item.disabled) return;
      closeMenu();
      if (entry.item.action) { try { entry.item.action(); } catch (e) { console.error(e); } }
    }
    const outside = (e) => {
      if (root.contains(e.target)) return;
      if (anchor && anchor.contains(e.target)) { menuDismissed = { anchor, t: performance.now() }; closeMenu(); return; }
      closeMenu();
    };
    const scroll = (e) => { if (!root.contains(e.target)) closeMenu(); };
    menuState = {
      anchor, active: null, entries, setActive, choose, outside, scroll,
      key(e) {
        const enabled = entries.filter((x) => !x.item.disabled);
        if (e.key === 'Escape') { e.preventDefault(); closeMenu(); }
        else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          e.preventDefault();
          if (!enabled.length) return;
          let i = enabled.indexOf(menuState.active);
          i = e.key === 'ArrowDown' ? (i + 1) % enabled.length : (i <= 0 ? enabled.length - 1 : i - 1);
          setActive(enabled[i]);
        } else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); choose(menuState.active); }
        else e.preventDefault();
      },
    };
    if (anchor) anchor.classList.add('pressed');
    root.hidden = false;
    root.style.left = '0px';
    root.style.top = '0px';
    const r = anchor ? anchor.getBoundingClientRect() : { left: 20, bottom: 20, top: 20 };
    const mw = root.offsetWidth, mh = root.offsetHeight;
    let left = r.left, top = r.bottom + 4;
    if (left + mw > window.innerWidth - 6) left = Math.max(6, window.innerWidth - 6 - mw);
    if (top + mh > window.innerHeight - 6) top = Math.max(6, r.top - 4 - mh);
    root.style.left = Math.round(left) + 'px';
    root.style.top = Math.round(top) + 'px';
    setTimeout(() => {
      if (!menuState || menuState.outside !== outside) return;
      document.addEventListener('pointerdown', outside, true);
      window.addEventListener('resize', closeMenu);
      window.addEventListener('blur', closeMenu);
      document.addEventListener('scroll', scroll, true);
    }, 0);
    return closeMenu;
  };

  /* ---------------- keyboard capture ---------------- */

  let forcedCapture = null;
  function typingElement(el) {
    if (!el || el === document.body || el === document.documentElement) return false;
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (tag === 'INPUT') return !/^(button|checkbox|radio|range|submit|reset|file|color|image)$/i.test(el.type || '');
    return !!(el.closest && el.closest('[data-capture-keys], .cs-term, #studio, #settings, #shortcuts, #dialog'));
  }
  function modalOpen() {
    return !document.getElementById('dialog').hidden || !document.getElementById('settings').hidden ||
      !document.getElementById('shortcuts').hidden;
  }
  Object.defineProperty(A6K, 'captureKeys', {
    configurable: true,
    enumerable: true,
    get() {
      const active = document.activeElement;
      if (forcedCapture && forcedCapture === active && active !== document.body) return true;
      return modalOpen() || typingElement(active);
    },
    set(value) {
      forcedCapture = value ? document.activeElement : null;
    },
  });

  /* ---------------- camera helpers shared with the toolbar, menus and settings ---------------- */

  const cam = () => A6K.state.camera || {};
  const inspectorImporting = () => !!(cam().importing || (A6K.state.inspector && A6K.state.inspector.importing));

  function notice(text) { fire('cam.notice', { text }); }

  A6K.saveScreenshot = function () {
    const c = cam();
    if (!c.powerOn || !c.hasFrame) { notice('Nothing on the LCD to save.'); return; }
    A6K.download('/download/screenshot');
  };

  A6K.copyScreenshot = async function () {
    const c = cam();
    if (!c.powerOn || !c.hasFrame) { notice('Nothing on the LCD to copy.'); return; }
    try {
      if (!navigator.clipboard || !navigator.clipboard.write || typeof ClipboardItem === 'undefined') {
        throw new Error('This browser cannot copy images from this page (it needs localhost or HTTPS).');
      }
      const png = A6K.fetchDownload('/download/screenshot').then((r) => r.blob()).then((b) => (b.type === 'image/png' ? b : new Blob([b], { type: 'image/png' })));
      await navigator.clipboard.write([new ClipboardItem({ 'image/png': png })]);
      notice('Copied the LCD image.');
    } catch (e) {
      notice(e && e.message ? e.message : 'Could not copy the LCD image.');
    }
  };

  /** Camera.restoreCheckpoint with its NSAlert. */
  A6K.restoreCheckpoint = async function (checkpoint) {
    if (!checkpoint) return;
    const ok = await A6K.confirm({
      title: `Restore “${checkpoint.name}”?`,
      text: 'The camera restarts with the NAND' + (checkpoint.card == null ? '' : ' and card') +
        ' from this checkpoint. The current state is kept as “Before last restore”.',
      ok: 'Restore',
    });
    if (!ok) return;
    try { await A6K.act('cp.restore', { id: checkpoint.id }); } catch (e) { A6K.alert({ title: 'Could not restore the checkpoint', text: e.message }); }
  };

  A6K.saveCheckpoint = function () {
    const c = cam();
    if (c.starting || inspectorImporting()) return;
    A6K.act('cp.save', {}).catch((e) => A6K.alert({ title: 'Could not save a checkpoint', text: e.message }));
  };

  function setAngle(angle) {
    const c = cam();
    if (c.angle === angle) return;
    if (A6K.state.camera) { A6K.state.camera = Object.assign({}, c, { angle }); emit('camera', A6K.state.camera); }
    fire('view.angle', { angle });
  }
  A6K.setAngle = setAngle;

  /* ---------------- layout and docks (WorkbenchView) ---------------- */

  const DOCKS = {
    tools: { pref: 'dock.tools', size: 'dock.tools.width', def: 320, min: 290, max: 480, prop: 'width', dir: 1, handle: 'handle-tools' },
    inspector: { pref: 'dock.inspector', size: 'dock.inspector.width', def: 290, min: 250, max: 420, prop: 'width', dir: -1, handle: 'handle-inspector' },
    console: { pref: 'dock.console', size: 'dock.console.height', def: 230, min: 130, max: 520, prop: 'height', dir: -1, handle: 'handle-console' },
  };

  A6K.dockVisible = (name) => A6K.prefs.get(DOCKS[name].pref, true) !== false;
  A6K.setDock = function (name, show) {
    if (!DOCKS[name]) return;
    A6K.prefs.set(DOCKS[name].pref, !!show);
    applyLayout();
  };
  A6K.toggleDock = (name) => A6K.setDock(name, !A6K.dockVisible(name));

  function dockSize(name) {
    const d = DOCKS[name];
    const v = Number(A6K.prefs.get(d.size, d.def));
    return Math.min(d.max, Math.max(d.min, isFinite(v) ? v : d.def));
  }

  function applyLayout() {
    for (const name of Object.keys(DOCKS)) {
      const d = DOCKS[name];
      const el = document.getElementById(name);
      const handle = document.getElementById(d.handle);
      if (!el) continue;
      const shown = A6K.dockVisible(name);
      el.hidden = !shown;
      if (handle) handle.hidden = !shown;
      el.style[d.prop] = dockSize(name) + 'px';
    }
    updateToolbar();
    emit('layout', { tools: A6K.dockVisible('tools'), inspector: A6K.dockVisible('inspector'), console: A6K.dockVisible('console') });
    window.dispatchEvent(new Event('resize'));
  }
  A6K.applyLayout = applyLayout;

  function setupHandles() {
    for (const name of Object.keys(DOCKS)) {
      const d = DOCKS[name];
      const handle = document.getElementById(d.handle);
      const el = document.getElementById(name);
      if (!handle || !el) continue;
      const vertical = d.prop === 'width';
      handle.addEventListener('pointerdown', (e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        handle.setPointerCapture(e.pointerId);
        const origin = dockSize(name);
        const start = vertical ? e.clientX : e.clientY;
        let size = origin;
        document.body.classList.add(vertical ? 'resizing-x' : 'resizing-y');
        let frame = 0;
        const move = (ev) => {
          const delta = (vertical ? ev.clientX : ev.clientY) - start;
          size = Math.min(d.max, Math.max(d.min, origin + delta * d.dir));
          el.style[d.prop] = size + 'px';
          if (!frame) frame = requestAnimationFrame(() => { frame = 0; window.dispatchEvent(new Event('resize')); });
        };
        const up = () => {
          handle.removeEventListener('pointermove', move);
          handle.removeEventListener('pointerup', up);
          handle.removeEventListener('pointercancel', up);
          document.body.classList.remove('resizing-x', 'resizing-y');
          A6K.prefs.set(d.size, Math.round(size));
          emit('layout', { tools: A6K.dockVisible('tools'), inspector: A6K.dockVisible('inspector'), console: A6K.dockVisible('console') });
        };
        handle.addEventListener('pointermove', move);
        handle.addEventListener('pointerup', up);
        handle.addEventListener('pointercancel', up);
      });
      handle.addEventListener('dblclick', () => {
        A6K.prefs.set(d.size, d.def);
        applyLayout();
      });
    }
  }

  /* ---------------- toolbar (BenchToolbar) ---------------- */

  const tb = {};

  function dockToggle(iconName, help, dock) {
    const b = h('button', { class: 'btn dock-toggle', type: 'button', title: help, attrs: { 'aria-label': help } }, icon(iconName, 16));
    b.addEventListener('click', () => A6K.toggleDock(dock));
    return b;
  }

  function buildToolbar(root) {
    root.replaceChildren();
    tb.tools = dockToggle('sidebar-left', 'Tools dock · ⌥⌘T', 'tools');
    tb.power = h('button', { class: 'btn', type: 'button', title: 'Power · O' }, icon('power', 15), h('span', null, 'Power'));
    tb.power.addEventListener('click', () => fire('cam.power', {}));
    tb.restart = h('button', { class: 'btn', type: 'button', title: 'Cold restart of the engine · ⌘R' }, icon('restart', 15), h('span', null, 'Restart'));
    tb.restart.addEventListener('click', () => fire('eng.start', {}));
    tb.boot = menuButton('bolt', 'Boot', 'Warm reset, wake-up and boot modes', bootItems);
    tb.checkpoint = menuButton('clock', 'Checkpoint', 'Save or restore the NAND and card · ⇧⌘S', checkpointItems);

    tb.seg = h('div', { class: 'seg', title: 'Camera view · ⌘1 ⌘2 ⌘3', attrs: { role: 'radiogroup', 'aria-label': 'Camera view' } });
    tb.segButtons = ['Rear', 'Top', 'LCD'].map((name) => {
      const b = h('button', { type: 'button', attrs: { role: 'radio' } }, name);
      b.addEventListener('click', () => setAngle(name));
      tb.seg.append(b);
      return b;
    });

    tb.dot = h('span', { class: 'dot' });
    tb.statusText = h('span', { class: 'text' }, 'Off');
    tb.status = h('div', { class: 'status' }, tb.dot, tb.statusText);
    tb.gdb = h('span', { class: 'gdb' }, 'GDB socket');
    tb.console = dockToggle('console-bottom', 'Console · ⌘`', 'console');
    tb.inspector = dockToggle('sidebar-right', 'Inspector dock · ⌥⌘I', 'inspector');
    tb.gear = h('button', { class: 'btn gear-btn', type: 'button', title: 'Settings · ⌘,', attrs: { 'aria-label': 'Settings' } }, icon('gear', 16));
    tb.gear.addEventListener('click', () => A6K.openSettings());

    root.append(
      tb.tools, h('div', { class: 'tb-divider' }), tb.power, tb.restart, tb.boot, tb.checkpoint,
      h('div', { class: 'spacer' }), h('div', { class: 'seg-box' }, tb.seg), h('div', { class: 'spacer' }),
      tb.status, tb.gdb, h('div', { class: 'tb-divider' }), tb.console, tb.inspector, tb.gear);
    updateToolbar();
  }

  function menuButton(iconName, label, help, items) {
    const b = h('button', { class: 'btn menu-btn', type: 'button', title: help, attrs: { 'aria-haspopup': 'menu' } },
      icon(iconName, 15), h('span', null, label), h('span', { class: 'chev-box' }, icon('chevron-down', 11)));
    b.addEventListener('click', () => { if (!b.disabled) A6K.menu(b, items()); });
    return b;
  }

  function bootItems() {
    const c = cam();
    return [
      { header: 'Reset without restarting the engine' },
      { label: c.idleSleep ? 'Wake Up' : 'Warm Reset', disabled: !c.ready, action: () => fire('eng.softReset') },
      { separator: true },
      { header: 'Cold boot into' },
      { label: 'Shooting Screen', action: () => fire('eng.start', { bootMode: 'normal' }) },
      { label: 'Menu', action: () => fire('eng.start', { bootMode: 'normal', navigate: 'm' }) },
      { label: 'Playback', action: () => fire('eng.start', { bootMode: 'normal', navigate: 'p' }) },
      { label: 'Firmware Updater', action: () => fire('eng.start', { bootMode: 'updater' }) },
    ];
  }

  function checkpointItems() {
    const c = cam();
    const items = [{ label: 'Save Checkpoint', action: () => A6K.saveCheckpoint() }];
    const list = c.checkpoints || [];
    if (list.length) {
      items.push({ separator: true }, { header: 'Restore' });
      for (const cp of list.slice(0, 8)) items.push({ label: cp.name, action: () => A6K.restoreCheckpoint(cp) });
    }
    return items;
  }

  function updateToolbar() {
    if (!tb.power) return;
    const c = cam();
    const importing = inspectorImporting();
    tb.tools.classList.toggle('shown', A6K.dockVisible('tools'));
    tb.tools.setAttribute('aria-pressed', String(A6K.dockVisible('tools')));
    tb.console.classList.toggle('shown', A6K.dockVisible('console'));
    tb.console.setAttribute('aria-pressed', String(A6K.dockVisible('console')));
    tb.inspector.classList.toggle('shown', A6K.dockVisible('inspector'));
    tb.inspector.setAttribute('aria-pressed', String(A6K.dockVisible('inspector')));

    tb.power.classList.toggle('on', !!c.powerOn);
    tb.power.setAttribute('aria-pressed', String(!!c.powerOn));
    tb.power.disabled = !!(c.starting || importing);
    tb.restart.disabled = !!c.starting;
    tb.boot.disabled = !!(c.starting || importing);
    tb.checkpoint.disabled = !!(c.starting || importing);
    if (tb.boot.disabled || tb.checkpoint.disabled) {
      if (menuState && (menuState.anchor === tb.boot || menuState.anchor === tb.checkpoint)) closeMenu();
    }

    const angle = c.angle || 'Rear';
    tb.segButtons.forEach((b) => {
      const on = b.textContent === angle;
      b.classList.toggle('on', on);
      b.setAttribute('aria-checked', String(on));
    });

    const status = c.status || (A6K.connection === 'open' ? 'Off' : 'Not connected');
    tb.dot.className = 'dot' + (status === 'Running' ? ' green' : status === 'Off' || status === 'Not connected' ? '' : ' orange');
    tb.statusText.textContent = c.idleSleep ? 'Power save' : status;
    tb.status.title = c.idleSleep ? 'Press Menu, Playback or the shutter to wake the camera' : status;

    const port = c.gdbTCPPort;
    tb.gdb.textContent = port != null ? 'GDB :' + port : 'GDB socket';
    tb.gdb.classList.toggle('ready', !!c.ready);
    tb.gdb.title = port != null ? 'target remote 127.0.0.1:' + port : 'target remote ' + (c.gdbSocketPath || '');
  }

  /* ---------------- connection banner ---------------- */

  let bannerTimer = null;
  function updateBanner() {
    const banner = document.getElementById('banner');
    if (!banner) return;
    document.getElementById('app').classList.toggle('offline', A6K.connection !== 'open');
    if (A6K.connection === 'open') {
      clearTimeout(bannerTimer);
      bannerTimer = null;
      banner.hidden = true;
      return;
    }
    const show = () => {
      if (A6K.connection === 'open') return;
      if (keyMissing) {
        banner.className = 'error';
        banner.replaceChildren(h('span', null, 'This page needs the access link.'),
          h('span', { class: 'secondary' }, 'Open the link from the app\u2019s Settings \u203a Web (Copy Link or Open in Browser).'));
        banner.hidden = false;
        return;
      }
      let text;
      if (byeReason) text = 'The emulator closed the connection: ' + byeReason;
      else if (!everOpen && failures === 0) text = 'Connecting to the emulator…';
      else text = 'Not connected to the emulator. Reconnecting…';
      const parts = [h('span', { class: 'spinner' }), h('span', null, text)];
      if (failures >= 3 || byeReason) {
        parts.push(h('span', { class: 'secondary' },
          'Is the Mac app running with Settings › Web on? If the access key changed, open the link from there again.'));
      }
      parts.push(h('button', { class: 'btn sm', type: 'button', onClick: () => A6K.reconnect() }, 'Reconnect'));
      banner.className = byeReason || failures >= 3 ? 'error' : '';
      banner.replaceChildren(...parts);
      banner.hidden = false;
    };
    if (keyMissing || !banner.hidden || everOpen || failures > 0) show();
    else if (!bannerTimer) bannerTimer = setTimeout(() => { bannerTimer = null; show(); }, 700);
  }

  /* ---------------- overlay windows: Settings, Keyboard Shortcuts, NAND Studio ---------------- */

  function windowFrame(title, cls, onClose) {
    const close = h('button', { class: 'win-close', type: 'button', title: 'Close', attrs: { 'aria-label': 'Close' } });
    close.addEventListener('click', onClose);
    const name = h('span', { class: 'win-name' }, title);
    const bar = h('div', { class: 'win-title' }, close, name);
    const body = h('div', { class: 'win-body' });
    const win = h('div', { class: 'win ' + cls, attrs: { role: 'dialog', 'aria-modal': 'true' }, tabIndex: -1 }, bar, body);
    return { win, bar, body, name };
  }

  function openModal(id, build) {
    const root = document.getElementById(id);
    closeMenu();
    if (!root.hidden) return root;
    root.replaceChildren(build());
    root.hidden = false;
    root.onpointerdown = (e) => { if (e.target === root) closeModal(id); };
    const win = root.firstElementChild;
    setTimeout(() => win && win.focus && win.focus({ preventScroll: true }), 0);
    return root;
  }
  function closeModal(id) {
    const root = document.getElementById(id);
    if (!root || root.hidden) return;
    root.hidden = true;
    root.replaceChildren();
    if (id === 'settings') settingsView = null;
  }

  A6K.openStudio = function () {
    const root = document.getElementById('studio');
    if (A6K.modules.studio && A6K.modules.studio.show) A6K.modules.studio.show();
    else if (root) root.hidden = false;
  };
  A6K.closeStudio = function () {
    if (A6K.modules.studio && A6K.modules.studio.hide) A6K.modules.studio.hide();
    else { const root = document.getElementById('studio'); if (root) root.hidden = true; }
  };

  /* ----- ShortcutList ----- */

  const SHORTCUT_GROUPS = [
    ['Camera body', [
      ['O', 'Power on / off'],
      ['S (hold)', 'Shutter half-press (focus)'],
      ['Space', 'Shutter full press'],
      ['M', 'MENU'], ['F', 'Fn'], ['A', 'AEL'], ['C', 'C1'],
      ['P', 'Playback'], ['⌫', 'Delete / C2'], ['H', 'Flash pop-up'],
      ['R', 'MOVIE (recording is not emulated)'],
      ['V', 'Viewfinder-only display'],
    ]],
    ['Wheel and dials', [
      ['← ↑ → ↓', 'Control wheel directions'],
      ['Return', 'Centre button (OK)'],
      ['[  ]', 'Turn the control wheel'],
      [',  .', 'Turn the top control dial'],
      ['Page Up / Down', 'Turn the mode dial'],
    ]],
    ['Window', [
      ['⌘1  ⌘2  ⌘3', 'Rear, Top and LCD view'],
      ['⌘S', 'Save an LCD screenshot'],
      ['⇧⌘C', 'Copy the LCD image'],
      ['⌘R', 'Restart the camera'],
      ['⌥⌘T  ⌥⌘I  ⌘`', 'Tools dock, inspector dock, console'],
      ['⇧⌘S', 'Save a checkpoint'],
      ['?  or  ⌘/', 'Show keys on the camera'],
      ['⌘,', 'Settings'],
    ]],
  ];
  A6K.shortcutGroups = SHORTCUT_GROUPS;

  function shortcutForm() {
    return h('div', { class: 'form' }, SHORTCUT_GROUPS.map(([title, items]) =>
      formSection(title, items.map(([key, text]) =>
        h('div', { class: 'form-row' }, h('span', { class: 'form-label' }, text), h('span', { class: 'kbd' }, key))))));
  }

  A6K.openShortcuts = function () {
    openModal('shortcuts', () => {
      const f = windowFrame('Keyboard Shortcuts', 'shortcuts-win', () => closeModal('shortcuts'));
      f.body.append(shortcutForm());
      return f.win;
    });
  };

  /* ----- Form(.grouped) helpers ----- */

  function formSection(title, rows) {
    return h('div', { class: 'form-sec' }, title ? h('div', { class: 'form-head' }, title) : null, h('div', { class: 'form-box' }, rows));
  }
  function formRow(label, control) {
    return h('div', { class: 'form-row' }, h('span', { class: 'form-label' }, label), control);
  }
  function formValue(text, cls) {
    return h('span', { class: 'form-value' + (cls ? ' ' + cls : '') }, text);
  }
  function caption(text) { return h('div', { class: 'form-row caption' }, text); }
  function btn(label, onClick, cls) {
    const b = h('button', { class: 'btn' + (cls ? ' ' + cls : ''), type: 'button' }, label);
    b.addEventListener('click', (e) => { if (!b.disabled) onClick(e, b); });
    return b;
  }
  function popup(options, onChange) {
    const s = h('select', { class: 'select' }, options.map(([value, label]) => h('option', { value: String(value) }, label)));
    s.addEventListener('change', () => { onChange(s.value); s.blur(); });
    return s;
  }
  function switchControl(onChange) {
    const input = h('input', { type: 'checkbox' });
    input.addEventListener('change', () => { onChange(input.checked); input.blur(); });
    return { input, el: h('label', { class: 'switch' }, input) };
  }

  /* ----- CameraSettings ----- */

  const SETTINGS_TABS = [
    ['General', 'camera'],
    ['Display', 'display'],
    ['Engine', 'cpu'],
    ['Web', 'globe'],
    ['Controls', 'keyboard'],
  ];
  let settingsView = null;

  function settingsGeneral() {
    const cardValue = formValue('No card');
    const insert = btn('Insert 4 GB Card', () => fire('card.create'));
    const choose = btn('Choose Image…', (e, b) => {
      const c = cam();
      const images = c.cardImages || [];
      const items = images.length
        ? images.map((name) => ({ label: name, checked: name === c.card, action: () => fire('card.insert', { name }) }))
        : [{ label: 'No card images in the data folder', disabled: true }];
      A6K.menu(b, [{ header: 'Card images in the data folder' }].concat(items));
    });
    const eject = btn('Eject', () => fire('card.eject'));
    const cardPath = h('span', { class: 'form-value head', title: '' }, h('span', null, ''));
    const cardButtons = h('div', { class: 'form-row buttons' }, insert, choose, eject, h('span', { class: 'spacer' }));
    const cardWhere = formRow('Location', cardPath);
    const cardError = caption('');
    cardError.classList.add('err');

    const photoValue = formValue('None');
    let photoUpload = null;
    const photoProgress = h('progress', { class: 'progress', max: 1, value: 0 });
    const photoProgressRow = h('div', { class: 'form-row' }, photoProgress);
    const choosePhoto = btn('Choose Photo…', async () => {
      const files = await A6K.pickFiles({ accept: 'image/*' });
      if (!files.length) return;
      photoUpload = 0;
      update();
      try {
        let file = files[0];
        // a6k-web (no image decoders of its own for JPEG, HEIC, …) asks for PNG: the browser decodes the photo.
        if (cam().photoNeedsPNG) file = await photoAsPNG(file);
        const session = await A6K.upload([file], { onProgress: (p) => { photoUpload = p; photoProgress.value = p; } });
        photoUpload = null;
        update();
        await A6K.act('photo.set', { session });
      } catch (e) {
        A6K.alert({ title: 'Could not use the photo', text: e.message });
      } finally {
        photoUpload = null;
        update();
      }
    });
    const clearPhoto = btn('Clear', () => fire('photo.clear'));
    const photoCaption = caption('');

    const el = h('div', { class: 'form' },
      formSection('Virtual SD card', [
        formRow('Card', cardValue),
        cardButtons,
        cardWhere,
        caption('Insert or eject restarts the camera. The 4 GB card is blank on first use and keeps its contents when ejected. Chosen images are writable by the camera.'),
        cardError,
      ]),
      formSection('Live-view input', [
        formRow('Photo', photoValue),
        h('div', { class: 'form-row buttons' }, choosePhoto, clearPhoto),
        photoProgressRow,
        photoCaption,
      ]));

    function update() {
      const c = cam();
      cardValue.textContent = c.card || 'No card';
      cardValue.title = c.card || '';
      const starting = !!c.starting;
      insert.disabled = starting;
      choose.disabled = starting;
      eject.disabled = starting || !c.card;
      const path = c.card && c.folder ? c.folder.replace(/\/$/, '') + '/' + c.card : '';
      cardPath.firstChild.textContent = path;
      cardPath.title = path;
      cardWhere.hidden = !path;
      cardError.textContent = c.cardError || '';
      cardError.hidden = !c.cardError;

      photoValue.textContent = c.inputPhotoName || 'None';
      const busy = starting || inspectorImporting();
      choosePhoto.disabled = busy || photoUpload !== null;
      clearPhoto.disabled = busy || !c.inputPhotoName;
      photoProgressRow.hidden = photoUpload === null;
      photoCaption.textContent = c.inputPhotoError ||
        'The emulator has no image sensor. Live view shows this photo in grayscale and photos you take are made from it in colour; without one they show colour bars. Changing it restarts the camera.';
      photoCaption.classList.toggle('err', !!c.inputPhotoError);
    }
    return { el, update };
  }

  function settingsDisplay() {
    const rate = popup([[4, 'Low overhead (4 fps)'], [8, 'Balanced (8 fps)'], [15, 'Smooth (15 fps)']],
      (v) => fire('set.lcdRate', { value: Number(v) }));
    const scaling = popup([[0, 'Smooth'], [1, 'Sharp pixels']], (v) => fire('set.lcdScaling', { value: Number(v) }));
    const save = btn('Save LCD Screenshot', () => A6K.saveScreenshot());
    const copy = btn('Copy LCD Image', () => A6K.copyScreenshot());
    const el = h('div', { class: 'form' },
      formSection('LCD', [
        formRow('Refresh rate', h('span', { class: 'form-control' }, rate)),
        formRow('Scaling', h('span', { class: 'form-control' }, scaling)),
        caption('The refresh rate is how often the window copies the camera\'s 640×480 LCD. Lower rates use less Mac CPU; the camera itself runs at the same speed.'),
      ]),
      formSection('Screenshots', [
        h('div', { class: 'form-row buttons' }, save, copy),
        caption('Screenshots are saved at 1280×720, the panel\'s 16:9 shape. The browser saves them to its downloads folder.'),
      ]));
    function update() {
      const c = cam();
      if (document.activeElement !== rate) rate.value = String(c.lcdRate || 8);
      if (document.activeElement !== scaling) scaling.value = String(c.lcdScaling || 0);
      const off = !c.powerOn || !c.hasFrame;
      save.disabled = off;
      copy.disabled = off;
    }
    return { el, update };
  }

  function settingsEngine() {
    const threadsText = h('span', null, '4');
    const up = h('button', { type: 'button', attrs: { 'aria-label': 'Increment' } }, icon('chevron-up', 9));
    const down = h('button', { type: 'button', attrs: { 'aria-label': 'Decrement' } }, icon('chevron-down', 9));
    const step = (d) => {
      const v = Math.min(8, Math.max(1, (Number(cam().gpuThreads) || 4) + d));
      fire('set.gpuThreads', { value: v });
    };
    up.addEventListener('click', () => step(1));
    down.addEventListener('click', () => step(-1));
    const stepper = h('span', { class: 'stepper' }, threadsText, h('span', { class: 'stepper-buttons' }, up, down));
    const speaker = switchControl((on) => fire('set.speaker', { on }));
    const serial = switchControl((on) => fire('set.serialConsole', { on }));
    const folder = h('span', { class: 'form-value head' }, h('span', null, ''));
    const restart = btn('Restart Camera', () => fire('eng.start', {}));
    const el = h('div', { class: 'form' },
      formSection('Emulation', [
        formRow('Engine', formValue('QEMU · ARM software emulation')),
        formRow('GPU threads', h('span', { class: 'form-control' }, stepper)),
        caption('Host threads that draw large GPU jobs such as Android app screens. Applies the next time the camera starts.'),
      ]),
      formSection('Sound', [
        formRow('Camera speaker', h('span', { class: 'form-control' }, speaker.el)),
        caption('Plays the camera\'s own beeps (focus lock, self-timer, menu warnings) through the Mac\'s sound output. Turn on Setup › Audio signals on the camera. Also in the workbench\'s Hardware section; takes effect at once.'),
      ]),
      formSection('Guest shell', [
        formRow('Root shell on UART 2', h('span', { class: 'form-control' }, serial.el)),
        caption('Starts the camera with console=ttyAM1, which gives the firmware\'s own root shell to the console\'s Shell tab. Off uses the stock kernel command line. Applies the next time the camera starts.'),
      ]),
      formSection('Data', [
        formRow('Folder', folder),
        h('div', { class: 'form-row buttons' }, h('span', { class: 'spacer' }), restart),
        caption('The folder holds the working NAND, its snapshots, virtual SD cards and the engine log. The NAND tab of the tools dock can reset the NAND or import a dump.'),
      ]));
    function update() {
      const c = cam();
      const threads = Number(c.gpuThreads) || 4;
      threadsText.textContent = String(threads);
      up.disabled = threads >= 8;
      down.disabled = threads <= 1;
      speaker.input.checked = !!c.speaker;
      serial.input.checked = !!c.serialConsole;
      folder.firstChild.textContent = c.folder || '';
      folder.title = c.folder || '';
      restart.disabled = !!c.starting;
    }
    return { el, update };
  }

  /// The photo decoded by the browser and re-encoded as PNG, at most 2048 px on its long side (the Mac app reads the
  /// photo through a 2048 px thumbnail as well), EXIF orientation applied.
  async function photoAsPNG(file) {
    let bitmap;
    try { bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' }); }
    catch (e) { throw new Error('This browser cannot read “' + file.name + '”.'); }
    const scale = Math.min(1, 2048 / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    if (bitmap.close) bitmap.close();
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
    if (!blob) throw new Error('Could not convert “' + file.name + '”.');
    const name = file.name.replace(/\.[^.]*$/, '') + '.png';
    return new File([blob], name, { type: 'image/png' });
  }

  // WebSettings (WebBridge.swift), read-only: the page has no action that changes the server it is talking to.
  function settingsWeb() {
    const enabled = switchControl(() => {});
    enabled.input.disabled = true;
    const lan = switchControl(() => {});
    lan.input.disabled = true;
    const port = h('input', { class: 'field port', type: 'text', disabled: true, attrs: { 'aria-label': 'Port' } });
    const lanCaption = caption('');
    const status = formValue('');
    const link = h('div', { class: 'form-row link mono selectable' }, '');
    const howTo = caption('');
    const el = h('div', { class: 'form' },
      formSection('Web interface', [
        formRow('Web interface', h('span', { class: 'form-control' }, enabled.el)),
        formRow('Port', h('span', { class: 'form-control' }, port)),
        formRow('Allow other devices on this network', h('span', { class: 'form-control' }, lan.el)),
        lanCaption,
      ]),
      formSection('Link', [
        formRow('Status', status),
        link,
        howTo,
      ]));
    function update() {
      const w = cam().web || {};
      const on = A6K.connection === 'open';
      enabled.input.checked = true;
      lan.input.checked = !!w.lan;
      port.value = w.port != null ? String(w.port) : (location.port || '');
      const machine = w.headless ? 'this computer' : 'this Mac';
      lanCaption.textContent = w.lan
        ? 'Any device on this network that has the link can use the camera, type into its root shell and send QEMU monitor commands, which run programs as you. The connection is plain HTTP: anyone who can watch the network traffic sees the access key and everything you do. Use it only on a network you trust and turn it off when you do not need it.'
        : 'Only ' + machine + ' can open the page. The page controls the camera, its root shell and the QEMU monitor.';
      lanCaption.classList.toggle('warn', !!w.lan);
      status.textContent = on
        ? 'Running on ' + (w.lan ? 'all interfaces' : '127.0.0.1') + ':' + (w.port != null ? w.port : location.port)
        : 'Not connected';
      // The page never shows the access key (it keeps it in its own storage, out of sight).
      link.textContent = location.origin + '/';
      howTo.textContent = w.headless
        ? 'A browser that opened the link once stays signed in. The a6k-web command sets these: --port, --lan, and --new-key for a new access key (which signs every browser out); "a6k-web link" prints the link.'
        : 'A browser that opened the link once stays signed in; New Access Key signs every browser out. Change these settings, copy the link with its access key or make a new key in the Mac app\'s Settings › Web.';
    }
    return { el, update };
  }

  A6K.openSettings = function (tab) {
    const names = SETTINGS_TABS.map((t) => t[0]);
    let current = names.includes(tab) ? tab : A6K.prefs.get('settings.tab', 'General');
    if (!names.includes(current)) current = 'General';
    const root = document.getElementById('settings');
    if (!root.hidden && settingsView) { settingsView.select(current); return; }
    openModal('settings', () => {
      const f = windowFrame(current, 'settings-win', () => closeModal('settings'));
      const tabs = h('div', { class: 'settings-tabs', attrs: { role: 'tablist' } });
      const body = h('div', { class: 'settings-body' });
      f.body.replaceWith(tabs, body);
      const buttons = {};
      for (const [name, ic] of SETTINGS_TABS) {
        const b = h('button', { type: 'button', attrs: { role: 'tab' } }, icon(ic, 20), h('span', null, name));
        b.addEventListener('click', () => select(name));
        buttons[name] = b;
        tabs.append(b);
      }
      let pane = null;
      function select(name) {
        current = name;
        A6K.prefs.set('settings.tab', name);
        f.name.textContent = name;
        for (const n of Object.keys(buttons)) {
          buttons[n].classList.toggle('on', n === name);
          buttons[n].setAttribute('aria-selected', String(n === name));
        }
        if (name === 'Controls') pane = { el: shortcutForm(), update() {} };
        else if (name === 'Display') pane = settingsDisplay();
        else if (name === 'Engine') pane = settingsEngine();
        else if (name === 'Web') pane = settingsWeb();
        else pane = settingsGeneral();
        body.replaceChildren(pane.el);
        body.scrollTop = 0;
        pane.update();
      }
      settingsView = { select, update: () => pane && pane.update() };
      select(current);
      return f.win;
    });
  };
  A6K.closeSettings = () => closeModal('settings');

  /* ---------------- keyboard (the NSEvent monitor of A6KEmulator and EmulatorCommands) ---------------- */

  const ARROWS = { ArrowLeft: 'left', ArrowRight: 'right', ArrowDown: 'down', ArrowUp: 'up' };
  const SPECIAL = { Enter: 'ret', Backspace: 'backspace', Delete: 'delete', ' ': 'spc' };
  const LETTERS = { m: 'm', a: 'a', f: 'f', p: 'p', c: 'c', r: 'r', h: 'h' };
  // Controls that macOS never lets keep the keyboard after a mouse click.
  const CLICKABLE = 'button, a[href], summary, input[type="checkbox"], input[type="radio"], input[type="range"]';

  function topModal() {
    for (const id of ['shortcuts', 'settings']) if (!document.getElementById(id).hidden) return id;
    return null;
  }

  function windowShortcut(e) {
    const cmd = isMac ? e.metaKey : (e.ctrlKey || e.metaKey);
    const code = e.code || '';
    const key = (e.key || '').toLowerCase();
    const c = cam();
    const digit = code.startsWith('Digit') ? code.slice(5) : null;
    const angleFor = { 1: 'Rear', 2: 'Top', 3: 'LCD' };

    // ⌥1 ⌥2 ⌥3 and ⌥` (no ⌘ or Ctrl) stand in for the ⌘ shortcuts browsers keep for themselves. They type
    // characters (¡ ™ £, a dead accent) in a text field or the shell, so they apply only outside one.
    if (!cmd && !e.ctrlKey && !e.metaKey && e.altKey && !e.shiftKey && !A6K.captureKeys) {
      if (digit && angleFor[digit]) { setAngle(angleFor[digit]); return true; }
      if (code === 'Backquote') { A6K.toggleDock('console'); return true; }
    }
    if (!cmd && !e.altKey && !e.shiftKey && code === 'F1') { A6K.openShortcuts(); return true; }
    if (!cmd) return false;
    if (!isMac && A6K.captureKeys && !e.metaKey && !e.altKey && !e.shiftKey && /^Key[A-Z]$/.test(code)) return false; // Ctrl-letter belongs to the field or shell

    if (!e.altKey && !e.shiftKey && digit && angleFor[digit]) { setAngle(angleFor[digit]); return true; }
    if (e.altKey && digit && angleFor[digit]) { setAngle(angleFor[digit]); return true; }
    if (e.altKey && !e.shiftKey && code === 'KeyT') { A6K.toggleDock('tools'); return true; }
    if (e.altKey && !e.shiftKey && code === 'KeyI') { A6K.toggleDock('inspector'); return true; }
    if (!e.shiftKey && code === 'Backquote') { A6K.toggleDock('console'); return true; }
    if (e.altKey) return false;
    if (code === 'KeyS' && e.shiftKey) { if (!c.starting && !inspectorImporting()) A6K.saveCheckpoint(); return true; }
    if (code === 'KeyS') { if (c.powerOn && c.hasFrame) A6K.saveScreenshot(); return true; }
    if (code === 'KeyC' && e.shiftKey) { if (c.powerOn && c.hasFrame) A6K.copyScreenshot(); return true; }
    if (code === 'KeyO' && e.shiftKey) { if (!c.starting && !inspectorImporting()) fire('cam.power', {}); return true; }
    if (code === 'KeyR' && !e.shiftKey) { if (!c.starting) fire('eng.start', {}); return true; }
    // Help › Keyboard Shortcuts: the native menu item has no key; ⇧⌘/ is the macOS Help shortcut.
    if (code === 'Slash' && e.shiftKey) { A6K.openShortcuts(); return true; }
    if (code === 'Slash' && !e.shiftKey) { fire('view.shortcuts', { on: !c.shortcutsVisible }); return true; }
    if (code === 'Comma' && !e.shiftKey) { A6K.openSettings(); return true; }
    return false;
  }

  function cameraKey(e, down) {
    const c = cam();
    const key = e.key || '';
    const lower = key.length === 1 ? key.toLowerCase() : key;
    const questionMark = key === '?' || (e.shiftKey && e.code === 'Slash');
    if (questionMark) {
      if (down && !e.repeat) fire('view.shortcuts', { on: !c.shortcutsVisible });
      return true;
    }
    if (lower === 's') {
      if (!e.repeat) fire('cam.focusKey', { down });
      return true;
    }
    if (lower === 'v') {
      if (down && !e.repeat) fire('view.viewfinder', { on: !c.viewfinderOnly });
      return true;
    }
    // The monitor maps Return by key code 36 only; the keypad's Enter (76) is not a camera key.
    if (e.code === 'NumpadEnter') return false;
    if (key === 'PageUp' || key === 'PageDown') {
      if (down && !e.repeat) fire('cam.stepMode', { step: key === 'PageUp' ? 1 : -1 });
      return true;
    }
    if (lower === 'o') {
      if (down && !e.repeat) fire('cam.power', {});
      return true;
    }
    const code = ARROWS[key] || SPECIAL[key] || LETTERS[lower] ||
      (key === '[' ? 'bracket_left' : key === ']' ? 'bracket_right' : key === ',' ? 'comma' : key === '.' ? 'dot' : null);
    if (!code) return false;
    if (down && !e.repeat) {
      if (code === 'bracket_left' || code === 'bracket_right') fire('cam.wheel', { ticks: code === 'bracket_right' ? 1 : -1, top: false });
      else if (code === 'comma' || code === 'dot') fire('cam.dial', { clockwise: code === 'dot' });
      else fire('cam.tap', { code, duration: code === 'spc' ? 0.6 : 0.30 });
    }
    return true;
  }

  function onKey(e, down) {
    if (e.isComposing) return;
    // Dialogs and menus first.
    if (!document.getElementById('dialog').hidden) {
      if (down && dialogKeys) dialogKeys(e);
      return;
    }
    if (menuState) { if (down) menuState.key(e); return; }
    if (down && e.key === 'Escape') {
      const modal = topModal();
      if (modal) { e.preventDefault(); closeModal(modal); return; }
    }
    if (e.defaultPrevented) return;
    if (down && windowShortcut(e)) { e.preventDefault(); return; }
    // Typing in the shell, the monitor or a text field is not camera input.
    if (A6K.captureKeys) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    // A focused control keeps Return and Space for itself (keyboard users).
    const active = document.activeElement;
    if ((e.key === 'Enter' || e.key === ' ') && active && active !== document.body &&
        active.matches(CLICKABLE) && active.matches(':focus-visible')) return;
    if (cameraKey(e, down)) e.preventDefault();
  }

  function setupKeyboard() {
    window.addEventListener('keydown', (e) => onKey(e, true));
    window.addEventListener('keyup', (e) => onKey(e, false));
    window.addEventListener('blur', () => fire('cam.release'));
    document.addEventListener('visibilitychange', () => { if (document.hidden) fire('cam.release'); });
    // Buttons do not keep keyboard focus after a click (macOS controls never take it), so Space and Return reach
    // the camera instead of pressing the last clicked button again.
    // Checkboxes and switches (a click on their label focuses them) are treated the same way.
    document.addEventListener('click', (e) => {
      if (e.detail === 0) return;   // keyboard activation keeps focus
      setTimeout(() => {
        const a = document.activeElement;
        if (a && a !== document.body && a.matches(CLICKABLE) && !a.matches(':focus-visible') && !a.closest('#dialog')) a.blur();
      }, 0);
    }, true);
    // Pop-up menus (<select>) do not keep the keyboard either once a choice is made: a native pop-up button
    // never takes focus, so the camera keys (and the arrows) go back to the camera.
    document.addEventListener('change', (e) => {
      const t = e.target;
      if (t && t.tagName === 'SELECT' && !t.closest('#dialog')) setTimeout(() => { if (document.activeElement === t) t.blur(); }, 0);
    }, true);
    // A click on the camera makes the main window key again, as on the Mac: focus left inside NAND Studio or
    // Settings would otherwise keep capturing the camera keys (camera controls do not take focus themselves).
    const camera = document.getElementById('camera');
    if (camera) {
      camera.addEventListener('pointerdown', () => {
        const a = document.activeElement;
        if (a && a !== document.body && a.closest && a.closest('#studio, #settings, #shortcuts')) a.blur();
      }, true);
    }
  }

  /* ---------------- start ---------------- */

  function start() {
    buildToolbar(document.getElementById('toolbar'));
    setupHandles();
    applyLayout();
    setupKeyboard();

    A6K.on('camera', () => {
      updateToolbar();
      if (settingsView) settingsView.update();
    });
    A6K.on('inspector', () => {
      updateToolbar();
      if (settingsView) settingsView.update();   // the photo buttons follow inspector.importing
    });
    A6K.on('connection', () => {
      updateToolbar();
      if (settingsView) settingsView.update();
    });

    const mods = A6K.modules;
    const mount = (label, fn) => { try { fn(); } catch (e) { console.error('A6K: mounting ' + label + ' failed', e); } };
    if (mods.camera && mods.camera.mount) mount('camera', () => mods.camera.mount(document.getElementById('camera')));
    if (mods.docks && mods.docks.mountTools) mount('tools dock', () => mods.docks.mountTools(document.getElementById('tools')));
    if (mods.docks && mods.docks.mountInspector) mount('inspector dock', () => mods.docks.mountInspector(document.getElementById('inspector')));
    if (mods.console && mods.console.mount) mount('console', () => mods.console.mount(document.getElementById('console')));
    if (mods.studio && mods.studio.mount) mount('studio', () => mods.studio.mount(document.getElementById('studio')));

    updateBanner();
    connect();
  }

  // app.js is a deferred script: it runs while document.readyState is already 'interactive' and the later
  // deferred modules (camera.js, docks.js, …) have not run yet. DOMContentLoaded fires only after all of them,
  // so wait for it; a timer here raced the remaining scripts and left docks unmounted.
  let started = false;
  const startOnce = () => { if (!started) { started = true; start(); } };
  if (document.readyState === 'complete') startOnce();
  else {
    document.addEventListener('DOMContentLoaded', startOnce);
    window.addEventListener('load', startOnce);
  }
})();
