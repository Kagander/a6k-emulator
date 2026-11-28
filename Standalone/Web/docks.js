/* Tools dock (ToolsDock.swift) and inspector dock (InspectorDock.swift) of the workbench. */
(function () {
  'use strict';
  const A6K = window.A6K;

  // ---- small DOM helpers -------------------------------------------------------------------------------------

  function E(tag, attrs, ...children) {
    const el = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === 'class') el.className = v;
        else if (k === 'text') el.textContent = v;
        else if (k === 'style') Object.assign(el.style, v);
        else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
        else if (k in el && typeof v !== 'string') el[k] = v;
        else el.setAttribute(k, v === true ? '' : v);
      }
    }
    append(el, children);
    return el;
  }
  function append(el, children) {
    for (const c of children) {
      if (c == null || c === false) continue;
      if (Array.isArray(c)) append(el, c);
      else el.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
    }
  }
  function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); }
  function icon(name, size) {
    try { return A6K.icon(name, size || 14); } catch (_) { return document.createTextNode(''); }
  }
  function btn(label, opts) {
    opts = opts || {};
    const b = E('button', { type: 'button', class: 'btn sm' + (opts.danger ? ' danger' : ''), title: opts.title,
      'aria-label': opts.aria });
    if (opts.icon) b.appendChild(icon(opts.icon, opts.iconSize));
    if (label) b.appendChild(document.createTextNode(label));
    if (opts.onClick) b.addEventListener('click', opts.onClick);
    return b;
  }
  function plainBtn(iconName, title, aria, onClick, size) {
    const b = E('button', { type: 'button', class: 'btn plain', title, 'aria-label': aria || title });
    b.appendChild(icon(iconName, size || 14));
    b.addEventListener('click', onClick);
    return b;
  }
  function check(text, onChange, title) {
    const input = E('input', { type: 'checkbox' });
    const label = E('label', { class: 'check', title }, input, E('span', { text }));
    input.addEventListener('change', () => onChange(input.checked, input));
    return { el: label, input };
  }
  function section(title) {
    const trailing = E('span', { class: 'trailing' });
    const head = E('div', { class: 'bsec-head' }, E('span', { class: 'title', text: title }), trailing);
    const el = E('section', { class: 'bsec' }, head);
    return {
      el,
      trailing(text) {
        if (text == null) { trailing.textContent = ''; trailing.hidden = true; } else { trailing.hidden = false; setText(trailing, text); }
      },
      add(...children) { append(el, children); return el; },
    };
  }
  function readout(label) {
    const value = E('span', { class: 'value' });
    const el = E('div', { class: 'readout' }, E('span', { class: 'label', text: label }), value);
    return {
      el,
      set(text, dim) { setText(value, text); value.classList.toggle('dim', !!dim); value.title = text; },
    };
  }
  function meter(label) {
    const fill = E('div', { class: 'fill' });
    const value = E('span', { class: 'value' });
    const el = E('div', { class: 'meter', role: 'meter', 'aria-label': label },
      E('span', { class: 'label', text: label }), E('div', { class: 'bar' }, fill), value);
    return {
      el,
      set(v) {
        const has = typeof v === 'number' && isFinite(v);
        fill.style.width = (has ? Math.min(1, Math.max(0, v)) * 100 : 0) + '%';
        setText(value, has ? (v * 100).toFixed(0) + '%' : 'N/A');
        value.classList.toggle('na', !has);
        el.setAttribute('aria-valuetext', has ? Math.trunc(v * 100) + ' percent' : 'Not available');
      },
    };
  }
  function empty(title, detail) {
    return E('div', { class: 'empty' }, E('div', { class: 't', text: title }), E('div', { class: 'd', text: detail }));
  }
  function statusLine() {
    const spinner = E('span', { class: 'spinner' });
    const text = E('span', { class: 'dk-status-text' });
    const el = E('div', { class: 'status-line' }, spinner, text);
    return {
      el,
      set(t, working) { setText(text, t || ''); text.title = t || ''; spinner.hidden = !working; },
    };
  }
  function setText(el, t) { t = t == null ? '' : String(t); if (el.textContent !== t) el.textContent = t; }
  function setDisabled(el, d) { if (el.disabled !== !!d) el.disabled = !!d; }
  function show(el, on) { if (el.hidden === !!on) el.hidden = !on; }
  /// Calls fn only when the key differs from the last call (keeps rows clickable while slices stream).
  function memo() {
    let last;
    return (key, fn) => { const k = JSON.stringify(key); if (k !== last) { last = k; fn(); } };
  }
  /// Keeps a rebuilt list at the scroll offset of the one it replaces (keep = false starts at the top).
  function replaceList(container, list, keep) {
    const prev = container.querySelector('.list');
    const top = prev && keep !== false ? prev.scrollTop : 0;
    clear(container);
    container.appendChild(list);
    if (top) list.scrollTop = top;
  }
  /// Text fields take the keyboard from the camera while focused (A6K.captureKeys).
  function captureWhileFocused(el) {
    el.addEventListener('focus', () => { A6K.captureKeys = true; });
    el.addEventListener('blur', () => { A6K.captureKeys = false; });
  }
  /// A message of the page's own (upload error, failed action) shown in a status line in place of the
  /// server's text until that text changes.
  function localNote() {
    let note = null;
    return {
      set(text, base) { note = { text, base }; },
      get(base) { if (note && note.base !== base) note = null; return note ? note.text : null; },
      clear() { note = null; },
    };
  }
  function message(e) { return (e && e.message) || String(e); }
  /// Registers fn for the events and drops it when the dock is mounted again (A6K has no off()).
  function listen(owner, names, fn) {
    const gen = owner.gen = (owner.gen || 0) + 1;
    names.forEach((k) => A6K.on(k, (v) => { if (owner.gen === gen) fn(v, k); }));
  }
  const LRM = '\u200E';
  function cam() { return A6K.state.camera || {}; }
  function insp() { return A6K.state.inspector || {}; }
  function failed(title) { return (e) => A6K.alert({ title, text: (e && e.message) || String(e) }); }
  function fmtFile(n) { return A6K.fmtBytes(n || 0, 'file'); }
  function fmtInt(n) { return A6K.fmtInt ? A6K.fmtInt(n || 0) : (n || 0).toLocaleString(); }
  function hex8(n) { return '0x' + Math.max(0, Math.floor(n || 0)).toString(16).toUpperCase().padStart(8, '0'); }
  function hasFiles(ev) {
    const types = ev.dataTransfer && ev.dataTransfer.types;
    return !!types && Array.prototype.indexOf.call(types, 'Files') >= 0;
  }
  /// Makes el a file drop target. accept(files) is called on drop; isTargeted mirrors SwiftUI's isTargeted.
  function dropTarget(el, accept, isTargeted) {
    let depth = 0;
    el.addEventListener('dragenter', (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault(); depth++; if (isTargeted) isTargeted(true);
    });
    el.addEventListener('dragover', (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault(); ev.dataTransfer.dropEffect = 'copy';
    });
    el.addEventListener('dragleave', (ev) => {
      if (!hasFiles(ev)) return;
      depth = Math.max(0, depth - 1); if (!depth && isTargeted) isTargeted(false);
    });
    el.addEventListener('drop', (ev) => {
      if (!hasFiles(ev)) return;
      ev.preventDefault(); depth = 0; if (isTargeted) isTargeted(false);
      accept(Array.from(ev.dataTransfer.files || []));
    });
  }
  function fmtDate(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return '';
    const date = d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
    const time = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
    return date + ' at ' + time;
  }
  async function copyText(text) {
    try {
      if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return; }
    } catch (_) { /* fall back */ }
    const area = E('textarea', { style: { position: 'fixed', left: '-9999px', top: '0' } });
    area.value = text;
    document.body.appendChild(area);
    area.select();
    try { document.execCommand('copy'); } catch (_) { /* nothing more to try */ }
    area.remove();
  }

  // ---- Tools dock ----------------------------------------------------------------------------------------------

  const TABS = ['Apps', 'Card', 'NAND', 'Checkpoints'];

  function mountTools(root) {
    clear(root);
    root.classList.add('dk-tools');
    let tab = A6K.prefs.get('tools.tab', 'Apps');
    if (TABS.indexOf(tab) < 0) tab = 'Apps';

    const tabButtons = {};
    const bar = E('div', { class: 'tabbar dk-tabbar', role: 'tablist' });
    const body = E('div', { class: 'dk-tools-body' });
    root.append(bar, E('div', { class: 'hair' }), body);

    const panes = { Apps: appsPane(), Card: cardPane(), NAND: nandPane(), Checkpoints: checkpointPane() };
    for (const name of TABS) {
      const b = E('button', { type: 'button', class: 'tab', role: 'tab', text: name, onclick: () => select(name) });
      tabButtons[name] = b;
      bar.appendChild(b);
      body.appendChild(panes[name].el);
    }

    function select(name) {
      const appearing = name !== tab;
      tab = name;
      A6K.prefs.set('tools.tab', name);
      for (const n of TABS) {
        tabButtons[n].classList.toggle('on', n === tab);
        tabButtons[n].setAttribute('aria-selected', n === tab ? 'true' : 'false');
        show(panes[n].el, n === tab);
      }
      if (appearing && panes[name].appear) panes[name].appear();
    }
    for (const n of TABS) show(panes[n].el, n === tab);
    for (const n of TABS) { tabButtons[n].classList.toggle('on', n === tab); }
    if (panes[tab].appear) panes[tab].appear();

    const update = () => { for (const n of TABS) panes[n].update(); };
    // One listen() call per mount: each call starts a new generation and silences the listeners of the previous one.
    listen(mountTools, ['camera', 'inspector', 'shell', 'apps', 'push', 'connection'], (v, name) => {
      if (name === 'connection') { if (v === 'open' && panes[tab].appear) panes[tab].appear(); return; }
      update();
    });
    update();
  }

  function busyNow() { const c = cam(); return !!(c.starting || insp().importing || c.importing); }

  // -- Apps

  function appsPane() {
    let showSystem = false;
    let targeted = false;
    let uploadProgress = null; // browser → Mac upload, shown in the same bar as the guest push
    const note = localNote();
    const apps = () => A6K.state.apps || {};
    const shell = () => A6K.state.shell || {};
    const shellReady = () => !!(shell().connected && cam().powerOn && !apps().working) && uploadProgress == null;

    const zoneIcon = E('span', { class: 'dk-drop-icon' }, icon('app-download', 22));
    const choose = btn('Choose APK…', { onClick: () => {
      A6K.pickFiles({ accept: '.apk' }).then((files) => { if (files && files.length) install(files); });
    } });
    const progress = E('progress', { class: 'progress dk-drop-progress', max: 1 });
    const zone = E('div', { class: 'dk-drop' }, zoneIcon,
      E('div', { class: 'dk-drop-title', text: 'Drop an .apk to install' }), choose, progress);
    dropTarget(zone, (files) => {
      if (!shellReady()) return;
      const apk = files.find((f) => /\.apk$/i.test(f.name));
      if (apk) install([apk]);
    }, (on) => { targeted = on; zone.classList.toggle('target', on); });

    const sys = check('System', (on) => { showSystem = on; update(); });
    const refresh = plainBtn('refresh', 'Read the package list', 'Refresh packages', () => run('apps.refresh'));
    const header = E('div', { class: 'dk-row dk-pkg-head' },
      E('span', { class: 'dk-head-label', text: 'Packages' }), E('span', { class: 'dk-spacer' }), sys.el, refresh);
    const content = E('div', { class: 'dk-fill' });
    const status = statusLine();
    const el = E('div', { class: 'dk-pane dk-col' }, zone, header, E('div', { class: 'hair' }), content, status.el);
    const listMemo = memo();

    function run(name, params) {
      note.clear();
      return A6K.act(name, params).catch((e) => { note.set(message(e), apps().status); update(); });
    }

    function install(files) {
      const apk = files[0];
      note.clear();
      uploadProgress = 0;
      update();
      A6K.upload([apk], { onProgress: (p) => { uploadProgress = p; update(); } })
        .then((session) => { uploadProgress = null; update(); return A6K.act('apps.install', { session }); })
        .catch((e) => { note.set(message(e), apps().status); })
        .finally(() => { uploadProgress = null; update(); });
    }

    function update() {
      const a = apps(), s = shell(), c = cam();
      const ready = shellReady();
      setDisabled(choose, !ready);
      setDisabled(refresh, !ready);
      const p = uploadProgress != null ? uploadProgress : a.progress;
      show(progress, p != null);
      if (p != null) progress.value = p;
      zone.classList.toggle('target', targeted);
      status.set(uploadProgress != null ? 'Uploading to the Mac… ' + Math.round(uploadProgress * 100) + '%'
        : (note.get(a.status) || a.status || 'Refresh to read the package list from the camera.'),
        !!a.working || uploadProgress != null);
      const packages = (a.packages || []).filter((p) => showSystem || !p.system);
      listMemo([!!s.connected, !!c.serialConsole, packages, ready], () => {
        clear(content);
        if (!s.connected) {
          content.appendChild(empty('No guest shell', c.serialConsole
            ? 'Apps are managed through the camera\'s root shell, which is available while the camera runs.'
            : 'Turn on “Root shell on UART 2” in Settings › Engine and restart the camera.'));
          return;
        }
        const list = E('div', { class: 'list dk-list' });
        for (const pkg of packages) {
          const launch = plainBtn('play', 'Launch', 'Launch ' + pkg.id, () => run('apps.launch', { id: pkg.id }), 16);
          const stop = plainBtn('stop', 'Stop its processes', 'Stop ' + pkg.id, () => run('apps.stop', { id: pkg.id }), 16);
          const trash = plainBtn('trash', 'Uninstall', 'Uninstall ' + pkg.id, () => {
            A6K.confirm({ title: 'Uninstall ' + pkg.id + '?', text: 'The package and its data are removed from the camera\'s NAND.',
              ok: 'Uninstall', destructive: true })
              .then((yes) => { if (yes) return run('apps.uninstall', { id: pkg.id }); });
          }, 16);
          [launch, stop, trash].forEach((b) => b.classList.add('dk-icon22'));
          trash.disabled = pkg.system || !ready;
          launch.disabled = stop.disabled = !ready;
          list.appendChild(E('div', { class: 'row dk-pkg' },
            E('div', { class: 'dk-pkg-text' },
              E('div', { class: 'dk-mono dk-trunc-head', title: pkg.id }, LRM + pkg.id + LRM),
              E('div', { class: 'dk-sub tertiary', text: pkg.system ? 'system' : 'installed' })),
            launch, stop, trash));
        }
        replaceList(content, list);
      });
    }
    return { el, update };
  }

  // -- Card

  function cardPane() {
    let path = '';
    let selection = null;
    let entries = null;     // null = not readable / no card
    let listError = null;
    let lastCard;           // undefined until the first camera slice
    let lastReady;
    let loadSeq = 0;
    let uploadProgress = null;
    let loading = false;
    let listedPath = null;  // path of the list on screen, to keep its scroll offset
    const note = localNote();

    const image = readout('Image');
    const cardNote = localNote(); // a failed card action, shown in the red line like camera.cardError
    const cardAct = (name, params) => {
      cardNote.clear();
      return A6K.act(name, params).catch((e) => { cardNote.set(message(e), cam().cardError); update(); });
    };
    const newCard = btn('New 4 GB', { onClick: () => cardAct('card.create') });
    // Choose… is a menu of the data folder's images: the browser cannot hand the Mac a path to a card image.
    const chooseCard = btn('Choose…', { onClick: () => {
      const c = cam();
      const names = c.cardImages || [];
      const items = names.length
        ? names.map((name) => ({ label: name, checked: name === c.card,
          action: () => cardAct('card.insert', { name }) }))
        : [{ label: 'No .img files in the data folder', disabled: true }];
      A6K.menu(chooseCard, [{ header: true, label: 'Insert and Restart' }].concat(items));
    } });
    const eject = btn('Eject', { onClick: () => cardAct('card.eject') });
    const cardErr = E('div', { class: 'dk-error' });
    const sd = section('Virtual SD card');
    sd.trailing(null);
    sd.add(image.el, E('div', { class: 'dk-row dk-gap6' }, newCard, chooseCard, eject), cardErr);

    const up = plainBtn('arrow-up', 'Parent folder', 'Parent folder', () => {
      const i = path.lastIndexOf('/');
      path = i <= 0 ? '' : path.slice(0, i);
      selection = null;
      load();
    });
    const pathText = E('span', { class: 'dk-mono dk-trunc-head dk-path dk-select' });
    const refresh = plainBtn('refresh', 'Read the card again', 'Refresh the card listing', () => load());
    const pathBar = E('div', { class: 'dk-row dk-gap6 dk-pathbar' }, up, pathText, E('span', { class: 'dk-spacer' }), refresh);

    const content = E('div', { class: 'dk-fill' });
    const addFiles = btn('Add Files…', { title: 'Powers the camera off, copies the files into this folder and starts it again',
      onClick: () => A6K.pickFiles({ multiple: true }).then((files) => inject(files), () => {}) });
    const exportBtn = btn('Export…', { onClick: () => {
      const item = selectedItem();
      if (item && item.kind === 'File') A6K.download('/download/card?path=' + encodeURIComponent(item.path));
    } });
    const bottom = E('div', { class: 'dk-row dk-gap6 dk-bottombar' }, addFiles, exportBtn, E('span', { class: 'dk-spacer' }));
    const status = statusLine();
    const el = E('div', { class: 'dk-pane dk-col' }, sd.el, pathBar, E('div', { class: 'hair' }), content,
      E('div', { class: 'hair' }), bottom, status.el);
    const listMemo = memo();

    function selectedItem() { return (entries || []).find((e) => e.path === selection); }

    function load() {
      const c = cam();
      const seq = ++loadSeq;
      if (!c.card) { entries = null; listError = null; loading = false; render(); return; }
      loading = true;
      const asked = path;
      A6K.act('card.list', { path: asked }).then((r) => {
        if (seq !== loadSeq) return;
        loading = false;
        entries = (r && r.entries) || [];
        listError = null;
        render(asked);
      }, (e) => {
        if (seq !== loadSeq) return;
        loading = false;
        entries = null;
        listError = (e && e.message) || 'The image has no FAT volume this browser can read, or the camera is writing it. Refresh to try again.';
        render();
      });
      render();
    }

    function inject(files) {
      const c = cam();
      if (!files || !files.length || !c.card || busyNow()) return;
      const directory = path.replace(/^\//, '');
      note.clear();
      uploadProgress = 0;
      update();
      A6K.upload(files, { onProgress: (p) => { uploadProgress = p; update(); } })
        .then((session) => { uploadProgress = null; update(); return A6K.act('card.inject', { session, directory }); })
        .catch((e) => { note.set(message(e), insp().imageStatus); })
        .finally(() => { uploadProgress = null; update(); });
    }

    function render(listed) {
      const c = cam();
      setText(pathText, LRM + (path ? path : '/') + LRM);
      pathText.title = path || '/';
      setDisabled(up, !path);
      const item = selectedItem();
      setDisabled(exportBtn, !(item && item.kind === 'File'));
      listMemo([entries, listError, !!c.card, loading && !entries], () => {
        if (!entries) {
          clear(content);
          listedPath = null;
          if (loading) return; // first read of this card still on its way
          const e = empty(c.card ? 'Card not readable' : 'No card inserted', listError || 'Insert a card to browse it.');
          content.appendChild(e);
          return;
        }
        const list = E('div', { class: 'list dk-list' });
        for (const it of entries) {
          const folder = it.kind === 'Folder';
          const row = E('div', { class: 'row dk-card-row' + (it.path === selection ? ' sel' : '') },
            E('span', { class: 'dk-dim-icon secondary' }, icon(folder ? 'folder' : 'doc', 14)),
            E('span', { class: 'dk-mono dk-trunc', text: it.name, title: it.name }),
            E('span', { class: 'dk-spacer' }),
            it.kind === 'File' ? E('span', { class: 'dk-sub tertiary', text: fmtFile(it.size) }) : null);
          row.dataset.path = it.path;
          row.addEventListener('click', () => {
            selection = it.path;
            for (const r of list.children) r.classList.toggle('sel', r.dataset.path === selection);
            render();
          });
          row.addEventListener('dblclick', () => { if (folder) { path = it.path; selection = null; load(); } });
          list.appendChild(row);
        }
        dropTarget(list, (files) => inject(files), (on) => list.classList.toggle('target', on));
        const shown = listed !== undefined ? listed : path;
        replaceList(content, list, listedPath === shown);
        listedPath = shown;
      });
    }

    function update() {
      const c = cam(), i = insp();
      const busy = busyNow();
      image.set(c.card || 'No card');
      [newCard, chooseCard].forEach((b) => setDisabled(b, busy));
      setDisabled(eject, busy || !c.card);
      const cardError = cardNote.get(c.cardError) || c.cardError;
      setText(cardErr, cardError || '');
      show(cardErr, !!cardError);
      setDisabled(addFiles, !c.card || busy || uploadProgress != null);
      if (uploadProgress != null) status.set('Uploading to the Mac… ' + Math.round(uploadProgress * 100) + '%', true);
      else status.set(note.get(i.imageStatus) || i.imageStatus, !!i.importing);
      if (lastCard === undefined && c.card !== undefined) load();
      else if (lastCard !== undefined && (c.card || null) !== lastCard) { path = ''; selection = null; load(); }
      else if (lastReady === false && c.ready === true) load();
      if (c.card !== undefined) lastCard = c.card || null;
      if (c.ready !== undefined) lastReady = !!c.ready;
      render();
    }
    return { el, update, appear: load };
  }

  // -- NAND

  function nandPane() {
    let importProgress = null;
    let patchProgress = null;
    let pushUpload = null;
    let pushNote = null; // local upload status before the push slice takes over
    const note = localNote(); // upload or action errors, shown in place of imageStatus until it changes

    const imageStatus = E('div', { class: 'dk-label2 dk-select' });
    const importBtn = btn('Import NAND…', { onClick: () => {
      A6K.pickFiles({}).then((files) => {
        if (!files || !files.length) return;
        note.clear();
        importProgress = 0; update();
        A6K.upload([files[0]], { onProgress: (p) => { importProgress = p; update(); } })
          .then((session) => { importProgress = null; update(); return A6K.act('nand.import', { session }); })
          .catch((e) => { note.set(message(e), insp().imageStatus); })
          .finally(() => { importProgress = null; update(); });
      }, () => {});
    } });
    const reset = btn('Reset to Clean', { onClick: () => {
      note.clear();
      A6K.act('nand.reset').catch((e) => { note.set(message(e), insp().imageStatus); update(); });
    } });
    const importBar = E('progress', { class: 'progress', max: 1 });
    const studio = btn('Open NAND Studio…', { title: 'Partition file browser, NVRAM editor and firmware checks',
      onClick: () => {
        if (typeof A6K.openStudio === 'function') A6K.openStudio();
        else if (A6K.modules && A6K.modules.studio && A6K.modules.studio.show) A6K.modules.studio.show();
      } });
    const working = section('Working NAND');
    working.trailing(null);
    working.add(imageStatus, E('div', { class: 'dk-row dk-gap6' }, importBtn, reset), importBar, E('div', {}, studio));

    const apply = btn('Apply Partition Images…', { onClick: () => {
      // Like choosePartitions: no picker without an imported logical dump (the app puts the reason in the status).
      A6K.act('nand.canApplyPartitions').then((ok) => {
        if (ok) openPatchMenu();
      }).catch((e) => { note.set(message(e), insp().imageStatus); update(); });
    } });
    function openPatchMenu() {
      A6K.menu(apply, [
        { label: 'Partition Image…', action: () => pickPatch({ multiple: false }) },
        { label: 'Unpacked Firmware Folder…', action: () => pickPatch({ directory: true }) },
      ]);
    }
    const patchBar = E('progress', { class: 'progress', max: 1 });
    const checks = E('div', { class: 'dk-col dk-gap7' });
    const patch = section('Load a patch');
    patch.trailing(null);
    patch.add(E('div', {}, apply), patchBar,
      E('div', { class: 'note', text: 'Validates a partition image or an unpacked firmware folder, writes it into a copy of the imported NAND and restarts.' }),
      checks);

    const pushBtn = btn('Push File to Guest…', { onClick: () => {
      A6K.pickFiles({}).then((files) => {
        if (!files || !files.length) return;
        const f = files[0];
        pushUpload = 0; pushNote = 'Uploading ' + f.name + ' to the Mac…'; update();
        A6K.upload([f], { onProgress: (p) => { pushUpload = p; update(); } })
          .then((session) => { pushUpload = null; pushNote = null; update(); return A6K.act('nand.push', { session }); })
          .catch((e) => { pushNote = message(e); })
          .finally(() => { pushUpload = null; update(); });
      }, () => {});
    } });
    const pushBar = E('progress', { class: 'progress', max: 1 });
    const pushText = E('div', { class: 'note dk-select' });
    const binary = section('Load a binary');
    binary.trailing(null);
    binary.add(E('div', {}, pushBtn), pushBar, pushText);

    const parts = section('Partitions');
    const partList = E('div', { class: 'dk-col dk-gap7' });
    parts.add(partList);

    const el = E('div', { class: 'dk-pane dk-scroll' }, working.el, patch.el, binary.el, parts.el);
    const checksMemo = memo(), partsMemo = memo();

    function pickPatch(opts) {
      A6K.pickFiles(opts).then((files) => {
        if (!files || !files.length) return;
        note.clear();
        patchProgress = 0; update();
        A6K.upload(files, { onProgress: (p) => { patchProgress = p; update(); } })
          .then((session) => { patchProgress = null; update(); return A6K.act('nand.partitions', { session }); })
          .catch((e) => { note.set(message(e), insp().imageStatus); })
          .finally(() => { patchProgress = null; update(); });
      }, () => {});
    }

    function update() {
      const c = cam(), i = insp(), push = A6K.state.push || {}, shell = A6K.state.shell || {};
      const busy = busyNow() || importProgress != null || patchProgress != null;
      setText(imageStatus, note.get(i.imageStatus) || i.imageStatus || '');
      setDisabled(importBtn, busy);
      setDisabled(reset, busy);
      show(importBar, importProgress != null);
      if (importProgress != null) importBar.value = importProgress;
      setDisabled(apply, busy);
      show(patchBar, patchProgress != null);
      if (patchProgress != null) patchBar.value = patchProgress;
      checksMemo(i.firmwareChecks || [], () => {
        clear(checks);
        for (const ch of i.firmwareChecks || []) { const r = readout(ch.name); r.set(ch.result); r.el.title = ch.detail || ''; checks.appendChild(r.el); }
      });

      const pp = pushUpload != null ? pushUpload : push.progress;
      setDisabled(pushBtn, !shell.connected || !c.powerOn || pp != null);
      show(pushBar, pp != null);
      if (pp != null) pushBar.value = pp;
      const text = pushNote || push.status;
      setText(pushText, text || 'Uploads to /android/a6k (RAM, executable, gone at power-off) through the root shell.');
      pushText.classList.toggle('dk-secondary', !!text);

      const partitions = i.partitions || [];
      parts.trailing(partitions.length ? String(partitions.length) : null);
      partsMemo(partitions, () => {
        clear(partList);
        if (!partitions.length) {
          partList.appendChild(E('div', { class: 'dk-label2', text: 'Import a logical NAND dump to see its partition map.' }));
        }
        for (const p of partitions) {
          const r = readout(p.name);
          r.set(hex8(p.offset) + ' · ' + fmtFile(p.capacity));
          partList.appendChild(r.el);
        }
      });
    }
    return { el, update };
  }

  // -- Checkpoints

  function checkpointPane() {
    const name = E('input', { class: 'field sm dk-grow', type: 'text', placeholder: 'Name', 'aria-label': 'Name',
      autocomplete: 'off', spellcheck: 'false' });
    captureWhileFocused(name);
    const save = btn('Save', { onClick: () => {
      const n = name.value.trim();
      A6K.act('cp.save', n ? { name: n } : {}).catch(failed('Could not save the checkpoint'));
      name.value = '';
    } });
    const sec = section('Save');
    sec.trailing(null);
    sec.add(E('div', { class: 'dk-row dk-gap6' }, name, save),
      E('div', { class: 'note', text: 'A checkpoint holds the NAND and the card as they are now. Restoring one restarts the camera; the engine cannot yet save a running machine.' }));
    const content = E('div', { class: 'dk-fill' });
    const status = statusLine();
    const el = E('div', { class: 'dk-pane dk-col' }, sec.el, content, status.el);
    const listMemo = memo();

    function update() {
      const c = cam(), i = insp();
      const busy = busyNow();
      setDisabled(save, busy);
      status.set(i.imageStatus, !!i.importing);
      const cps = c.checkpoints || [];
      listMemo([cps, busy], () => {
        if (!cps.length) {
          clear(content);
          content.appendChild(empty('No checkpoints', 'Save one before an experiment that writes to the NAND or the card.'));
          return;
        }
        const list = E('div', { class: 'list dk-list' });
        for (const cp of cps) {
          const restore = btn('Restore', { onClick: () => {
            A6K.confirm({ title: 'Restore “' + cp.name + '”?',
              text: 'The camera restarts with the NAND' + (cp.card == null ? '' : ' and card') +
                ' from this checkpoint. The current state is kept as “Before last restore”.',
              ok: 'Restore', destructive: false })
              .then((yes) => { if (yes) return A6K.act('cp.restore', { id: cp.id }); })
              .catch(failed('Restore failed'));
          } });
          restore.disabled = busy;
          const del = plainBtn('trash', 'Delete', 'Delete ' + cp.name, () => A6K.act('cp.delete', { id: cp.id }).catch(failed('Delete failed')));
          const sub = fmtDate(cp.date) + (cp.card != null ? ' · NAND + ' + cp.card : ' · NAND');
          list.appendChild(E('div', { class: 'row dk-cp' },
            E('div', { class: 'dk-pkg-text' },
              E('div', { class: 'dk-cp-name dk-trunc', text: cp.name, title: cp.name }),
              E('div', { class: 'dk-sub dk-trunc tertiary', text: sub, title: sub })),
            restore, del));
        }
        replaceList(content, list);
      });
    }
    return { el, update, appear: () => A6K.act('cp.reload').catch(() => {}) };
  }

  // ---- Inspector dock -------------------------------------------------------------------------------------------

  function mountInspector(root) {
    clear(root);
    root.classList.add('dk-inspector');
    /// A toggle whose action failed shows the state the camera still has.
    const toggled = (title) => (e) => { update(); failed(title)(e); };
    const scroller = E('div', { class: 'dk-scroll dk-insp-scroll' });
    root.appendChild(scroller);

    let gdbPort = '1234';
    let sequenceName = null;
    let lensAtBoot = null;
    let prevLens;

    // Execution
    const exec = section('Execution');
    const boot = readout('Boot');
    const fault = E('div', { class: 'dk-fault dk-select' });
    const pause = btn('Pause', { onClick: () => A6K.act('eng.pause', { on: !paused() }).catch(failed('Engine')) });
    const step = btn('Step', { title: 'Run one instruction on CPU 0 (needs the GDB stub on the private socket)',
      onClick: () => A6K.act('eng.step').catch(failed('Engine')) });
    const warm = btn('Warm Reset', { onClick: () => A6K.act('eng.softReset').catch(failed('Engine')) });
    exec.add(boot.el, fault, E('div', { class: 'dk-row dk-gap6' }, pause, step, warm));

    // CPU
    const cpu = section('CPU');
    const cores = E('div', { class: 'dk-col dk-gap7' });
    const mem = readout('Engine memory');
    cpu.add(cores, mem.el, E('div', { class: 'note', text: 'Host time of the four Cortex-A5 threads. Guest instruction rate is not measured.' }));

    // GPU
    const gpu = section('GPU');
    const busyM = meter('Busy');
    const draws = readout('Draw calls'), pixels = readout('Shaded pixels'), lists = readout('Command lists'),
      fills = readout('Fills and blits'), lcdUp = readout('LCD updates');
    gpu.add(busyM.el, draws.el, pixels.el, lists.el, fills.el, lcdUp.el);

    // Power and clocks
    const power = section('Power and clocks');
    power.trailing(null);
    const pwr = readout('Power'), bootMode = readout('Boot mode'), dial = readout('Mode dial'), lcd = readout('LCD'),
      clock = readout('Clock tree'), battery = readout('Battery');
    clock.set('N/A', true); battery.set('N/A', true);
    power.add(pwr.el, bootMode.el, dial.el, lcd.el, clock.el, battery.el,
      E('div', { class: 'note', text: 'The engine has no clock-tree or battery model yet, so the firmware sees a fixed supply.' }));

    // MMIO
    const mmio = section('MMIO activity');
    mmio.trailing(null);
    const trace = check('Trace device registers', (on) => A6K.act('set.mmioTrace', { on }).catch(toggled('MMIO trace')));
    const mmioBody = E('div', { class: 'dk-col dk-gap7' });
    mmio.add(trace.el, mmioBody);

    // Debugger
    const dbg = section('Debugger');
    const cmdText = E('span', { class: 'dk-mono dk-trunc dk-select dk-grow' });
    const copy = plainBtn('copy', 'Copy the GDB command', 'Copy the GDB command', () => copyText(gdbCommand()));
    const tcp = check('TCP port', (on) => {
      let port = null;
      // Int(gdbPort): an optional sign and digits only, no spaces.
      if (on) { const n = /^[+-]?\d+$/.test(gdbPort) ? Number(gdbPort) : NaN; port = (n >= 1024 && n <= 65535) ? n : 1234; }
      A6K.act('eng.gdb', { port }).catch(toggled('GDB stub'));
    });
    const portField = E('input', { class: 'field sm dk-port', type: 'text', placeholder: '1234', 'aria-label': 'TCP port number',
      autocomplete: 'off', spellcheck: 'false' });
    captureWhileFocused(portField);
    portField.value = gdbPort;
    portField.addEventListener('input', () => { gdbPort = portField.value; });
    const freeze = check('Freeze on panic or segfault', (on) => A6K.act('set.freeze', { on }).catch(toggled('Freeze')));
    dbg.add(E('div', { class: 'dk-row dk-gap6' }, cmdText, copy), E('div', { class: 'dk-row dk-gap6' }, tcp.el, portField), freeze.el);

    // Hardware
    const hw = section('Hardware');
    hw.trailing(null);
    const lens = check('E-mount kit lens attached', (on) => A6K.act('set.lens', { on }).catch(toggled('Lens')));
    const restart = btn('Restart', { onClick: () => { lensAtBoot = null; update(); A6K.act('eng.start', {}).catch(failed('Restart')); } });
    const lensRow = E('div', { class: 'dk-row' }, E('span', { class: 'dk-orange', text: 'Takes effect at the next start.' }),
      E('span', { class: 'dk-spacer' }), restart);
    const eye = check('Eye at the viewfinder', (on) => A6K.act('view.viewfinder', { on }).catch(toggled('Viewfinder')));
    const speaker = check('Speaker', (on) => A6K.act('set.speaker', { on }).catch(toggled('Speaker')),
      'The camera\'s beeps through the Mac\'s sound output. Needs Setup › Audio signals On in the camera.');
    const awake = check('Keep awake', (on) => A6K.act('set.keepAwake', { on }).catch(toggled('Keep awake')),
      'Presses the flash pop-up button every 30 s, which holds off the camera\'s power save');
    const slider = E('input', { type: 'range', class: 'dk-grow dk-slider', min: '0', max: '1', step: '0.01', disabled: true, 'aria-label': 'Battery' });
    slider.value = '1';
    const batteryRow = E('div', { class: 'dk-row dk-gap8', title: 'The engine has no battery model yet' },
      E('span', { class: 'dk-label2', text: 'Battery' }), slider, E('span', { class: 'dk-mono dk-tertiary', text: 'N/A' }));
    const cut = btn('Cut Power…', { danger: true, title: 'Stop the engine without a guest shutdown', onClick: () => {
      A6K.confirm({ title: 'Cut power to the virtual camera?',
        text: 'QEMU will stop immediately without flushing guest filesystem writes. This can damage the working NAND or virtual SD image.',
        ok: 'Cut Virtual Power', destructive: true })
        .then((yes) => { if (yes) return A6K.act('eng.powerCut'); })
        .catch(failed('Cut Power'));
    } });
    hw.add(lens.el, lensRow, eye.el, speaker.el, awake.el, batteryRow, E('div', {}, cut));

    // Test sequences
    const seqs = section('Test sequences');
    seqs.trailing(null);
    const picker = E('select', { class: 'select sm dk-fullw', 'aria-label': 'Sequence' });
    picker.addEventListener('change', () => { sequenceName = picker.value; update(); });
    const run = btn('Run', { onClick: () => { if (sequenceName) A6K.act('seq.run', { name: sequenceName }).catch(failed('Test sequence')); } });
    const stop = btn('Stop', { onClick: () => A6K.act('seq.stop').catch(failed('Test sequence')) });
    const seqSpin = E('span', { class: 'spinner' });
    const steps = E('span', { class: 'dk-mono dk-tertiary' });
    seqs.add(picker, E('div', { class: 'dk-row dk-gap6' }, run, stop, seqSpin, E('span', { class: 'dk-spacer' }), steps));

    // Storage activity
    const storage = section('Storage activity');
    storage.trailing(null);
    const nr = readout('NAND reads'), nw = readout('NAND writes'), nl = readout('Last NAND access'), card = readout('Card'),
      nvram = readout('NVRAM');
    storage.add(nr.el, nw.el, nl.el, card.el, nvram.el);

    scroller.append(exec.el, cpu.el, gpu.el, power.el, mmio.el, dbg.el, hw.el, seqs.el, storage.el);

    const coresMemo = memo(), mmioMemo = memo(), seqMemo = memo();
    let coreMeters = [];

    function sample() { return insp().sample || {}; }
    function paused() { const s = sample().state; return s === 'paused' || s === 'debug' || s === 'Frozen'; }
    function gdbCommand() {
      const c = cam();
      return c.gdbTCPPort != null ? 'target remote 127.0.0.1:' + c.gdbTCPPort : 'target remote ' + (c.gdbSocketPath || '');
    }

    function update() {
      const c = cam(), i = insp(), s = sample();
      const ready = !!c.ready, on = !!c.powerOn;

      // Execution
      exec.trailing(on ? (s.state || '') : 'off');
      boot.set(i.bootMilestone || '');
      setText(fault, i.bootFault || '');
      show(fault, !!i.bootFault);
      const p = paused();
      setText(pause, p ? 'Resume' : 'Pause');
      setDisabled(pause, p ? !ready : (!ready || !on));
      setDisabled(step, !ready || !p || c.gdbTCPPort != null);
      setDisabled(warm, !ready);

      // CPU
      cpu.trailing(typeof s.hostCPU === 'number' ? 'engine ' + s.hostCPU.toFixed(0) + '%' : null);
      const coreList = s.cores || [];
      coresMemo(coreList.length ? coreList.map((k) => k.id) : null, () => {
        clear(cores);
        coreMeters = coreList.length ? coreList.map((k) => meter('vCPU ' + k.id)) : [meter('vCPU')];
        coreMeters.forEach((m) => cores.appendChild(m.el));
      });
      if (coreList.length) coreList.forEach((k, n) => coreMeters[n].set(typeof k.utilization === 'number' ? k.utilization / 100 : null));
      else coreMeters[0].set(null);
      mem.set(!s.residentBytes ? 'N/A' : A6K.fmtBytes(s.residentBytes, 'memory'));

      // GPU
      const g = on ? s.gpu : null;
      const rate = (v, f) => (typeof v === 'number' ? f(v) : 'N/A');
      gpu.trailing((c.gpuThreads != null ? c.gpuThreads : '') + ' shader threads');
      busyM.set(g ? g.busy : null);
      draws.set(rate(g && g.draws, (v) => v.toFixed(0) + ' /s'));
      pixels.set(rate(g && g.megapixels, (v) => v.toFixed(2) + ' Mpx/s'));
      lists.set(rate(g && g.lists, (v) => v.toFixed(0) + ' /s'));
      fills.set(rate(g && g.fills, (v) => v.toFixed(0) + ' /s'));
      lcdUp.set(on ? (s.lcdFPS || 0).toFixed(1) + ' fps' : 'N/A');

      // Power and clocks
      pwr.set(c.idleSleep ? 'Power save (warm off)' : (on ? 'On' : 'Off'), !on);
      bootMode.set(c.bootMode === 'updater' ? 'Firmware updater' : 'Normal');
      const mode = (c.modes || []).find((m) => m[0] === c.mode);
      dial.set(mode ? mode[1] : '—');
      lcd.set(on ? (s.lcd || '') : 'N/A');

      // MMIO
      trace.input.checked = !!c.mmioTrace;
      const events = (s.mmio || []).slice(0, 10);
      mmioMemo([!!c.mmioTrace, events, c.mmioTrace ? 0 : [s.nandReads, s.nandWrites]], () => {
        clear(mmioBody);
        if (c.mmioTrace) {
          if (!events.length) mmioBody.appendChild(E('div', { class: 'dk-label2', text: 'No device events in the last second.' }));
          for (const ev of events) { const r = readout(ev.name); r.set((ev.rate || 0).toFixed(0) + ' /s'); mmioBody.appendChild(r.el); }
          mmioBody.appendChild(E('div', { class: 'note', text: 'Counts the engine\'s cxd_*, dmp_* and a6k_* trace events. Tracing slows the guest and fills the trace log.' }));
        } else {
          const r = readout('NAND');
          r.set((s.nandReads || 0) + ' rd · ' + (s.nandWrites || 0) + ' wr');
          mmioBody.appendChild(r.el);
        }
      });

      // Debugger
      dbg.trailing(ready ? 'listening' : 'off');
      const cmd = gdbCommand();
      setText(cmdText, cmd);
      cmdText.title = cmd;
      tcp.input.checked = c.gdbTCPPort != null;
      setDisabled(tcp.input, !ready);
      setDisabled(portField, c.gdbTCPPort != null);
      freeze.input.checked = !!c.freeze;

      // Hardware
      if (typeof c.lens === 'boolean') {
        if (prevLens !== undefined && prevLens !== c.lens && lensAtBoot == null) lensAtBoot = prevLens;
        prevLens = c.lens;
      }
      lens.input.checked = !!c.lens;
      show(lensRow, lensAtBoot != null && lensAtBoot !== !!c.lens);
      setDisabled(restart, !!c.starting);
      eye.input.checked = !!c.viewfinderOnly;
      speaker.input.checked = !!c.speaker;
      awake.input.checked = !!c.keepAwake;
      setDisabled(cut, !ready || !!c.starting || !!i.importing);

      // Test sequences
      const all = c.sequences || [];
      seqMemo(all.map((q) => q.name), () => {
        clear(picker);
        for (const q of all) picker.appendChild(E('option', { value: q.name, text: q.name }));
      });
      if (!all.some((q) => q.name === sequenceName)) sequenceName = all.length ? all[0].name : null;
      if (sequenceName != null && picker.value !== sequenceName) picker.value = sequenceName;
      const current = all.find((q) => q.name === sequenceName);
      const running = c.sequenceRunning != null;
      show(run, !running); show(stop, running); show(seqSpin, running);
      setDisabled(run, !ready || !on || !current);
      setText(steps, (current ? current.steps : 0) + ' steps');

      // Storage activity
      nr.set(fmtInt(s.nandReads));
      nw.set(fmtInt(s.nandWrites));
      nl.set(s.nandLast || '');
      card.set(s.sdActivity || '');
      nvram.set((i.changes || []).length + ' properties changed');
    }

    listen(mountInspector, ['camera', 'inspector'], update);
    update();
  }

  A6K.modules = A6K.modules || {};
  A6K.modules.docks = { mountTools, mountInspector };
})();
