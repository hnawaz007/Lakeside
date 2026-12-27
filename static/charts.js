/* Shared chart renderer: used by the app and inlined into exported dashboards.
   PQ.renderViz(box, spec, columns, rows) draws into `box` (the box needs a height).

   Look and colours follow the Portfolio Dashboard design: thin horizontal gridlines, no axis lines, 11px muted labels,
   rounded bars, 2px lines with a ringed end point, card-style tooltips, a 4-colour series palette (extended to 8),
   green/red reserved for gain/loss. Everything reads the page's CSS variables, so it follows the light/dark theme:
   --text --ink2 --mute --line --line2 --accent --panel --panel2 --onaccent --ok --err --lineblue --s1..--s8 --font */
(function (g) {
  const FALLBACK = ['#3b4fd8', '#2f7fc1', '#0f8b8d', '#a85207', '#7a4fb8', '#5b8c2a', '#b0457a', '#646a78'];
  const live = new Set();
  const css = (n, fb) => (getComputedStyle(document.documentElement).getPropertyValue(n) || '').trim() || fb;
  const pal = () => FALLBACK.map((f, i) => css('--s' + (i + 1), f));
  const compact = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 2 });
  const full = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 });
  const fmtNum = v => (typeof v === 'number' ? full.format(v) : String(v));
  const tick = v => (typeof v === 'number' ? compact.format(v) : v);
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  function alpha(c, a) {            // '#rrggbb' + 0..1 -> rgba()
    const m = /^#([0-9a-f]{6})$/i.exec(c); if (!m) return c;
    const n = parseInt(m[1], 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
  }

  function theme() {
    if (!g.Chart) return;
    const d = Chart.defaults, ink = css('--text', '#16191f'), ink2 = css('--ink2', '#4a505c'), mute = css('--mute', '#646a78'),
      line = css('--line', '#e4e6eb'), surface = css('--panel', '#ffffff'), font = css('--font', 'system-ui,sans-serif');
    d.font.family = font; d.font.size = 11; d.color = mute; d.borderColor = line;
    d.scale.grid.color = line; d.scale.grid.drawTicks = false; d.scale.border.display = false; d.scale.ticks.padding = 6;
    d.elements.bar.borderRadius = 3; d.elements.bar.borderSkipped = false;
    d.elements.line.borderWidth = 2; d.elements.line.tension = 0.4; d.elements.line.borderJoinStyle = 'round'; d.elements.line.borderCapStyle = 'round';
    d.elements.point.hoverRadius = 5;
    const tt = d.plugins.tooltip;
    Object.assign(tt, { backgroundColor: surface, titleColor: mute, bodyColor: ink, borderColor: line, borderWidth: 1, cornerRadius: 8, padding: 10, boxPadding: 4,
      usePointStyle: true, caretSize: 0, caretPadding: 8, titleFont: { size: 11, weight: '400' }, bodyFont: { size: 12 }, titleMarginBottom: 6 });
    const lg = d.plugins.legend; lg.align = 'start';
    Object.assign(lg.labels, { usePointStyle: true, pointStyle: 'rect', boxWidth: 10, boxHeight: 10, color: ink2, padding: 14, font: { size: 12 } });
    Object.assign(d.plugins.title, { align: 'start', color: ink, font: { size: 13, weight: '600' }, padding: { top: 0, bottom: 10 } });
  }

  function destroy(box) {
    if (box._pq) { try { box._pq.destroy(); } catch (e) { /* already gone */ } box._pq = null; }
    box.innerHTML = '';
  }

  const BAR = 16;                  // every bar is at most this thick, so bars look the same on every chart
  const clip = s => (s.length > 22 ? s.slice(0, 21) + '…' : s);
  const sumBy = (rows, xi, yi, l) => { const m = rows.filter(r => r[xi] === l); return m.length ? m.reduce((a, r) => a + (+r[yi] || 0), 0) : null; };
  const xAxis = (title, extra) => ({ grid: { display: false }, title: { display: !!title, text: title || '' }, ticks: { maxRotation: 45, autoSkip: true, callback(v) { return this.type === 'category' ? clip(String(this.getLabelForValue(v))) : tick(v); } }, ...extra });
  const yAxis = (title, extra) => ({ beginAtZero: true, title: { display: !!title, text: title || '' }, ticks: { callback: tick }, ...extra });

  function boxPlugin(rows, ci) {
    return {
      id: 'pqbox',
      afterDatasetsDraw(chart) {
        const { ctx, scales: { y } } = chart, meta = chart.getDatasetMeta(0), whisk = css('--line2', '#868c99'), med = css('--text', '#16191f');
        ctx.save(); ctx.lineCap = 'round';
        meta.data.forEach((bar, i) => {
          const r = rows[i], x = bar.x, w = bar.width / 2, cap = w / 2, py = v => y.getPixelForValue(v);
          ctx.strokeStyle = whisk; ctx.lineWidth = 1.5; ctx.beginPath();
          ctx.moveTo(x, py(r[ci.q3])); ctx.lineTo(x, py(r[ci.hi])); ctx.moveTo(x - cap, py(r[ci.hi])); ctx.lineTo(x + cap, py(r[ci.hi]));
          ctx.moveTo(x, py(r[ci.q1])); ctx.lineTo(x, py(r[ci.lo])); ctx.moveTo(x - cap, py(r[ci.lo])); ctx.lineTo(x + cap, py(r[ci.lo]));
          ctx.stroke();
          ctx.strokeStyle = med; ctx.lineWidth = 3; ctx.beginPath(); ctx.moveTo(x - w, py(r[ci.median])); ctx.lineTo(x + w, py(r[ci.median])); ctx.stroke();
        });
        ctx.restore();
      }
    };
  }

  function heat(box, columns, rows) {
    const [ca, cb, cv] = [0, 1, 2], xs = [...new Set(rows.map(r => r[ca]))], ys = [...new Set(rows.map(r => r[cb]))];
    const val = new Map(rows.map(r => [r[ca] + '\u0000' + r[cb], +r[cv]])), max = Math.max(...rows.map(r => +r[cv]), 0) || 1;
    let h = `<div class="pq-heat"><table><thead><tr><th>${esc(columns[cb].name)} ↓ · ${esc(columns[ca].name)} →</th>` + xs.map(x => `<th>${esc(x)}</th>`).join('') + '</tr></thead><tbody>';
    for (const y of ys) {
      h += `<tr><th>${esc(y)}</th>`;
      for (const x of xs) {
        const v = val.get(x + '\u0000' + y);
        if (v === undefined) { h += '<td class="none"></td>'; continue; }
        const t = v / max;     // accent ramp; text flips to the on-accent colour when the cell is dark enough to need it
        h += `<td style="background:color-mix(in srgb, var(--accent) ${Math.round(8 + 80 * t)}%, var(--panel));${t > .55 ? 'color:var(--onaccent)' : ''}" title="${esc(x)} · ${esc(y)}: ${fmtNum(v)}">${compact.format(v)}</td>`;
      }
      h += '</tr>';
    }
    box.innerHTML = h + '</tbody></table></div>';
    if (!document.getElementById('pq-heat-css')) {
      const st = document.createElement('style'); st.id = 'pq-heat-css';
      st.textContent = '.pq-heat{height:100%;overflow:auto}.pq-heat table{border-collapse:separate;border-spacing:2px;font:12px var(--font,system-ui);width:100%}' +
        '.pq-heat th{position:sticky;top:0;background:var(--panel);color:var(--mute);font-size:10px;letter-spacing:.08em;text-transform:uppercase;font-weight:600;padding:5px 8px;text-align:left;white-space:nowrap}' +
        '.pq-heat tbody th{position:static;text-transform:none;letter-spacing:0;font-size:12px;color:var(--text)}' +
        '.pq-heat td{padding:7px 8px;text-align:right;border-radius:4px;color:var(--text);white-space:nowrap;font-variant-numeric:tabular-nums;font-weight:500}.pq-heat td.none{background:transparent}';
      document.head.appendChild(st);
    }
  }

  function renderViz(box, spec, columns, rows) {
    destroy(box); theme();
    live.add(box); box._pqargs = [spec, columns, rows];
    const t = spec.type, names = columns.map(c => c.name), P = pal(), surface = css('--panel', '#fff'), accent = css('--accent', P[0]);
    const title = spec.title ? { display: true, text: spec.title } : { display: false };
    if (!rows.length) { box.innerHTML = '<div style="padding:18px;color:var(--mute)">No rows to chart.</div>'; return; }
    if (t === 'heatmap') return heat(box, columns, rows);
    const cv = document.createElement('canvas'); box.appendChild(cv);
    const base = { maintainAspectRatio: false, animation: false, layout: { padding: { top: 4, right: 10, bottom: 2, left: 2 } }, interaction: { mode: 'index', intersect: false }, plugins: { title, legend: { display: false } } };
    let cfg;
    if (t === 'hist') {
      cfg = { type: 'bar', data: { labels: rows.map(r => r[0]), datasets: [{ label: 'rows', data: rows.map(r => r[1]), backgroundColor: alpha(P[0], .85), borderColor: surface, borderWidth: 1, categoryPercentage: 1, barPercentage: .96, borderRadius: 2 }] },
        options: { ...base, scales: { x: xAxis(), y: yAxis() } } };
    } else if (t === 'pareto') {
      const line = css('--lineblue', P[1]);
      cfg = { type: 'bar', data: { labels: rows.map(r => String(r[0])), datasets: [
          { type: 'bar', label: columns[1].name, data: rows.map(r => r[1]), backgroundColor: alpha(P[0], .9), borderWidth: 0, maxBarThickness: BAR, barPercentage: .6, categoryPercentage: .8, borderRadius: 4, yAxisID: 'y', order: 2 },
          { type: 'line', label: 'cumulative %', data: rows.map(r => r[2]), borderColor: line, backgroundColor: surface, pointBorderColor: line, pointBackgroundColor: surface, pointBorderWidth: 2, pointRadius: rows.length > 30 ? 0 : 3, yAxisID: 'y2', order: 1 }] },
        options: { ...base, plugins: { ...base.plugins, legend: { display: true } }, scales: { x: xAxis(), y: yAxis(),
            y2: { position: 'right', min: 0, max: 100, grid: { display: false }, ticks: { callback: v => v + '%', color: line } } } } };
    } else if (t === 'box') {
      const ci = { lo: 1, q1: 2, median: 3, q3: 4, hi: 5, n: 6, out: 7 };
      cfg = { type: 'bar', data: { labels: rows.map(r => String(r[0])), datasets: [{ label: 'IQR', data: rows.map(r => [r[ci.q1], r[ci.q3]]), backgroundColor: alpha(P[0], .3), borderColor: P[0], borderWidth: 1.5, maxBarThickness: 56, barPercentage: .5, categoryPercentage: .9, borderRadius: 3 }] },
        options: { ...base, interaction: { mode: 'nearest', intersect: true }, plugins: { ...base.plugins, tooltip: { callbacks: { label: c => { const r = rows[c.dataIndex];
              return [`median ${fmtNum(r[ci.median])}`, `Q1 ${fmtNum(r[ci.q1])} · Q3 ${fmtNum(r[ci.q3])}`, `whiskers ${fmtNum(r[ci.lo])} – ${fmtNum(r[ci.hi])}`, `${r[ci.n].toLocaleString()} values, ${r[ci.out].toLocaleString()} outliers`]; } } } },
          scales: { x: xAxis(), y: yAxis('', { beginAtZero: false, min: Math.min(...rows.map(r => r[ci.lo])), max: Math.max(...rows.map(r => r[ci.hi])) }) } },
        plugins: [boxPlugin(rows, ci)] };
    } else {
      const xi = names.indexOf(spec.x), yi = names.indexOf(spec.y), si = spec.series ? names.indexOf(spec.series) : -1;
      const type = t === 'area' ? 'line' : t === 'stacked' ? 'bar' : t === 'pie' ? 'doughnut' : t, xnum = t === 'scatter' && columns[xi].kind === 'num';
      const labels = [...new Set(rows.map(r => r[xi]))];
      let datasets;
      if (t === 'pie') {
        datasets = [{ data: labels.map(l => sumBy(rows, xi, yi, l)), backgroundColor: labels.map((_, k) => P[k % P.length]), borderColor: surface, borderWidth: 2, borderRadius: 3, spacing: 2, hoverOffset: 3 }];
      } else {
        const groups = si < 0 ? [null] : [...new Set(rows.map(r => r[si]))];
        datasets = groups.map((gv, k) => {
          const sub = gv === null ? rows : rows.filter(r => r[si] === gv), col = P[k % P.length];
          const pts = xnum ? sub.map(r => ({ x: +r[xi], y: +r[yi] })) : labels.map(l => sumBy(sub, xi, yi, l));
          const ds = { label: gv === null ? spec.y : String(gv), data: pts, spanGaps: true, tension: 0.4, cubicInterpolationMode: 'monotone' };
          if (type === 'bar') {
            // one series that goes below zero reads as gain / loss: green and red, as in the portfolio design
            const signed = si < 0 && t !== 'stacked' && pts.some(v => v < 0);
            Object.assign(ds, { backgroundColor: signed ? pts.map(v => (v < 0 ? css('--err', '#c0392b') : css('--ok', '#13753a'))) : alpha(col, .9), borderWidth: 0, maxBarThickness: BAR, barPercentage: .6, categoryPercentage: .8, borderRadius: 4 });
          } else if (type === 'line') {
            const dense = pts.length > 40;
            Object.assign(ds, { borderColor: col, backgroundColor: t === 'area' ? alpha(col, .16) : col, fill: t === 'area', pointBackgroundColor: surface, pointBorderColor: col, pointBorderWidth: 2,
              pointRadius: c => (c.dataIndex === pts.length - 1 ? 5 : dense ? 0 : 3) });
          } else Object.assign(ds, { backgroundColor: alpha(col, .75), borderColor: col, pointRadius: 4 });   // scatter
          return ds;
        });
      }
      const stacked = t === 'stacked' || (t === 'area' && si >= 0), horiz = (t === 'bar' || t === 'stacked') && (spec.orient ? spec.orient === 'h' : t === 'bar' && si < 0 && labels.length <= 12), ttl = t === 'scatter';
      cfg = { type, data: { labels: xnum ? undefined : labels.map(String), datasets },
        options: { ...base, interaction: t === 'scatter' || t === 'pie' ? { mode: 'nearest', intersect: true } : base.interaction,
          plugins: { ...base.plugins, legend: { display: t === 'pie' || datasets.length > 1, position: t === 'pie' ? 'right' : 'top' } },
          ...(t === 'pie' ? { cutout: '82%' } : horiz
            ? { indexAxis: 'y', interaction: { mode: 'nearest', axis: 'y', intersect: false },
                scales: { x: yAxis('', { stacked }), y: { stacked, grid: { display: false }, ticks: { padding: 8, callback(v) { return clip(String(this.getLabelForValue(v))); } } } } }
            : { scales: { x: xAxis(ttl ? spec.x : '', { ...(xnum ? { type: 'linear' } : {}), stacked, ...(xnum ? { grid: { display: true } } : {}) }), y: yAxis(ttl ? spec.y : '', { stacked, beginAtZero: t !== 'scatter' }) } }) } };
    }
    box._pq = new Chart(cv, cfg);
    return box._pq;
  }

  function rethemeAll() {
    live.forEach(b => { if (!b.isConnected) { live.delete(b); return; } renderViz(b, ...b._pqargs); });
  }

  g.PQ = { palette: pal, renderViz, rethemeAll, theme };
})(window);
