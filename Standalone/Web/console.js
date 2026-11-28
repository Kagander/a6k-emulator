// Console strip: Shell, Logcat, Kernel, Engine, Monitor. Port of Standalone/ConsoleStrip.swift.
(function () {
  'use strict';

  const A6K = window.A6K = window.A6K || {};
  A6K.modules = A6K.modules || {};

  const TABS = [['Shell', 'terminal'], ['Logcat', 'list'], ['Kernel', 'cpu'], ['Engine', 'gears'], ['Monitor', 'code']];
  const LEVELS = ['All', 'Errors', 'Warnings', 'Info'];
  const MAX_TERM = 600000;
  const TERM_CUT = 200000;

  function sourcesFor(tab) {
    switch (tab) {
      case 'Logcat': return ['Android'];
      case 'Kernel': return ['Kernel'];
      default: return ['Engine', 'UART', 'DFE', 'Input'];
    }
  }

  function node(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }

  function icon(name, size) {
    try { return A6K.icon ? A6K.icon(name, size) : null; } catch (_) { return null; }
  }

  function getPref(key, fallback) {
    try { return A6K.prefs ? A6K.prefs.get(key, fallback) : fallback; } catch (_) { return fallback; }
  }

  function setPref(key, value) {
    try { if (A6K.prefs) A6K.prefs.set(key, value); } catch (_) { /* ignore */ }
  }

  function act(name, params) {
    try {
      const p = A6K.act(name, params || {});
      if (p && p.catch) p.catch(() => {});
      return p;
    } catch (_) { return null; }
  }

  function isAtBottom(scroll) {
    return scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 24;
  }

  function scrollToEnd(scroll) { scroll.scrollTop = scroll.scrollHeight; }

  // MARK: Shell terminal (TerminalView)

  // TerminalBuffer counts the column in Swift Characters (grapheme clusters).
  const segmenter = (typeof Intl !== 'undefined' && Intl.Segmenter) ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null;
  function graphemes(s) {
    if (!s) return [];
    return segmenter ? Array.from(segmenter.segment(s), (x) => x.segment) : Array.from(s);
  }

  // True when the focused element takes typing (camera keys must stay off).
  function typingTarget(el) {
    if (!el || el === document.body) return false;
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    if (tag === 'TEXTAREA' || tag === 'SELECT') return true;
    if (tag === 'INPUT') return !/^(button|checkbox|radio|range|submit|reset|file|color|image)$/i.test(el.type || '');
    return !!(el.closest && (el.closest('.cs-term') || el.closest('[role="dialog"]') || el.closest('#dialog')));
  }

  const CHUNK = 8192;

  class Terminal {
    constructor() {
      this.el = node('div', 'cs-scroll cs-term');
      this.el.tabIndex = 0;
      this.el.setAttribute('role', 'textbox');
      this.el.setAttribute('aria-label', 'Guest shell');
      this.text = node('div', 'cs-text');
      // Completed lines go into block chunks of about 8 KB, so each update lays out only the last chunk and the
      // current line instead of the whole 600 KB scrollback.
      this.doneBox = node('div', 'cs-done');
      this.doneLength = 0;
      this.line = node('div', 'cs-curline');
      this.before = document.createTextNode('');   // current line before the cursor
      this.cursor = node('span', 'cs-cursor');     // one character
      this.after = document.createTextNode('');    // rest of the current line and the trailing space
      this.line.append(this.before, this.cursor, this.after);
      this.text.append(this.doneBox, this.line);
      this.el.append(this.text);
      // Keyboard target: a hidden text field holds the focus while the terminal is active. Keys with a keydown
      // are translated in keyDown; text that arrives without one (IME composition, dictation, the iPad and
      // phone keyboards, accessibility input) comes in through its input events. Safari also delivers paste
      // events only to editable elements.
      this.paste = node('textarea', 'cs-paste');
      this.paste.tabIndex = -1;
      this.paste.setAttribute('aria-hidden', 'true');
      for (const [a, v] of [['autocomplete', 'off'], ['autocorrect', 'off'], ['autocapitalize', 'off'], ['spellcheck', 'false']]) {
        this.paste.setAttribute(a, v);
      }
      this.composing = false;
      this.el.append(this.paste);
      this.focused = false;

      const focusIn = () => { this.focused = true; A6K.captureKeys = true; this.paintCursor(); };
      const focusOut = () => {
        setTimeout(() => {
          const active = document.activeElement;
          if (active === this.el || active === this.paste) return;
          this.focused = false;
          // Focus may have moved straight into another text field, which has set captureKeys already.
          A6K.captureKeys = typingTarget(active);
          this.paintCursor();
        }, 0);
      };
      this.el.addEventListener('focus', () => { focusIn(); this.paste.focus({ preventScroll: true }); });
      this.el.addEventListener('blur', focusOut);
      this.paste.addEventListener('focus', focusIn);
      this.paste.addEventListener('blur', focusOut);
      this.el.addEventListener('keydown', (e) => this.keyDown(e));
      // One listener: the hidden field's paste event bubbles to this.el (two listeners sent the text twice).
      this.el.addEventListener('paste', (e) => this.onPaste(e));
      const flushTyped = () => {
        const text = this.paste.value;
        this.paste.value = '';
        if (!text) return;
        scrollToEnd(this.el);
        this.send(text.replace(/\r\n/g, '\r').replace(/\n/g, '\r'));
      };
      this.paste.addEventListener('compositionstart', () => { this.composing = true; });
      this.paste.addEventListener('compositionend', () => { this.composing = false; setTimeout(flushTyped, 0); });
      this.paste.addEventListener('input', (e) => {
        if (this.composing || e.isComposing) return;
        if (e.inputType === 'insertFromPaste') { this.paste.value = ''; return; }   // the paste event sent it
        flushTyped();
      });

      // Listen first, then draw the whole buffer, so a listener the store calls at once cannot duplicate lines.
      if (A6K.on) A6K.on('term', (m) => { if (m) this.render(m.lines || [], m.cur || '', m.col || 0, !!m.clr); });
      const term = A6K.term || { lines: [], cur: '', col: 0 };
      this.render(term.lines || [], term.cur || '', term.col || 0, true);
    }

    send(text) { if (text) act('shell.type', { text }); }

    paintCursor() {
      this.cursor.style.backgroundColor = this.focused ? 'rgba(255,255,255,0.55)' : 'rgba(255,255,255,0.2)';
    }

    appendDone(text) {
      this.doneLength += text.length;
      let from = 0;
      while (from < text.length) {
        // Pieces end after a line feed once they reach CHUNK characters.
        let to = text.length;
        if (to - from > CHUNK) { const nl = text.indexOf('\n', from + CHUNK - 1); if (nl >= 0) to = nl + 1; }
        const piece = text.slice(from, to);
        from = to;
        const last = this.doneBox.lastChild;
        if (last && last.firstChild.length + piece.length <= CHUNK) last.firstChild.appendData(piece);
        else {
          const chunk = node('div', 'cs-chunk');
          chunk.append(document.createTextNode(piece));
          this.doneBox.append(chunk);
        }
      }
    }

    // NSString.lineRange(for: 200_000).location, then delete everything before it.
    trimDone() {
      let prefix = '';
      for (let c = this.doneBox.firstChild; c && prefix.length < TERM_CUT; c = c.nextSibling) prefix += c.firstChild.data;
      const cut = prefix.lastIndexOf('\n', TERM_CUT - 1) + 1;
      if (cut <= 0) return;
      let left = cut;
      while (left > 0 && this.doneBox.firstChild) {
        const t = this.doneBox.firstChild.firstChild;
        if (t.length <= left) { left -= t.length; this.doneBox.firstChild.remove(); }
        else { t.deleteData(0, left); left = 0; }
      }
      this.doneLength -= cut;
    }

    render(lines, current, column, cleared) {
      const follow = isAtBottom(this.el);
      if (cleared) { this.doneBox.textContent = ''; this.doneLength = 0; }
      if (lines.length) this.appendDone(lines.join('\n') + '\n');
      const chars = graphemes(current);
      const at = Math.min(chars.length, Math.max(0, column | 0));
      this.before.data = chars.slice(0, at).join('');
      this.cursor.textContent = at < chars.length ? chars[at] : ' ';
      this.after.data = chars.slice(at + 1).join('') + (at < chars.length ? ' ' : '');
      if (this.doneLength + current.length + 1 > MAX_TERM) this.trimDone();
      this.paintCursor();
      if (follow) scrollToEnd(this.el);
    }

    keyDown(e) {
      if (e.isComposing || e.keyCode === 229) return;
      const k = e.key;
      const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
      // Paste: ⌘V on the Mac, Ctrl+Shift+V elsewhere. Let the hidden field take it.
      if ((e.metaKey && !e.ctrlKey && (k === 'v' || k === 'V')) ||
          (!isMac && e.ctrlKey && e.shiftKey && (k === 'v' || k === 'V'))) {
        this.paste.value = '';
        if (document.activeElement !== this.paste) this.paste.focus({ preventScroll: true });
        return;
      }
      if (e.metaKey) return;                                       // ⌘ combos stay with the browser
      if (!isMac && e.ctrlKey && e.shiftKey && (k === 'c' || k === 'C')) return;   // copy elsewhere
      const special = {
        ArrowUp: '\x1b[A', ArrowDown: '\x1b[B', ArrowRight: '\x1b[C', ArrowLeft: '\x1b[D',
        Home: '\x01', End: '\x05', Delete: '\x04', Enter: '\r', Backspace: '\x7f', Tab: '\t', Escape: '\x1b',
      };
      let seq = null;
      if (Object.prototype.hasOwnProperty.call(special, k)) seq = special[k];
      else if (e.ctrlKey && !e.altKey && k.length === 1) {
        const c = k.toUpperCase().charCodeAt(0);
        if (c >= 64 && c <= 95) seq = String.fromCharCode(c - 64);  // @ A-Z [ \ ] ^ _
        else if (k === ' ') seq = '\x00';
        else if (k === '?') seq = '\x7f';
      } else if ([...k].length === 1) seq = k;                      // printable (also ⌥ and AltGr), as typed
      if (seq == null) return;
      e.preventDefault();
      e.stopPropagation();
      scrollToEnd(this.el);                                         // typing always returns to the prompt
      this.send(seq);
    }

    onPaste(e) {
      const data = e.clipboardData ? e.clipboardData.getData('text/plain') : '';
      e.preventDefault();
      this.paste.value = '';
      if (document.activeElement !== this.paste) this.paste.focus({ preventScroll: true });
      if (!data) return;
      scrollToEnd(this.el);
      this.send(data.replace(/\r\n/g, '\r').replace(/\n/g, '\r'));
    }

    shown() { requestAnimationFrame(() => scrollToEnd(this.el)); }
  }

  // MARK: Log text (LogText)

  class LogView {
    constructor(showSource) {
      this.el = node('div', 'cs-scroll cs-log');
      this.text = node('div', 'cs-text');
      this.el.append(this.text);
      this.showSource = !!showSource;
      this.key = null;
      this.last = undefined;
      this.count = 0;
    }

    lineNode(line) {
      const level = line.l;
      const div = node('div', level === 'Errors' ? 'cs-line err' : level === 'Warnings' ? 'cs-line warn' : 'cs-line');
      div.textContent = (this.showSource ? '[' + line.s + '] ' : '') + line.m;
      return div;
    }

    update(lines, key, force) {
      const lastId = lines.length ? lines[lines.length - 1].i : undefined;
      if (!force && this.key === key && this.last === lastId && this.count === lines.length) return;
      const follow = isAtBottom(this.el);
      let start = 0;
      let index = -1;
      if (!force && this.key === key && this.last !== undefined) {
        for (let j = lines.length - 1; j >= 0; j--) { if (lines[j].i === this.last) { index = j; break; } }
      }
      if (index >= 0 && index + 1 >= this.count) start = index + 1;     // nothing was trimmed from the front
      else this.text.textContent = '';
      if (start < lines.length) {
        const frag = document.createDocumentFragment();
        for (let j = start; j < lines.length; j++) frag.append(this.lineNode(lines[j]));
        this.text.append(frag);
      }
      this.key = key;
      this.last = lastId;
      this.count = lines.length;
      if (follow) scrollToEnd(this.el);
    }
  }

  // MARK: Strip

  function mount(root) {
    root.classList.add('cs');
    root.textContent = '';

    let tab = getPref('console.tab', 'Shell');
    if (!TABS.some((t) => t[0] === tab)) tab = 'Shell';
    let level = 'All';
    let search = '';
    let forceLog = false;

    // Monitor model
    let monitorSeq = 0;
    const mline = (m, l) => ({ i: 'mon' + (monitorSeq++), s: 'Monitor', m, l: l || 'Info' });
    let monitorLines = [
      mline('QEMU monitor. Type an HMP command (info registers, x/16x 0x80021000, info mtree),'),
      mline('or a QMP command as JSON: {"execute": "query-status"}'),
    ];
    const history = [];
    let cursor = 0;

    // Header
    const header = node('div', 'cs-head');
    const tabButtons = {};
    for (const [name, sym] of TABS) {
      const b = node('button', 'cs-tab');
      b.type = 'button';
      const ic = icon(sym, 13);
      if (ic) b.append(ic);
      b.append(node('span', null, name));
      b.addEventListener('click', () => selectTab(name));
      tabButtons[name] = b;
      header.append(b);
    }
    header.append(node('div', 'cs-spacer'));
    const controls = node('div', 'cs-controls');
    header.append(controls);

    // Shell controls
    const shellControls = node('div', 'cs-group');
    const dot = node('span', 'cs-dot');
    const status = node('span', 'cs-status');
    const jobControl = node('button', 'btn sm', 'Job Control');
    jobControl.type = 'button';
    jobControl.title = 'Restart the shell with a controlling terminal, so that Ctrl-C interrupts commands';
    jobControl.addEventListener('click', () => act('shell.jobControl'));
    const ctrlC = node('button', 'btn sm', 'Ctrl-C');
    ctrlC.type = 'button';
    ctrlC.title = 'Send an interrupt (needs Job Control: the stock shell has no controlling terminal)';
    ctrlC.addEventListener('click', () => act('shell.interrupt'));
    const shellClear = node('button', 'btn sm', 'Clear');
    shellClear.type = 'button';
    shellClear.addEventListener('click', () => act('shell.clear'));
    shellControls.append(dot, status, jobControl, ctrlC, shellClear);

    // Log controls
    const logControls = node('div', 'cs-group');
    const levelSelect = node('select', 'select sm cs-level');
    levelSelect.setAttribute('aria-label', 'Level');
    for (const l of LEVELS) { const o = node('option', null, l); o.value = l; levelSelect.append(o); }
    levelSelect.addEventListener('change', () => { level = levelSelect.value; refreshLog(); });
    const filterField = node('input', 'field sm cs-filter');
    filterField.type = 'text';
    filterField.placeholder = 'Filter';
    filterField.spellcheck = false;
    filterField.autocomplete = 'off';
    filterField.addEventListener('input', () => { search = filterField.value; refreshLog(); });
    const logClear = node('button', 'btn sm', 'Clear');
    logClear.type = 'button';
    logClear.addEventListener('click', () => act('logs.clear', { sources: sourcesFor(tab) }));
    const exportButton = node('button', 'btn sm', 'Export…');
    exportButton.type = 'button';
    exportButton.addEventListener('click', exportLog);
    logControls.append(levelSelect, filterField, logClear, exportButton);

    // Monitor controls
    const monitorControls = node('div', 'cs-group');
    const monitorClear = node('button', 'btn sm', 'Clear');
    monitorClear.type = 'button';
    monitorClear.addEventListener('click', () => { monitorLines = []; monitorView.update(monitorLines, 'monitor'); });
    monitorControls.append(monitorClear);

    const hair = node('div', 'hair');
    const content = node('div', 'cs-content');
    root.append(header, hair, content);

    // Content views
    const terminal = new Terminal();
    const shellEmpty = node('div', 'empty');
    shellEmpty.append(node('div', 't', 'The guest shell is off'),
      node('div', 'd', 'Turn on “Root shell on UART 2” in Settings › Engine and restart the camera.'));
    const logView = new LogView(false);
    const monitorView = new LogView(false);
    const monitorPane = node('div', 'cs-monitor');
    const monitorRow = node('div', 'cs-mon-row');
    const prompt = node('span', 'cs-prompt', '(qemu)');
    const monitorInput = node('input', 'cs-mon-input');
    monitorInput.type = 'text';
    monitorInput.placeholder = 'info status';
    monitorInput.spellcheck = false;
    monitorInput.autocomplete = 'off';
    monitorInput.setAttribute('aria-label', 'Monitor command');
    monitorRow.append(prompt, monitorInput);
    monitorPane.append(monitorView.el, node('div', 'hair'), monitorRow);
    monitorView.update(monitorLines, 'monitor');

    monitorInput.addEventListener('keydown', (e) => {
      if (e.isComposing) return;
      if (e.key === 'Enter') { e.preventDefault(); submitMonitor(); }
      else if (e.key === 'ArrowUp') { e.preventDefault(); recall(-1); }
      else if (e.key === 'ArrowDown') { e.preventDefault(); recall(1); }
    });

    // Text fields keep camera keys off while focused.
    for (const f of [filterField, monitorInput, levelSelect]) {
      f.addEventListener('focus', () => { A6K.captureKeys = true; });
      f.addEventListener('blur', () => { setTimeout(() => { A6K.captureKeys = typingTarget(document.activeElement); }, 0); });
    }

    function submitMonitor() {
      const line = monitorInput.value.replace(/^[ \t]+|[ \t]+$/g, '');
      if (!line) return;
      monitorInput.value = '';
      history.push(line);
      cursor = history.length;
      monitorLines.push(mline('(qemu) ' + line, 'Warnings'));
      monitorView.update(monitorLines, 'monitor');
      const reply = (text) => {
        text = String(text == null ? '' : text).replace(/^[\r\n]+|[\r\n]+$/g, '');
        for (const m of (text ? text.split('\n') : ['ok'])) monitorLines.push(mline(m, 'Info'));
        if (monitorLines.length > 4000) monitorLines.splice(0, monitorLines.length - 3000);
        monitorView.update(monitorLines, 'monitor');
      };
      let p;
      try { p = A6K.act('mon.run', { line }); } catch (e) { reply(e && e.message); return; }
      Promise.resolve(p).then((r) => reply(r && r.text), (e) => reply(e && e.message));
    }

    function recall(step) {
      if (!history.length) return;
      cursor = Math.min(Math.max(0, cursor + step), history.length);
      monitorInput.value = cursor < history.length ? history[cursor] : '';
      const end = monitorInput.value.length;
      try { monitorInput.setSelectionRange(end, end); } catch (_) { /* ignore */ }
    }

    function filtered() {
      const sources = sourcesFor(tab);
      const needle = search.toLocaleLowerCase();
      return (A6K.logs || []).filter((line) =>
        sources.includes(line.s) && (level === 'All' || line.l === level) &&
        (!needle || String(line.m).toLocaleLowerCase().includes(needle)));
    }

    let logFrame = 0;
    function refreshLog() {
      if (logFrame) return;
      logFrame = requestAnimationFrame(() => {
        logFrame = 0;
        if (tab === 'Shell' || tab === 'Monitor') return;
        logView.showSource = tab === 'Engine';
        logView.update(filtered(), tab + '|' + level + '|' + search, forceLog);
        forceLog = false;
      });
    }

    function exportLog() {
      const text = filtered().map((l) => l.m).join('\n');
      const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
      const a = node('a');
      a.href = url;
      a.download = 'A6K-' + tab.toLowerCase() + '.log';
      a.style.display = 'none';
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    }

    function updateShellState() {
      const shell = (A6K.state && A6K.state.shell) || {};
      const camera = (A6K.state && A6K.state.camera) || {};
      const connected = !!shell.connected;
      const busy = shell.busy == null ? null : shell.busy;
      dot.classList.toggle('on', connected);
      status.textContent = busy != null ? 'Busy · ' + busy
        : connected ? 'root on ttyAM1' : (camera.serialConsole ? 'Not connected' : 'Shell is off');
      jobControl.disabled = !connected || busy != null;
      ctrlC.disabled = !connected;
      if (tab === 'Shell') showShellContent();
    }

    function showShellContent() {
      const shell = (A6K.state && A6K.state.shell) || {};
      const camera = (A6K.state && A6K.state.camera) || {};
      const want = (camera.serialConsole || shell.connected) ? terminal.el : shellEmpty;
      if (content.firstChild !== want || content.childNodes.length !== 1) {
        const wasTerm = content.firstChild === terminal.el;
        content.textContent = '';
        content.append(want);
        if (want === terminal.el && !wasTerm) terminal.shown();
      }
    }

    function selectTab(name) {
      tab = name;
      setPref('console.tab', name);
      for (const [n] of TABS) tabButtons[n].classList.toggle('on', n === name);
      controls.textContent = '';
      if (name === 'Shell') {
        controls.append(shellControls);
        updateShellState();
        showShellContent();
      } else if (name === 'Monitor') {
        controls.append(monitorControls);
        content.textContent = '';
        content.append(monitorPane);
        monitorView.update(monitorLines, 'monitor', true);
        requestAnimationFrame(() => scrollToEnd(monitorView.el));
      } else {
        controls.append(logControls);
        if (content.firstChild !== logView.el) {
          content.textContent = '';
          content.append(logView.el);
          forceLog = true;
        }
        refreshLog();
      }
    }

    if (A6K.on) {
      A6K.on('shell', updateShellState);
      A6K.on('camera', updateShellState);
      A6K.on('log', () => refreshLog());
      A6K.on('logreset', () => { forceLog = true; refreshLog(); });
    }

    selectTab(tab);
  }

  A6K.modules.console = { mount };
})();
