// A chart is one Tab stop: its marks are reached with the arrow keys, Home and End.
// Mark it [data-roving]; its marks are what it would put in the Tab order. In rows (`tr`, [data-roving-row]),
// Left and Right move along the row and Up and Down to the nearest mark of the next row.
(() => {
  const roved = new WeakSet();
  const marks = box => [...box.querySelectorAll('[tabindex]')].filter(m => m.tabIndex >= 0 || roved.has(m));
  const shown = box => marks(box).filter(m => m.getClientRects().length);
  /* the mark in use stays the chart's stop; a redraw's new marks leave the Tab order before Tab moves on */
  function keep(box, mark) { marks(box).forEach(m => { if (m === mark) m.tabIndex = 0; else { m.tabIndex = -1; roved.add(m); } }); }
  const x = m => { const r = m.getBoundingClientRect(); return r.left + r.width / 2; };
  function next(box, mark, key) {
    const all = shown(box);
    if (key === 'Home') return all[0];
    if (key === 'End') return all.at(-1);
    const rowOf = m => { const row = m.closest('tr, [data-roving-row]'); return row && box.contains(row) ? row : null; };
    const row = rowOf(mark), step = key === 'ArrowRight' || key === 'ArrowDown' ? 1 : -1;
    if (!row) return all[all.indexOf(mark) + step];
    if (key === 'ArrowLeft' || key === 'ArrowRight') {
      const line = all.filter(m => rowOf(m) === row).sort((a, b) => x(a) - x(b));
      return line[line.indexOf(mark) + step];
    }
    const rows = [...new Set(all.map(rowOf))], to = rows[rows.indexOf(row) + step], at = x(mark);
    return to && all.filter(m => rowOf(m) === to).sort((a, b) => Math.abs(x(a) - at) - Math.abs(x(b) - at))[0];
  }
  document.addEventListener('focusin', e => {
    const box = e.target.closest?.('[data-roving]');
    if (box && marks(box).includes(e.target)) keep(box, e.target);
  });
  document.addEventListener('keydown', e => {
    const box = e.target.closest?.('[data-roving]');
    if (!box || e.altKey || e.ctrlKey || e.metaKey || !marks(box).includes(e.target)) return;
    if (e.key === 'Tab') { keep(box, e.target); return; }
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    next(box, e.target, e.key)?.focus();
  });
})();
