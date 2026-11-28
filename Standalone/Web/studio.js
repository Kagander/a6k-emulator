// NAND Studio window (native: Window "NAND Studio" 790×650, InspectorWindow in HardwareInspector.swift and
// NANDStudioPanel in NANDStudioViews.swift). This module turns #studio into the floating window (title bar,
// tab view) and keeps its visibility and telemetry; app.js only calls show() and hide().
(function () {
  'use strict';
  const A6K = window.A6K;
  if (!A6K) return;
  A6K.modules = A6K.modules || {};

  // ---- small DOM helpers (text only, never innerHTML) -------------------------------------------------
  function E(tag, cls, ...kids) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    for (const k of kids.flat()) {
      if (k == null || k === false) continue;
      n.append(k instanceof Node ? k : String(k));
    }
    return n;
  }
  function setText(n, t) {
    t = t == null ? '' : String(t);
    if (n.textContent !== t) n.textContent = t;
  }
  function show(n, on) { if (n.hidden !== !on) n.hidden = !on; }
  function icon(name, size) {
    try { return A6K.icon(name, size || 14); } catch (_) { return null; }
  }
  function button(label, onclick, cls, help) {
    const b = E('button', 'btn' + (cls ? ' ' + cls : ''), label);
    b.type = 'button';
    b.addEventListener('click', (e) => { if (!b.disabled) onclick(e); });
    if (help) b.title = help;
    return b;
  }
  // Toggle in an HStack (macOS checkbox).
  function toggle(label, onchange) {
    const l = E('label', 'check');
    const i = E('input');
    i.type = 'checkbox';
    i.addEventListener('change', () => onchange(i.checked));
    l.append(i, E('span', null, label));
    l.input = i;
    return l;
  }
  // Toggle in a grouped Form (macOS switch, trailing).
  function switchToggle(label, onchange) {
    const l = E('label', 'switch');
    const i = E('input');
    i.type = 'checkbox';
    i.setAttribute('role', 'switch');
    i.setAttribute('aria-label', label);
    i.addEventListener('change', () => onchange(i.checked));
    l.append(i);
    l.input = i;
    return l;
  }
  function setCheck(t, on, disabled) {
    if (t.input.checked !== !!on) t.input.checked = !!on;
    if (t.input.disabled !== !!disabled) t.input.disabled = !!disabled;
    t.classList.toggle('disabled', !!disabled);
  }
  function field(placeholder, cls) {
    const i = E('input', 'field' + (cls ? ' ' + cls : ''));
    i.type = 'text';
    i.placeholder = placeholder;
    i.spellcheck = false;
    i.autocomplete = 'off';
    return i;
  }
  // Updates a text field from the model unless the user is typing in it (keeps focus and caret).
  function setField(i, v) {
    v = v == null ? '' : String(v);
    if (document.activeElement !== i && i.value !== v) i.value = v;
  }
  function setDisabled(n, off) { off = !!off; if (n.disabled !== off) n.disabled = off; }
  // Rebuilds `container` from `list` only when its content changed (slice objects are replaced whole, so the
  // identity check skips the JSON comparison for unrelated updates). Keeps the scroll position.
  function rebuild(container, list, build) {
    if (container._src === list) return false;
    container._src = list;
    const key = JSON.stringify(list);
    if (container._key === key) return false;
    container._key = key;
    const top = container.scrollTop;
    container.replaceChildren(...build());
    container.scrollTop = top;
    return true;
  }
  const fmtInt = (n) => (A6K.fmtInt ? A6K.fmtInt(n || 0) : Number(n || 0).toLocaleString());
  const hex8 = (n) => '0x' + (Number(n) >>> 0).toString(16).toUpperCase().padStart(8, '0');
  const hex4 = (n) => (Number(n) >>> 0).toString(16).toUpperCase().padStart(4, '0');
  // `%llu` / `0x%08llX` for 64-bit partition fields (numbers above 2^32 included).
  const hex8l = (n) => '0x' + Math.max(0, Math.floor(Number(n) || 0)).toString(16).toUpperCase().padStart(8, '0');
  const act = (name, params) => A6K.act(name, params || {}).catch((e) => { fail(e); return undefined; });
  function fail(e) {
    const text = (e && e.message) || String(e);
    if (A6K.alert) A6K.alert({ title: 'NAND Studio', text });
  }

  // Grouped form (Form + .formStyle(.grouped)), shared markup from style.css.
  function form() { return E('div', 'form st-form'); }
  function section(title) {
    const s = E('div', 'form-sec');
    if (title) s.append(E('div', 'form-head', title));
    s.box = E('div', 'form-box');
    s.append(s.box);
    return s;
  }
  // LabeledContent(label, value: text)
  function row(label, value) {
    const r = E('div', 'form-row');
    r.l = E('span', 'form-label', label);
    r.v = E('span', 'form-value st-wrap');
    if (value != null) r.v.append(value);
    r.append(r.l, r.v);
    return r;
  }
  // Control with a leading label (Picker, Toggle in a Form).
  function controlRow(label, control) {
    return E('div', 'form-row', E('span', 'form-label', label), E('div', 'form-control', control));
  }
  function textRow(...kids) { return E('div', 'form-row st-textrow', ...kids); }
  function buttonsRow(...kids) { return E('div', 'form-row buttons', ...kids); }
  function captionRow(text) { return E('div', 'form-row caption', text); }
  function caption(text) { return E('div', 'st-cap', text); }

  // ---- state ---------------------------------------------------------------------------------------
  const S = () => A6K.state.studio || {};
  const C = () => A6K.state.camera || {};
  const I = () => A6K.state.inspector || {};

  let outer, host, visible = false;
  const tabButtons = [], tabPanes = [], panes = [];
  let tab = 0;
  let uploadNote = null;           // local text while a file is uploading
  let fwNote = null;               // {text, base}: a local imageStatus (choosePartitions without a logical dump)
  let bootMode = null, seenBootMode = null;

  function busyApp() { return !!C().starting || !!I().importing; }
  // inspector.partitions is read from the imported logical dump while telemetry runs (this window is open).
  function hasLogicalNAND() { return (I().partitions || []).length > 0; }

  // Picks files, uploads them and sends `action` with the session.
  async function uploadThen(pick, action, extra) {
    let files;
    try { files = await A6K.pickFiles(pick || {}); } catch (e) { return fail(e); }
    if (!files || !files.length) return;
    return sendFiles(files, action, extra);
  }
  async function sendFiles(files, action, extra) {
    uploadNote = 'Uploading… 0%';
    update();
    try {
      const session = await A6K.upload(files, {
        onProgress: (p) => { uploadNote = 'Uploading… ' + Math.round((p || 0) * 100) + '%'; update(); },
      });
      uploadNote = null;
      update();
      await A6K.act(action, Object.assign({ session }, extra || {}));
    } catch (e) {
      uploadNote = null;
      update();
      fail(e);
    }
  }
  // NANDStudio.choose(): "Open a logical camera NAND dump" (read-only).
  const chooseDump = () => uploadThen({ multiple: false }, 'studio.open');
  // Camera.openImportedNANDInStudio(): without an imported logical dump it opens the dump picker instead.
  async function openImported() {
    if (!hasLogicalNAND()) return chooseDump();
    const r = await act('studio.openImported');
    if (r === false) chooseDump();
  }

  // Up/Down arrows move the selection of a list or table (List / Table keyboard behaviour).
  function arrowKeys(container, ids, current, select) {
    container.tabIndex = 0;
    container.addEventListener('keydown', (e) => {
      if ((e.key !== 'ArrowUp' && e.key !== 'ArrowDown') || e.metaKey || e.ctrlKey || e.altKey) return;
      e.preventDefault();
      e.stopPropagation();
      const list = ids();
      if (!list.length) return;
      const at = list.indexOf(current());
      const next = at < 0 ? (e.key === 'ArrowDown' ? 0 : list.length - 1)
        : Math.max(0, Math.min(list.length - 1, at + (e.key === 'ArrowDown' ? 1 : -1)));
      if (next === at) return;
      select(list[next]);
      const r = container.children[next];
      if (r && r.scrollIntoView) r.scrollIntoView({ block: 'nearest' });
    });
  }

  // ---- NAND & SD ---------------------------------------------------------------------------------------
  function storagePane() {
    const f = form();
    const phys = section('Physical NAND');
    const reads = row('Read transactions'), writes = row('Write transactions'), last = row('Last access');
    phys.box.append(reads, writes, last,
      captionRow('The MUMIN translation layer remaps logical partitions. QEMU reports physical blocks and pages here.'));
    const sd = section('Virtual SD');
    const sdText = E('span', 'st-wrap');
    sd.box.append(textRow(sdText));
    const map = section('Imported logical partition map');
    f.append(phys, sd, map);
    return {
      el: f,
      update() {
        const s = I().sample || {};
        setText(reads.v, fmtInt(s.nandReads));
        setText(writes.v, fmtInt(s.nandWrites));
        setText(last.v, s.nandLast || 'No transactions observed');
        setText(sdText, s.sdActivity || 'No card attached');
        const parts = I().partitions || [];
        rebuild(map.box, parts, () => parts.length
          ? parts.map((p) => row(p.name, `${hex8l(p.offset)} · ${Math.max(0, Math.floor(Number(p.capacity) || 0))} bytes`))
          : [textRow('Import a logical NAND dump to see partition boundaries.')]);
      },
    };
  }

  // ---- NVRAM ---------------------------------------------------------------------------------------
  function backupPane() {
    const wrap = E('div', 'st-vstack st-pad12 st-gap12');
    const status = E('div', 'st-secondary st-select');
    const table = E('div', 'st-table st-mono-caption');
    const head = E('div', 'st-thead',
      E('div', 'st-th', 'Property ID'), E('div', 'st-th', 'Previous'), E('div', 'st-th', 'Current'));
    const body = E('div', 'st-tbody');
    table.style.setProperty('--cols', '1fr 1fr 1fr');
    table.append(head, body);
    wrap.append(status, table,
      caption('Read-only samples of fixed-size properties in the guest’s Backup.bin RAM copy.'));
    return {
      el: wrap,
      update() {
        const i = I();
        setText(status, i.backupStatus || 'Waiting for guest Backup.bin');
        const changes = i.changes || [];
        rebuild(body, changes, () => changes.map((c) => E('div', 'st-tr',
          E('div', 'st-td', c.property), E('div', 'st-td st-select', c.previous), E('div', 'st-td st-select', c.current))));
      },
    };
  }

  // ---- Firmware ---------------------------------------------------------------------------------------
  function firmwarePane() {
    const f = form();
    const boot = section('Boot mode');
    const picker = E('select', 'select');
    // Camera.BootMode raw values.
    picker.append(new Option('Normal Boot', 'normal'), new Option('Firmware Updater Mode', 'updater'));
    // Like the native Picker bound to camera.bootMode: the choice applies at once (and to the toolbar's Boot menu).
    picker.addEventListener('change', () => { bootMode = picker.value; act('set.bootMode', { value: picker.value }); });
    const restart = button('Restart into Selected Mode', () =>
      act('eng.start', { bootMode: bootMode || C().bootMode || 'normal' }));
    const serial = switchToggle('Route guest console to UART 2 on next boot', (on) => act('set.serialConsole', { on }));
    boot.box.append(controlRow('On next boot', picker), buttonsRow(restart),
      controlRow('Route guest console to UART 2 on next boot', serial));

    const nand = section('Private virtual NAND');
    const status = E('span', 'st-wrap st-select');
    const imp = button('Import NAND…', () => uploadThen({ multiple: false }, 'nand.import'));
    const parts = button('Apply Partitions…', () => {
      // Camera.choosePartitions: without an imported logical dump it only says so.
      if (!hasLogicalNAND()) {
        fwNote = { text: 'Import a full logical NAND dump before applying individual partitions.', base: I().imageStatus };
        update();
        return;
      }
      // NSOpenPanel takes a file or a folder; a browser picker takes one or the other.
      A6K.menu(parts, [
        { label: 'Partition Image…', action: () => uploadThen({ multiple: false }, 'nand.partitions') },
        { label: 'Unpacked fwtool Folder…', action: () => uploadThen({ directory: true }, 'nand.partitions') },
      ]);
    });
    const reset = button('Reset Virtual NAND to Clean Snapshot', () => act('nand.reset'));
    const checks = E('div', 'st-group');
    nand.box.append(textRow(status), buttonsRow(imp, parts, reset),
      captionRow('Partition updates use an imported logical NAND as their base. Writes go to a local working copy.'),
      checks);
    f.append(boot, nand);
    return {
      el: f,
      update() {
        const c = C(), i = I();
        if (c.bootMode && c.bootMode !== seenBootMode) { seenBootMode = c.bootMode; bootMode = c.bootMode; }
        const want = bootMode || 'normal';
        if (picker.value !== want) picker.value = want;
        setDisabled(restart, busyApp());
        setCheck(serial, c.serialConsole);
        if (fwNote && fwNote.base !== i.imageStatus) fwNote = null;
        setText(status, uploadNote || (fwNote && fwNote.text) || i.imageStatus || 'Bundled clean NAND snapshot');
        const off = busyApp() || uploadNote != null;
        setDisabled(imp, off); setDisabled(parts, off); setDisabled(reset, off);
        const list = i.firmwareChecks || [];
        rebuild(checks, list, () => list.map((k) => row(k.name, `${k.result} · ${k.detail}`)));
      },
    };
  }

  // ---- Filesystem: Files ---------------------------------------------------------------------------------
  function filesPane() {
    const wrap = E('div', 'st-vstack st-pad12 st-files');
    const open = button('Open NAND…', chooseDump);
    const imported = button('Use Imported NAND', openImported);
    const partPicker = E('select', 'select');
    partPicker.addEventListener('change', () => act('studio.load', { partition: Number(partPicker.value) }));
    const partLabel = E('label', 'st-picker', E('span', null, 'Partition'), partPicker);
    const top = E('div', 'st-hstack', open, imported, partLabel);
    const message = E('div', 'st-cap st-select');

    // HSplitView: folder list | detail
    const split = E('div', 'st-split');
    const left = E('div', 'st-split-left');
    const upBtn = button('', () => act('studio.up'), 'plain', 'Parent folder');
    upBtn.setAttribute('aria-label', 'Parent folder');
    const upIcon = icon('arrow-up');
    if (upIcon) upBtn.append(upIcon); else upBtn.textContent = '↑';
    // Text(location).lineLimit(1).truncationMode(.middle): head shrinks with an ellipsis, tail stays.
    const locHead = E('span', 'st-loc-head'), locTail = E('span', 'st-loc-tail');
    const location = E('span', 'st-location', locHead, locTail);
    const list = E('div', 'list st-filelist');
    left.append(E('div', 'st-hstack st-lochead', upBtn, location), list);
    const divider = E('div', 'st-split-divider');
    const right = E('div', 'st-split-right');
    split.append(left, divider, right);

    let leftWidth = Number((A6K.prefs && A6K.prefs.get('studio.split', 0)) || 0);
    function applyWidth() { if (leftWidth > 0) left.style.flexBasis = leftWidth + 'px'; }
    applyWidth();
    divider.addEventListener('pointerdown', (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      divider.setPointerCapture(e.pointerId);
      const startX = e.clientX, start = left.getBoundingClientRect().width;
      const total = split.getBoundingClientRect().width;
      const move = (ev) => {
        leftWidth = Math.max(215, Math.min(total - 327 - divider.offsetWidth, start + ev.clientX - startX));
        applyWidth();
      };
      const up = () => {
        divider.removeEventListener('pointermove', move);
        divider.removeEventListener('pointerup', up);
        divider.removeEventListener('pointercancel', up);
        if (A6K.prefs) A6K.prefs.set('studio.split', Math.round(leftWidth));
      };
      divider.addEventListener('pointermove', move);
      divider.addEventListener('pointerup', up);
      divider.addEventListener('pointercancel', up);
    });

    // .dropDestination on the list: drop a same-named file to stage a replacement.
    let dragDepth = 0;
    const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
    list.addEventListener('dragenter', (e) => { if (hasFiles(e)) { dragDepth++; list.classList.add('drop'); } });
    list.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    });
    list.addEventListener('dragleave', () => { if (--dragDepth <= 0) { dragDepth = 0; list.classList.remove('drop'); } });
    list.addEventListener('drop', (e) => {
      dragDepth = 0;
      list.classList.remove('drop');
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.stopPropagation();
      if (uploadNote != null || !e.dataTransfer.files.length) return;
      sendFiles(Array.from(e.dataTransfer.files), 'studio.drop');
    });

    // Detail side
    const empty = E('div', 'st-callout st-secondary',
      'Select a file or open a folder. Drop a same-named file to stage a replacement.');
    const detail = E('div', 'st-detail');
    const name = E('div', 'st-headline');
    const info = caption('');
    const openFolder = button('Open Folder', () => { const c = S().current; if (c) act('studio.navigate', { path: c.path }); });
    const exportBtn = button('Export…', () => {
      const c = S().current;
      if (c && c.kind !== 'Folder') A6K.download('/download/studio?path=' + encodeURIComponent(c.path));
    });
    const replace = button('Replace…', () => uploadThen({ multiple: false }, 'studio.replace'));
    const revert = button('Revert', () => act('studio.revert'));
    const hexToggle = toggle('Hex', (on) => act('studio.hex', { on }));
    const fileButtons = E('span', 'st-hstack st-inline', exportBtn, replace, revert, hexToggle);
    const actions = E('div', 'st-hstack', openFolder, fileButtons);
    const previewBox = E('div', 'st-preview');
    const preview = E('pre', 'st-preview-text st-select');
    previewBox.append(preview);
    detail.append(name, info, actions, previewBox);
    right.append(empty, detail);

    const footer = E('div', 'st-hstack st-footer');
    const staged = E('span', 'st-secondary');
    const discard = button('Discard Staged', () => act('studio.discard'));
    const apply = button('Validate & Apply to Emulator', () => act('studio.apply', { virtual: false }));
    footer.append(staged, E('span', 'st-spacer'), discard, apply);

    wrap.append(top, message, split, footer);

    function select(path) {
      if (S().selected === path) return;
      markSelected(path);
      act('studio.select', { path });
    }
    function rowFor(item) {
      const r = E('div', 'row st-filerow');
      r.dataset.path = item.path;
      const ic = icon(item.kind === 'Folder' ? 'folder' : 'doc');
      r.append(ic || E('span', 'st-ic'), E('span', 'st-name', item.name), E('span', 'st-spacer'));
      if (item.changed) r.append(E('span', 'st-dot'));
      r.addEventListener('click', () => select(item.path));
      r.addEventListener('dblclick', () => { if (item.kind === 'Folder') act('studio.navigate', { path: item.path }); });
      return r;
    }
    function markSelected(path) {
      for (const r of list.children) r.classList.toggle('sel', path != null && r.dataset.path === path);
    }
    arrowKeys(list, () => (S().children || []).map((c) => c.path), () => S().selected, select);

    let lastLocation = null;
    return {
      el: wrap,
      update() {
        const s = S();
        const disabledTop = !!s.busy || busyApp() || uploadNote != null;
        setDisabled(open, disabledTop);
        setDisabled(imported, disabledTop);
        const all = s.partitions || [];
        const parts = all.filter((p) => p.capacity > 0);
        rebuild(partPicker, parts, () => parts.map((p) => new Option(p.name, String(p.number))));
        if (s.partition != null && partPicker.value !== String(s.partition)) partPicker.value = String(s.partition);
        setDisabled(partPicker, disabledTop || !all.length);
        partLabel.classList.toggle('disabled', partPicker.disabled);
        setText(message, uploadNote || s.message || '');

        setDisabled(upBtn, !s.location);
        const loc = s.location ? s.location : '/';
        const cut = Math.ceil(loc.length / 2);
        setText(locHead, loc.slice(0, cut));
        setText(locTail, loc.slice(cut));
        location.title = loc;
        const children = s.children || [];
        const fresh = rebuild(list, children, () => children.map(rowFor));
        if (fresh && s.location !== lastLocation) list.scrollTop = 0;
        lastLocation = s.location;
        markSelected(s.selected);

        const c = s.current;
        show(empty, !c);
        show(detail, !!c);
        if (c) {
          setText(name, c.name);
          setText(info, `${c.kind} · ${fmtInt(c.size)} bytes · UID ${c.uid} · GID ${c.gid} · mode ${(Number(c.mode) >>> 0).toString(8)}`);
          const folder = c.kind === 'Folder';
          show(openFolder, folder);
          show(fileButtons, !folder);
          setDisabled(replace, !!s.busy || !c.canReplace || uploadNote != null);
          setDisabled(revert, !!s.busy || !c.changed);
          setCheck(hexToggle, s.asHex);
          const text = s.preview || '';
          if (preview.textContent !== text) {
            const samePath = preview._path === c.path;
            preview.textContent = text;
            if (!samePath) previewBox.scrollTop = 0;
          }
          preview._path = c.path;
        }
        setText(staged, `${s.stagedCount || 0} staged partitions`);
        setDisabled(discard, !s.stagedCount || !!s.busy);
        setDisabled(apply, !s.firmwareCanApply || !!s.busy || busyApp());
      },
    };
  }

  // ---- Filesystem: BK4 -----------------------------------------------------------------------------------
  function bk4Pane() {
    const wrap = E('div', 'st-vstack st-pad12 st-bk4');
    const load = button('Load nflasha2', () => {
      if (S().base == null) openImported(); else act('studio.load', { partition: 2 });
    });
    const search = field('Search property ID or label');
    search.classList.add('st-grow');
    search.addEventListener('input', () => act('studio.propSearch', { text: search.value }));
    const modified = toggle('Modified Only', (on) => act('studio.modifiedOnly', { on }));
    const top = E('div', 'st-hstack', load, search, modified);

    const loaded = E('div', 'st-vstack st-fill');
    const info = caption('');
    const table = E('div', 'st-table st-bk4-table');
    table.style.setProperty('--cols', '94px minmax(80px, 1.4fr) 55px 48px minmax(120px, 1fr)');
    const body = E('div', 'st-tbody');
    table.append(E('div', 'st-thead', E('div', 'st-th', 'Property ID'), E('div', 'st-th', 'Label'),
      E('div', 'st-th', 'Flags'), E('div', 'st-th', 'Size'), E('div', 'st-th', 'Value')), body);
    const capped = caption('');
    const hex = field('Hex bytes', 'mono');
    hex.classList.add('st-grow');
    hex.addEventListener('input', () => act('studio.hexEdit', { text: hex.value }));
    const stage = button('Stage Value', () => act('studio.propStage'));
    const revert = button('Revert Property', () => act('studio.propRevert'));
    const editRow = E('div', 'st-hstack', hex, stage, revert);
    const protection = caption('This dump has BK4 protection enabled. Properties remain readable.');
    const message = caption('');
    const applyBk4 = button('Apply Virtual BK4', () => act('studio.apply', { virtual: true }));
    const bottom = E('div', 'st-hstack', message, E('span', 'st-spacer'), applyBk4);
    loaded.append(info, table, capped, editRow, protection, bottom);

    const none = E('div', 'st-secondary',
      'Load a logical NAND in Filesystem to read the on-disk Backup.bin. Runtime changes remain available in NVRAM.');
    wrap.append(top, loaded, none);

    function select(id) {
      if (S().selectedProperty === id) return;
      markSelected(id);
      act('studio.propSelect', { id });
    }
    function markSelected(id) {
      for (const r of body.children) r.classList.toggle('sel', id != null && Number(r.dataset.id) === id);
    }
    arrowKeys(body, () => (S().properties || []).map((p) => p.id), () => S().selectedProperty, select);
    return {
      el: wrap,
      update() {
        const s = S();
        setDisabled(load, !!s.busy);
        setDisabled(search, !!s.busy);
        setField(search, s.propertySearch);
        setCheck(modified, s.modifiedOnly, !!s.busy);
        const b = s.backup;
        show(loaded, !!b);
        show(none, !b);
        if (!b) return;
        setText(info, `${fmtInt(b.count)} BK4 entries · region ${b.region} · id1 ${hex8(b.protectionID)}`);
        const props = s.properties || [];
        const fresh = rebuild(body, props, () => props.map((p) => {
          const r = E('div', 'st-tr',
            E('div', 'st-td', p.idLabel), E('div', 'st-td', p.label), E('div', 'st-td', hex4(p.attr)),
            E('div', 'st-td', fmtInt(p.size)), E('div', 'st-td', p.value));
          r.dataset.id = String(p.id);
          r.addEventListener('click', () => select(p.id));
          return r;
        }));
        if (fresh && s.selectedProperty == null) body.scrollTop = 0;
        markSelected(s.selectedProperty);
        const total = s.propertiesTotal || props.length;
        show(capped, total > props.length);
        setText(capped, `Showing the first ${fmtInt(props.length)} of ${fmtInt(total)} matching properties. Search to narrow the list.`);
        const editOff = s.selectedProperty == null || !!s.busy || s.partition !== 2 || b.protectionID !== 0;
        setDisabled(hex, editOff); setDisabled(stage, editOff); setDisabled(revert, editOff);
        setField(hex, s.hexEdit);
        show(protection, b.protectionID !== 0);
        setText(message, uploadNote || s.message || '');
        setDisabled(applyBk4, !s.virtualSettingsCanApply || !!s.busy || busyApp());
      },
    };
  }

  // ---- Filesystem: Safety -----------------------------------------------------------------------------------
  function safetyPane() {
    const f = form();
    const pre = section('Pre-flash checks');
    const findings = E('div', 'st-group');
    const checks = E('div', 'st-group');
    const exportBtn = button('Export Verified Firmware (.dat)', () => {});
    exportBtn.disabled = true;
    pre.box.append(findings, checks, buttonsRow(exportBtn),
      captionRow('Verified export stays disabled until the exact updater checks and hardware behavior can be validated.'));

    const tests = section('Virtual boot and fault tests');
    const freeze = switchToggle('Freeze on detected panic or segfault', (on) => act('set.freeze', { on }));
    const lens = switchToggle('Attach E-mount kit lens on next boot', (on) => act('set.lens', { on }));
    const milestone = row('Boot milestone');
    const fault = E('span', 'st-wrap st-red st-select');
    const faultRow = textRow(fault);
    const cut = button('Simulate Power Cut', async () => {
      // Camera.confirmVirtualPowerCut's NSAlert.
      const ok = await A6K.confirm({
        title: 'Cut power to the virtual camera?',
        text: 'QEMU will stop immediately without flushing guest filesystem writes. This can damage the working NAND or virtual SD image.',
        ok: 'Cut Virtual Power',
        destructive: true,
      });
      if (ok) act('eng.powerCut');
    }, 'danger');
    tests.box.append(controlRow('Freeze on detected panic or segfault', freeze),
      controlRow('Attach E-mount kit lens on next boot', lens), milestone, faultRow, buttonsRow(cut));
    f.append(pre, tests);

    return {
      el: f,
      update() {
        const s = S(), c = C(), i = I();
        const list = s.findings || [];
        rebuild(findings, list, () => list.map((x) => {
          const colour = x.result === 'Block' ? 'st-red' : x.result === 'Warn' ? 'st-orange' : 'st-green';
          return E('div', 'form-row',
            E('div', 'form-label st-flabel', E('div', null, x.title), E('div', 'st-detailtext', x.detail)),
            E('span', 'st-result ' + colour, x.result));
        }));
        const fw = i.firmwareChecks || [];
        rebuild(checks, fw, () => fw.map((k) => row(k.name, `${k.result} · ${k.detail}`)));
        setCheck(freeze, c.freeze);
        setCheck(lens, c.lens);
        setText(milestone.v, i.bootMilestone || 'Waiting for boot');
        show(faultRow, !!i.bootFault);
        setText(fault, i.bootFault || '');
        setDisabled(cut, !c.ready || busyApp());
      },
    };
  }

  // ---- Filesystem: Shell -----------------------------------------------------------------------------------
  function shellPane() {
    const wrap = E('div', 'st-vstack st-pad12 st-shell');
    const out = E('div', 'st-shell-out');
    const text = E('pre', 'st-shell-text st-select');
    out.append(text);
    const cmd = field('Command');
    cmd.classList.add('st-grow');
    // TextField(text: $studio.command).onSubmit { submitCommand() }; the server trims and ignores empty lines.
    const run = () => {
      const t = cmd.value;
      cmd.value = '';
      act('studio.command', { text: t });
    };
    cmd.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) { e.preventDefault(); run(); }
    });
    const runBtn = button('Run', run);
    const message = caption('');
    wrap.append(E('div', 'st-headline', 'Local snapshot console'),
      caption('Commands act on the open virtual partition. Type help to list commands.'),
      out, E('div', 'st-hstack', cmd, runBtn), message);
    return {
      el: wrap,
      update() {
        const s = S();
        const t = (s.shellLines || []).join('\n');
        if (text.textContent !== t) {
          const atEnd = out.scrollTop + out.clientHeight >= out.scrollHeight - 4;
          text.textContent = t;
          if (atEnd) out.scrollTop = out.scrollHeight;
        }
        setDisabled(runBtn, !!s.busy);
        setText(message, uploadNote || s.message || '');
      },
    };
  }

  // ---- Filesystem tab (NANDStudioPanel) -----------------------------------------------------------------------
  const PANES = ['Files', 'BK4', 'Safety', 'Shell'];
  function studioPanel() {
    const wrap = E('div', 'st-panel');
    const seg = E('div', 'seg st-paneseg');
    seg.setAttribute('role', 'tablist');
    seg.setAttribute('aria-label', 'Workspace view');
    const views = [filesPane(), bk4Pane(), safetyPane(), shellPane()];
    const holder = E('div', 'st-paneholder');
    let local = null;
    PANES.forEach((name, n) => {
      const b = E('button', null, name);
      b.type = 'button';
      b.addEventListener('click', () => {
        if ((local || S().pane || 'Files') === name) return;
        local = name;
        update();
        act('studio.pane', { name });
      });
      seg.append(b);
      holder.append(views[n].el);
    });
    wrap.append(seg, holder);
    return {
      el: wrap,
      update() {
        const s = S();
        if (s.pane && s.pane === local) local = null;
        let pane = local || s.pane || 'Files';
        if (PANES.indexOf(pane) < 0) pane = 'Files';
        PANES.forEach((name, n) => {
          seg.children[n].classList.toggle('on', name === pane);
          show(views[n].el, name === pane);
        });
        views[PANES.indexOf(pane)].update();
      },
    };
  }

  // ---- window ---------------------------------------------------------------------------------------
  const TABS = ['NAND & SD', 'NVRAM', 'Firmware', 'Filesystem'];
  function build(el) {
    // #studio itself is the floating window (shared .win frame); app.js only shows and hides it.
    outer = el;
    outer.classList.add('win', 'floating', 'st-window');
    outer.setAttribute('role', 'dialog');
    outer.setAttribute('aria-label', 'NAND Studio');
    // Focusable, so a click anywhere in the window keeps focus inside #studio: app.js then treats keys as
    // typed here and not as camera input (the native key monitor only serves the camera window).
    outer.tabIndex = -1;
    const closeBtn = E('button', 'win-close');
    closeBtn.type = 'button';
    closeBtn.title = 'Close';
    closeBtn.setAttribute('aria-label', 'Close');
    const titleBar = E('div', 'win-title st-titlebar', closeBtn, E('span', 'win-name', 'NAND Studio'));
    host = E('div', 'st-host');

    const tabs = E('div', 'st-tabs');
    tabs.setAttribute('role', 'tablist');
    const box = E('div', 'st-tabbox');
    const made = [storagePane(), backupPane(), firmwarePane(), studioPanel()];
    TABS.forEach((name, n) => {
      const b = E('button', 'st-tab', name);
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.addEventListener('click', () => { tab = n; if (A6K.prefs) A6K.prefs.set('studio.tab', n); update(); });
      tabs.append(b);
      tabButtons.push(b);
      const p = E('div', 'st-tabpane', made[n].el);
      box.append(p);
      tabPanes.push(p);
      panes.push(made[n]);
    });
    host.append(E('div', 'st-body', tabs, box));
    outer.replaceChildren(titleBar, host);
    tab = Math.max(0, Math.min(3, Number((A6K.prefs && A6K.prefs.get('studio.tab', 0)) || 0) || 0));

    const title = titleBar, close = closeBtn;
    close.addEventListener('click', () => api.hide());

    // Move the window by its title bar.
    title.addEventListener('pointerdown', (e) => {
      if (e.button !== 0 || close.contains(e.target)) return;
      e.preventDefault();
      title.setPointerCapture(e.pointerId);
      placeAt();
      const r = outer.getBoundingClientRect();
      const dx = e.clientX - r.left, dy = e.clientY - r.top;
      const move = (ev) => {
        const x = Math.max(-r.width + 80, Math.min(window.innerWidth - 80, ev.clientX - dx));
        const y = Math.max(0, Math.min(window.innerHeight - 28, ev.clientY - dy));
        outer.style.left = x + 'px';
        outer.style.top = y + 'px';
      };
      const up = () => {
        title.removeEventListener('pointermove', move);
        title.removeEventListener('pointerup', up);
        title.removeEventListener('pointercancel', up);
      };
      title.addEventListener('pointermove', move);
      title.addEventListener('pointerup', up);
      title.addEventListener('pointercancel', up);
    });

    // ⌘W (Ctrl-W elsewhere) closes the window while it has focus, as File › Close Window does.
    outer.addEventListener('keydown', (e) => {
      if ((e.key === 'w' || e.key === 'W') && (e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey) {
        e.preventDefault();
        e.stopPropagation();
        api.hide();
      }
    });

    // Visibility: whoever toggles the frame's `hidden` (this module or app.js), telemetry follows it.
    new MutationObserver(sync).observe(outer, { attributes: true, attributeFilter: ['hidden'] });
    sync();

    const refresh = () => { if (visible) update(); };
    A6K.on('studio', refresh);
    A6K.on('camera', refresh);
    A6K.on('inspector', refresh);
    A6K.on('connection', (c) => { if (c === 'open' && visible) A6K.act('studio.telemetry', { on: true }).catch(() => {}); });
    if (typeof A6K.openStudio !== 'function') A6K.openStudio = () => api.show();
  }

  function sync() {
    const now = !outer.hidden;
    if (now === visible) return;
    visible = now;
    if (now) {
      placeAt();
      update();
      A6K.act('studio.telemetry', { on: true }).catch(() => {});
    } else {
      if (outer.contains(document.activeElement)) document.activeElement.blur();
      A6K.act('studio.telemetry', { on: false }).catch(() => {});
    }
  }

  // First placement: 790×650 content plus the 28 px title bar, centred; later the window keeps the
  // position and size the user gave it.
  function placeAt() {
    if (outer.classList.contains('placed')) return;
    const r = outer.getBoundingClientRect();
    const w = Math.round(r.width) || 790, h = Math.round(r.height) || 678;
    outer.style.width = w + 'px';
    outer.style.height = h + 'px';
    outer.style.left = Math.max(8, Math.round((window.innerWidth - w) / 2)) + 'px';
    outer.style.top = Math.max(8, Math.round((window.innerHeight - h) / 2)) + 'px';
    outer.classList.add('placed');
  }

  let pending = false;
  function update() {
    if (!outer || !visible || pending) return;
    pending = true;
    requestAnimationFrame(() => {
      pending = false;
      if (!visible) return;
      tabButtons.forEach((b, n) => { b.classList.toggle('on', n === tab); b.setAttribute('aria-selected', String(n === tab)); });
      tabPanes.forEach((p, n) => show(p, n === tab));
      try { panes[tab].update(); } catch (e) { console.error('studio', e); }
    });
  }

  const api = {
    mount(el) { if (el && !outer) build(el); },
    show() {
      if (!outer) return;
      outer.hidden = false;
      sync();
      if (!outer.contains(document.activeElement)) outer.focus({ preventScroll: true });
    },
    hide() {
      if (!outer) return;
      outer.hidden = true;
      sync();
    },
    toggle() { if (visible) api.hide(); else api.show(); },
    get visible() { return visible; },
  };
  A6K.modules.studio = api;
})();
