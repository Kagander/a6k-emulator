/* A6K Emulator web interface: stroke icons (SF Symbols look-alikes), A6K.icon(name, size). */
(function () {
  'use strict';
  const A6K = (window.A6K = window.A6K || {});
  const NS = 'http://www.w3.org/2000/svg';

  // Gear outline: n teeth around (8,8), outer radius ro, root radius ri.
  function gear(cx, cy, ro, ri, n) {
    let d = '';
    const step = (Math.PI * 2) / n;
    for (let i = 0; i < n; i++) {
      const a = i * step - Math.PI / 2;
      const pts = [
        [a - step * 0.30, ri], [a - step * 0.17, ro], [a + step * 0.17, ro], [a + step * 0.30, ri],
      ];
      pts.forEach(([t, r], j) => {
        const x = (cx + Math.cos(t) * r).toFixed(2), y = (cy + Math.sin(t) * r).toFixed(2);
        d += (i === 0 && j === 0 ? 'M' : 'L') + x + ' ' + y + ' ';
      });
      const t2 = a + step * 0.70;
      d += `A${ri} ${ri} 0 0 1 ${(cx + Math.cos(t2) * ri).toFixed(2)} ${(cy + Math.sin(t2) * ri).toFixed(2)} `;
    }
    return d + 'Z';
  }

  // All shapes are drawn on a 16×16 grid; stroke 1.7 there is 1.5 px at 14 px.
  const P = {
    'sidebar-left': '<rect x="1.5" y="2.5" width="13" height="11" rx="2.2"/><path d="M6 2.5v11"/><path d="M3.3 5h1M3.3 7h1M3.3 9h1" stroke-width="1.2"/>',
    'sidebar-right': '<rect x="1.5" y="2.5" width="13" height="11" rx="2.2"/><path d="M10 2.5v11"/><path d="M11.7 5h1M11.7 7h1M11.7 9h1" stroke-width="1.2"/>',
    'console-bottom': '<rect x="1.5" y="2.5" width="13" height="11" rx="2.2"/><path d="M2.3 10.2h11.4v2.1a.9.9 0 0 1-.9.9H3.2a.9.9 0 0 1-.9-.9z" fill="currentColor" stroke="none"/>',
    'power': '<path d="M8 1.8v6"/><path d="M4.6 4.1a5.3 5.3 0 1 0 6.8 0"/>',
    'restart': '<path d="M13.2 8.2A5.2 5.2 0 1 1 11.1 4"/><path d="M11.6 1.4l-.2 2.9-2.9-.1"/>',
    'bolt': '<path d="M1.5 10.5 4.6 6.2l3 3.6 2-4.3 1.9 2.7 2.6-3.7"/>',
    'clock': '<path d="M2.6 8.6A5.6 5.6 0 1 0 4.2 4"/><path d="M1.6 2.9 2.8 5.6l2.7-.9"/><path d="M8.2 5v3.4l2.2 1.4"/>',
    'chevron-down': '<path d="M4 6.2 8 10.2l4-4"/>',
    'chevron-up': '<path d="M4 9.8 8 5.8l4 4"/>',
    'chevron-left': '<path d="M9.8 4 5.8 8l4 4"/>',
    'chevron-right': '<path d="M6.2 4l4 4-4 4"/>',
    'chevron-left-circle': '<circle cx="8" cy="8" r="6.3"/><path d="M9.2 5.2 6.4 8l2.8 2.8"/>',
    'chevron-right-circle': '<circle cx="8" cy="8" r="6.3"/><path d="M6.8 5.2 9.6 8l-2.8 2.8"/>',
    'gear': 'GEAR',
    'gears': 'GEARS',
    'focus': '<path d="M2 5.3V3.6A1.6 1.6 0 0 1 3.6 2h1.7M10.7 2h1.7A1.6 1.6 0 0 1 14 3.6v1.7M14 10.7v1.7a1.6 1.6 0 0 1-1.6 1.6h-1.7M5.3 14H3.6A1.6 1.6 0 0 1 2 12.4v-1.7"/>',
    'lock': '<rect x="3" y="7" width="10" height="7.2" rx="1.6"/><path d="M5.2 7V5a2.8 2.8 0 0 1 5.6 0v2"/>',
    'shutter': '<path d="M2.6 5.2h2.2l1.2-1.9h4l1.2 1.9h2.2a1.1 1.1 0 0 1 1.1 1.1v6a1.1 1.1 0 0 1-1.1 1.1H2.6a1.1 1.1 0 0 1-1.1-1.1v-6a1.1 1.1 0 0 1 1.1-1.1z"/><circle cx="8" cy="9.1" r="2.4"/>',
    'camera': '<path d="M2.6 5.2h2.2l1.2-1.9h4l1.2 1.9h2.2a1.1 1.1 0 0 1 1.1 1.1v6a1.1 1.1 0 0 1-1.1 1.1H2.6a1.1 1.1 0 0 1-1.1-1.1v-6a1.1 1.1 0 0 1 1.1-1.1z"/><circle cx="8" cy="9.1" r="2.4"/>',
    'display': '<rect x="1.5" y="2.5" width="13" height="8.6" rx="1.4"/><path d="M6 14h4M8 11.1V14"/>',
    'keyboard': '<rect x="1" y="4" width="14" height="8.4" rx="1.6"/><path d="M3.6 6.6h.1M5.9 6.6h.1M8.2 6.6h.1M10.5 6.6h.1M12.4 6.6h.1M3.6 8.4h.1M5.9 8.4h.1M8.2 8.4h.1M10.5 8.4h.1M12.4 8.4h.1" stroke-width="1.5" stroke-linecap="round"/><path d="M5 10.3h6"/>',
    'screenshot': '<path d="M1.8 5V3.4a1.6 1.6 0 0 1 1.6-1.6H5M11 1.8h1.6a1.6 1.6 0 0 1 1.6 1.6V5M14.2 11v1.6a1.6 1.6 0 0 1-1.6 1.6H11M5 14.2H3.4a1.6 1.6 0 0 1-1.6-1.6V11"/><path d="M4.6 6.4h1.3l.8-1.1h2.6l.8 1.1h1.3a.6.6 0 0 1 .6.6v3.4a.6.6 0 0 1-.6.6H4.6a.6.6 0 0 1-.6-.6V7a.6.6 0 0 1 .6-.6z" stroke-width="1.3"/><circle cx="8" cy="8.6" r="1.1" stroke-width="1.2"/>',
    'terminal': '<rect x="1.5" y="2.5" width="13" height="11" rx="2"/><path d="M4.3 6.2 6.4 8l-2.1 1.8M7.8 10.2h3.6"/>',
    'list': '<path d="M5.6 4h8.4M5.6 8h8.4M5.6 12h8.4"/><path d="M2.3 4h.1M2.3 8h.1M2.3 12h.1" stroke-width="2" stroke-linecap="round"/>',
    'cpu': '<rect x="3.5" y="3.5" width="9" height="9" rx="1.6"/><rect x="6.2" y="6.2" width="3.6" height="3.6" rx=".5" stroke-width="1.2"/><path d="M6 1.4v2.1M10 1.4v2.1M6 12.5v2.1M10 12.5v2.1M1.4 6h2.1M1.4 10h2.1M12.5 6h2.1M12.5 10h2.1" stroke-width="1.3"/>',
    'code': '<path d="M5 4.2 1.6 8 5 11.8M11 4.2 14.4 8 11 11.8M9.3 2.8 6.7 13.2"/>',
    'folder': '<path d="M1.8 4.2a1.2 1.2 0 0 1 1.2-1.2h3l1.5 1.6h5.5a1.2 1.2 0 0 1 1.2 1.2v6.6a1.2 1.2 0 0 1-1.2 1.2H3a1.2 1.2 0 0 1-1.2-1.2z"/><path d="M1.8 6.4h12.4"/>',
    'doc': '<path d="M3.6 2.6A1.1 1.1 0 0 1 4.7 1.5h4.4l3.3 3.3v8.6a1.1 1.1 0 0 1-1.1 1.1H4.7a1.1 1.1 0 0 1-1.1-1.1z"/><path d="M9 1.6v3.4h3.3"/>',
    'arrow-up': '<path d="M8 13.5V2.8M3.6 7.1 8 2.7l4.4 4.4"/>',
    'refresh': '<path d="M13.2 8.2A5.2 5.2 0 1 1 11.1 4"/><path d="M11.6 1.4l-.2 2.9-2.9-.1"/>',
    'redo-arrow': '<path d="M13.2 8.2A5.2 5.2 0 1 1 11.1 4"/><path d="M11.6 1.4l-.2 2.9-2.9-.1"/>',
    'undo-arrow': '<path d="M2.8 8.2A5.2 5.2 0 1 0 4.9 4"/><path d="M4.4 1.4l.2 2.9 2.9-.1"/>',
    'play': '<path d="M4.5 2.6v10.8a.5.5 0 0 0 .76.43l8.6-5.4a.5.5 0 0 0 0-.85l-8.6-5.4a.5.5 0 0 0-.76.42z" fill="currentColor" stroke-width="1"/>',
    'stop': '<rect x="3" y="3" width="10" height="10" rx="1.6" fill="currentColor" stroke-width="1"/>',
    'trash': '<path d="M2.2 4h11.6M6 4V2.6a.8.8 0 0 1 .8-.8h2.4a.8.8 0 0 1 .8.8V4"/><path d="M3.6 4l.7 9.3a1.1 1.1 0 0 0 1.1 1h5.2a1.1 1.1 0 0 0 1.1-1L12.4 4"/><path d="M6.5 6.8v4.8M9.5 6.8v4.8" stroke-width="1.3"/>',
    'copy': '<rect x="5.2" y="5.2" width="9" height="9" rx="1.6"/><path d="M10.8 5.2V3.4a1.6 1.6 0 0 0-1.6-1.6H3.4a1.6 1.6 0 0 0-1.6 1.6v5.8a1.6 1.6 0 0 0 1.6 1.6h1.8"/>',
    'app-download': '<rect x="1.8" y="1.8" width="12.4" height="12.4" rx="3.2"/><path d="M8 4.6v6M5.4 8.2 8 10.8l2.6-2.6"/>',
    'play-rect': '<rect x="1.5" y="2.8" width="13" height="10.4" rx="1.8"/><path d="M6.4 5.8v4.4l3.8-2.2z" fill="currentColor" stroke-width="1"/>',
    'minus': '<path d="M3 8h10"/>',
    'plus': '<path d="M8 3v10M3 8h10"/>',
    'checkmark': '<path d="M3 8.4l3.2 3.2L13 4.6"/>',
    'x': '<path d="M3.8 3.8l8.4 8.4M12.2 3.8l-8.4 8.4"/>',
    'drive': '<rect x="1.5" y="4.2" width="13" height="7.6" rx="1.8"/><path d="M1.6 8.4h12.8"/><path d="M11.6 10.2h.1" stroke-width="1.6" stroke-linecap="round"/>',
    'memorychip': '<rect x="2.6" y="3.6" width="10.8" height="8.8" rx="1.2"/><path d="M5.2 1.6v2M8 1.6v2M10.8 1.6v2M5.2 12.4v2M8 12.4v2M10.8 12.4v2" stroke-width="1.3"/><rect x="5.4" y="6.2" width="5.2" height="3.6" rx=".4" stroke-width="1.2"/>',
    'shipping-box': '<path d="M8 1.6 14 4.6v6.8L8 14.4 2 11.4V4.6z"/><path d="M2 4.6 8 7.6l6-3M8 7.6v6.8"/><path d="M5 3.1l6 3" stroke-width="1.3"/>',
    'photo': '<rect x="1.5" y="2.5" width="13" height="11" rx="1.8"/><circle cx="5.4" cy="6.2" r="1.2"/><path d="M1.8 11.6 6 8.2l2.6 2.2 2.2-1.6 3.4 2.8"/>',
    'globe': '<circle cx="8" cy="8" r="6.3"/><path d="M1.8 8h12.4M8 1.7c-2.2 2.4-2.2 10.2 0 12.6M8 1.7c2.2 2.4 2.2 10.2 0 12.6"/>',
    'updown': '<path d="M5.2 6.2 8 3.4l2.8 2.8M5.2 9.8 8 12.6l2.8-2.8"/>',
  };

  const extra = {
    GEAR: () => `<path d="${gear(8, 8, 6.7, 5.1, 8)}" stroke-linejoin="round"/><circle cx="8" cy="8" r="2.2"/>`,
    GEARS: () => `<path d="${gear(6, 9.6, 5, 3.8, 7)}" stroke-width="1.4" stroke-linejoin="round"/><circle cx="6" cy="9.6" r="1.5" stroke-width="1.3"/>` +
      `<path d="${gear(11.8, 4.3, 3.4, 2.5, 6)}" stroke-width="1.3" stroke-linejoin="round"/><circle cx="11.8" cy="4.3" r=".9" stroke-width="1.2"/>`,
  };

  const cache = {};
  function markup(name) {
    if (cache[name] !== undefined) return cache[name];
    let m = P[name];
    if (m && extra[m]) m = extra[m]();
    cache[name] = m || '';
    return cache[name];
  }

  /** Inline SVG icon: stroke in currentColor, 1.5 px at 14 px. */
  A6K.icon = function (name, size) {
    size = size || 14;
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('width', size);
    svg.setAttribute('height', size);
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.7');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', 'icon icon-' + name);
    svg.innerHTML = markup(name);
    return svg;
  };
  A6K.iconNames = Object.keys(P);
})();
