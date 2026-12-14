// Nadi: every plotted thing. Sparklines, meters and the history chart.
// Rules followed (dataviz): thin marks, hairline solid grid, dashed reference lines with a name and
// number, gaps where there is no data, one axis, text in ink (never in the series colour),
// a crosshair tooltip that lists every series, keyboard access, and a table twin for every chart.

import { h, s, clear, setStyle } from "./dom.js";
import { isNum, niceTicks, niceCeil, clamp, clock, weekday, dateShort, dateTime, num } from "./format.js";

// ---------------------------------------------------------------- meter

/** A thin meter. Returns { el, set(pct, level) }. level: ok | watch | warn | crit colours the fill. */
export function createMeter(cls = "") {
  const fill = h("i", { class: "meter-fill" });
  const el = h("span", { class: ("meter " + cls).trim(), "aria-hidden": "true" }, fill);
  return {
    el,
    set(p, level = "ok") {
      const ok = isNum(p);
      // the full-length fill slides in from the left: a transform, so no layout on every frame
      setStyle(fill, "transform", `translateX(${ok ? (clamp(p, 0, 100) - 100).toFixed(1) : -100}%)`);
      if (el.dataset.level !== level) el.dataset.level = level;
      el.classList.toggle("is-empty", !ok);
    },
  };
}

// ---------------------------------------------------------------- sparkline

function segments(values, x, y) {
  // Split at nulls so a gap in the data is a gap in the line.
  const segs = [];
  let cur = null;
  for (let i = 0; i < values.length; i++) {
    const v = values[i];
    if (!isNum(v)) { cur = null; continue; }
    if (!cur) { cur = []; segs.push(cur); }
    cur.push([x(i), y(v)]);
  }
  return segs;
}

function linePath(segs) {
  let d = "";
  for (const seg of segs) {
    if (seg.length === 1) {
      const [px, py] = seg[0];
      d += `M${(px - 0.6).toFixed(1)} ${py.toFixed(1)}h1.2`;
      continue;
    }
    for (let i = 0; i < seg.length; i++) d += (i ? "L" : "M") + seg[i][0].toFixed(1) + " " + seg[i][1].toFixed(1);
  }
  return d;
}

function areaPath(segs, yBase) {
  let d = "";
  for (const seg of segs) {
    if (seg.length < 2) continue;
    d += "M" + seg[0][0].toFixed(1) + " " + yBase.toFixed(1);
    for (const [px, py] of seg) d += "L" + px.toFixed(1) + " " + py.toFixed(1);
    d += "L" + seg[seg.length - 1][0].toFixed(1) + " " + yBase.toFixed(1) + "Z";
  }
  return d;
}

/**
 * A small trend line for a tile: the last five minutes in quiet ink, "now" as an accent dot.
 * opts.domain(allValues) -> [lo, hi]. Up to two series (the second one dashed-free, lighter ink).
 */
export function createSparkline(host, opts = {}) {
  const H = opts.height || 30;
  const paths = [s("path", { class: "spark-line" }), s("path", { class: "spark-line spark-line-2" })];
  const dots = [s("circle", { class: "spark-dot", r: 3.2, visibility: "hidden" }), s("circle", { class: "spark-dot spark-dot-2", r: 3.2, visibility: "hidden" })];
  const svg = s("svg", { class: "spark", height: H, "aria-hidden": "true", focusable: "false" }, paths[1], paths[0], dots[1], dots[0]);
  host.append(svg);
  let W = 0;
  let last = null;

  function draw() {
    if (!last || W < 20) return;
    const lists = last.filter(Boolean);
    const all = [];
    for (const l of lists) for (const v of l) if (isNum(v)) all.push(v);
    const n = Math.max(2, ...lists.map((l) => l.length));
    const [lo, hi] = opts.domain ? opts.domain(all) : [Math.min(...all, 0), Math.max(...all, 1)];
    const padR = 5, padY = 4.5;
    const x = (i) => (i / (n - 1)) * (W - padR - 1) + 1;
    const y = (v) => H - padY - ((clamp(v, lo, hi) - lo) / (hi - lo || 1)) * (H - padY * 2);
    for (let k = 0; k < 2; k++) {
      const vals = last[k];
      if (!vals || !vals.some(isNum)) {
        paths[k].setAttribute("d", "");
        dots[k].setAttribute("visibility", "hidden");
        continue;
      }
      // right-align shorter lists so "now" is always at the right edge
      const off = n - vals.length;
      const segs = segments(vals, (i) => x(i + off), y);
      paths[k].setAttribute("d", linePath(segs));
      const li = vals.length - 1;
      if (isNum(vals[li])) {
        dots[k].setAttribute("cx", x(li + off).toFixed(1));
        dots[k].setAttribute("cy", y(vals[li]).toFixed(1));
        dots[k].setAttribute("visibility", "visible");
      } else dots[k].setAttribute("visibility", "hidden");
    }
  }

  const ro = new ResizeObserver((entries) => {
    const w = Math.round(entries[0].contentRect.width);
    if (w && w !== W) {
      W = w;
      svg.setAttribute("width", W);
      svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
      draw();
    }
  });
  ro.observe(host);

  return {
    set(a, b = null) { last = [a, b]; draw(); },
  };
}

// ---------------------------------------------------------------- history chart

const RANGE_TICKS = {
  // [unit, step for narrow plots, step for wide plots]
  live: ["min", 1, 1],
  "1h": ["min", 15, 10],
  "24h": ["hour", 6, 3],
  "7d": ["day", 2, 1],
  "30d": ["day", 7, 5],
};

function timeTicks(t0, t1, range, wide) {
  const [unit, narrowStep, wideStep] = RANGE_TICKS[range] || RANGE_TICKS["24h"];
  const step = wide ? wideStep : narrowStep;
  const out = [];
  const d = new Date(t0 * 1000);
  if (unit === "min") {
    d.setSeconds(0, 0);
    d.setMinutes(Math.ceil(d.getMinutes() / step) * step);
    while (d.getTime() / 1000 <= t1) {
      if (d.getTime() / 1000 >= t0) out.push({ t: d.getTime() / 1000, label: clock(d.getTime() / 1000) });
      d.setMinutes(d.getMinutes() + step);
    }
  } else if (unit === "hour") {
    d.setMinutes(0, 0, 0);
    d.setHours(Math.ceil(d.getHours() / step) * step);
    while (d.getTime() / 1000 <= t1) {
      const ts = d.getTime() / 1000;
      if (ts >= t0) out.push({ t: ts, label: d.getHours() === 0 ? weekday(ts) : clock(ts) });
      d.setHours(d.getHours() + step);
    }
  } else {
    d.setHours(24, 0, 0, 0);
    let i = 0;
    while (d.getTime() / 1000 <= t1) {
      const ts = d.getTime() / 1000;
      if (i % step === 0) out.push({ t: ts, label: range === "7d" ? weekday(ts) : dateShort(ts) });
      d.setDate(d.getDate() + 1);
      i++;
    }
  }
  return out;
}

function tipTime(ts, range) {
  if (range === "live" || range === "1h") return clock(ts, true);
  return dateTime(ts);
}

/**
 * The history chart. Give it a <figure>-like host; it owns the plot, the tooltip and the table.
 *
 *   chart.set({
 *     t, range,
 *     series: [{ key, label, values, color: "s1" | "s2", kind: "line" | "peak", area }],
 *     unit: { tick(v), full(v), domain: [lo, hi] | null, floor: 0 | null, minTop, pad },
 *     thresholds: [{ v, label }],          // dashed reference lines
 *     showThresholds: true,                // stretch the axis so they are in view
 *     name: "CPU busy",
 *   })
 */
export function createChart(host) {
  const svg = s("svg", { class: "chart-svg", role: "img" });
  const tip = h("div", { class: "chart-tip", hidden: true, role: "presentation" });
  const empty = h("p", { class: "chart-empty", hidden: true });
  const note = h("p", { class: "chart-note", hidden: true });
  const plot = h("div", {
    class: "chart-plot", tabindex: "0", role: "group",
    "aria-label": "History chart. Use the left and right arrow keys to read values, or switch to the table.",
  }, svg, note, tip, empty);
  const tableWrap = h("div", { class: "chart-table-wrap", hidden: true, tabindex: "0", role: "region", "aria-label": "History as a table" });
  host.append(plot, tableWrap);

  let W = 0;
  const H = 208;
  let model = null;      // last data given to set()
  let geo = null;        // geometry of the last draw
  let hover = -1;        // index under the crosshair, or -1
  let tableOn = false;
  let touchHideTimer = 0;

  const gCross = s("g", { class: "chart-cross", visibility: "hidden" });

  // How wide a reference line's name is, measured once per name (the font never changes).
  const refWidths = new Map();
  function refWidth(label) {
    let w = refWidths.get(label);
    if (w) return w;
    const probe = s("text", { class: "chart-reflabel", visibility: "hidden" }, label);
    svg.append(probe);
    try { w = probe.getComputedTextLength(); } catch { w = 0; }
    probe.remove();
    if (!(w > 0)) return label.length * 5.7;          // not laid out yet: a fair guess, measured next time
    refWidths.set(label, w);
    return w;
  }

  function draw() {
    if (!model || W < 60) return;
    clear(svg);
    const { t, series, unit, thresholds = [], range } = model;
    const n = t.length;
    const shown = series.filter((se) => se.values.some(isNum));
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("width", W);
    svg.setAttribute("height", H);

    note.hidden = true;
    if (!n || !shown.length) {
      empty.hidden = false;
      empty.textContent = model.loading ? "Reading the history" : "No readings for this stretch yet.";
      geo = null;
      hideTip();
      svg.setAttribute("aria-label", (model.name || "History") + ": no readings yet.");
      return;
    }
    empty.hidden = true;

    // ---- y domain
    let lo, hi;
    const all = [];
    for (const se of shown) for (const v of se.values) if (isNum(v)) all.push(v);
    const dmin = Math.min(...all), dmax = Math.max(...all);
    if (unit.domain) [lo, hi] = unit.domain;
    else {
      lo = unit.floor ?? (unit.lo ? unit.lo(dmin) : Math.floor((dmin - (unit.pad ?? 0)) / 10) * 10);
      let top = Math.max(dmax, unit.minTop ?? 0);
      if (model.showThresholds && thresholds.length) top = Math.max(top, Math.max(...thresholds.map((x) => x.v)));
      hi = unit.ceil ? unit.ceil(top) : niceCeil(top * 1.08);
      if (!(hi > lo)) hi = lo + 1;
    }
    const ticksY = unit.ticks ? unit.ticks(lo, hi) : niceTicks(lo, hi, 3);
    const labelsY = ticksY.map((v) => unit.tick(v, hi));
    const gutter = clamp(Math.max(...labelsY.map((l) => l.length)) * 6.4 + 10, 30, 64);
    const m = { l: gutter, r: 10, t: 14, b: 26 };
    const pw = W - m.l - m.r, ph = H - m.t - m.b;
    const x = (i) => m.l + (n === 1 ? pw / 2 : (i / (n - 1)) * pw);
    const y = (v) => m.t + ph - ((clamp(v, lo, hi) - lo) / (hi - lo)) * ph;
    geo = { m, pw, ph, x, y, n, lo, hi };

    // ---- grid and y labels (solid hairlines, one step off the surface)
    const gGrid = s("g", { class: "chart-grid" });
    ticksY.forEach((v, i) => {
      const yy = Math.round(y(v)) + 0.5;
      gGrid.append(s("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: v === lo ? "chart-base" : "" }));
      gGrid.append(s("text", { x: m.l - 8, y: yy + 3.6, "text-anchor": "end", class: "chart-ytick" }, labelsY[i]));
    });
    if (unit.axisUnit) gGrid.append(s("text", { x: W - m.r, y: m.t - 4, "text-anchor": "end", class: "chart-unit" }, unit.axisUnit(hi)));
    svg.append(gGrid);

    // ---- x labels
    const gX = s("g", { class: "chart-xaxis" });
    const tEnd = t[n - 1] + (model.step || 0);
    const span = tEnd - t[0] || 1;
    let lastRight = -Infinity;
    for (const tk of timeTicks(t[0], t[n - 1], range, pw > 520)) {
      const xx = m.l + ((tk.t - t[0]) / (t[n - 1] - t[0] || span)) * pw;
      const half = tk.label.length * 3.1;
      let anchor = "middle", lx = xx;
      if (xx - half < m.l - 4) { anchor = "start"; lx = Math.max(xx, m.l - 4); }
      else if (xx + half > W - 2) { anchor = "end"; lx = Math.min(xx, W - 2); }
      const left = anchor === "middle" ? lx - half : anchor === "start" ? lx : lx - half * 2;
      if (left < lastRight + 10) continue;
      lastRight = left + half * 2;
      gX.append(s("line", { x1: xx, x2: xx, y1: m.t + ph, y2: m.t + ph + 4, class: "chart-xtickmark" }));
      gX.append(s("text", { x: lx, y: H - 7, "text-anchor": anchor, class: "chart-xtick" }, tk.label));
    }
    svg.append(gX);

    // ---- data: washes first, then peaks, then the main lines
    const gData = s("g", { class: "chart-data" });
    const main = shown.filter((se) => se.kind !== "peak");
    for (const se of shown) {
      se._segs = segments(se.values, x, y);
      if (se.area && main.length === 1) gData.append(s("path", { d: areaPath(se._segs, m.t + ph), class: "chart-area c-" + se.color }));
    }
    for (const se of shown) if (se.kind === "peak") gData.append(s("path", { d: linePath(se._segs), class: "chart-line chart-peak c-" + se.color }));

    // ---- reference lines: over washes, under the data lines
    const inView = thresholds.filter((th) => th.v > lo && th.v <= hi).sort((a, b) => b.v - a.v);
    const gRef = s("g", { class: "chart-refs" });
    const gRefNames = s("g", { class: "chart-refnames" });   // names sit over the data, with a halo, so a spike cannot strike them out
    let prevRef = null;
    for (const th of inView) {
      const yy = Math.round(y(th.v)) + 0.5;
      gRef.append(s("line", { x1: m.l, x2: W - m.r, y1: yy, y2: yy, class: "chart-ref" }));
      // The name sits on its own line (its halo breaks the dashes), at the left end, away from "now"
      // at the right where the newest data is. A line too close to the one above it gets its name
      // one step to the right, so the two never collide and neither lands on a gridline.
      const wide = refWidth(th.label) + 8;
      let lx = m.l;
      if (prevRef && yy - prevRef.yy < 13 && prevRef.right + 8 + wide <= W - m.r) lx = prevRef.right + 8;
      gRefNames.append(
        s("rect", { x: lx, y: yy - 7, width: wide, height: 14, class: "chart-refback" }),
        s("text", { x: lx + 3, y: yy + 3.7, "text-anchor": "start", class: "chart-reflabel" }, th.label));
      prevRef = { yy, right: lx + wide };
    }
    svg.append(gData, gRef);
    const gLines = s("g", { class: "chart-data" });
    for (const se of shown) if (se.kind !== "peak") gLines.append(s("path", { d: linePath(se._segs), class: "chart-line c-" + se.color }));
    svg.append(gLines, gRefNames);

    // ---- crosshair layer
    clear(gCross);
    gCross.append(s("line", { class: "chart-crossline", y1: m.t, y2: m.t + ph }));
    for (const se of shown) gCross.append(s("circle", { class: "chart-crossdot c-" + se.color, r: 4.5, "data-key": se.key }));
    svg.append(gCross);
    model._shown = shown;

    const lastVals = shown.filter((se) => se.kind !== "peak").map((se) => {
      const v = [...se.values].reverse().find(isNum);
      return `${se.label} ${isNum(v) ? unit.full(v) : "no reading"}`;
    });
    svg.setAttribute("aria-label", `${model.name || "History"}. Latest: ${lastVals.join(", ")}.`);

    // ---- readings that start late in the window: say so in the empty part, so it looks meant
    let first = n;
    for (const se of shown) { const i = se.values.findIndex(isNum); if (i >= 0 && i < first) first = i; }
    const blank = first < n ? x(first) - m.l : 0;
    if (first > 0 && blank >= 132 && model.startNote) {
      const text = model.startNote(t[first], model.step || 0);
      if (text) {
        note.replaceChildren(h("span", { text }));
        note.style.left = Math.round(m.l + 10) + "px";
        note.style.width = Math.round(Math.min(blank - 26, 250)) + "px";
        note.style.top = Math.round(m.t + ph * 0.3) + "px";
        note.style.height = Math.round(ph * 0.62) + "px";
        note.hidden = false;
      }
    }

    if (hover >= 0) showAt(Math.min(hover, n - 1));
  }

  function hideTip() {
    hover = -1;
    tip.hidden = true;
    gCross.setAttribute("visibility", "hidden");
  }

  function showAt(i) {
    if (!geo || !model) return;
    const { x, y, m } = geo;
    hover = clamp(i, 0, geo.n - 1);
    const xx = x(hover);
    gCross.setAttribute("visibility", "visible");
    const line = gCross.firstChild;
    line.setAttribute("x1", xx); line.setAttribute("x2", xx);
    const dots = gCross.querySelectorAll("circle");
    model._shown.forEach((se, k) => {
      const v = se.values[hover];
      const dot = dots[k];
      if (!dot) return;
      if (isNum(v)) { dot.setAttribute("cx", xx); dot.setAttribute("cy", y(v)); dot.setAttribute("visibility", "inherit"); }
      else dot.setAttribute("visibility", "hidden");
    });

    // tooltip: value first (strong), name second, a short stroke as the key
    clear(tip);
    tip.append(h("p", { class: "tip-time", text: tipTime(model.t[hover], model.range) }));
    let any = false;
    for (const se of model._shown) {
      const v = se.values[hover];
      if (!isNum(v)) continue;
      any = true;
      tip.append(h("p", { class: "tip-row" },
        h("i", { class: "tip-key c-" + se.color + (se.kind === "peak" ? " is-peak" : "") }),
        h("b", { class: "tip-val", text: model.unit.full(v) }),
        h("span", { class: "tip-name", text: se.label })));
    }
    if (!any) tip.append(h("p", { class: "tip-none", text: "No reading here. The server was off, or Nadi was not running." }));
    tip.hidden = false;
    const tw = tip.offsetWidth, room = W;
    let left = xx + 12;
    if (left + tw > room - 2) left = xx - 12 - tw;
    left = clamp(left, 2, Math.max(2, room - tw - 2));
    tip.style.transform = `translate(${Math.round(left)}px, ${m.t - 4}px)`;
  }

  function indexFromEvent(e) {
    if (!geo) return -1;
    const r = svg.getBoundingClientRect();
    const px = e.clientX - r.left;
    return Math.round(((px - geo.m.l) / geo.pw) * (geo.n - 1));
  }

  plot.addEventListener("pointermove", (e) => {
    if (!geo || tableOn) return;
    clearTimeout(touchHideTimer);
    showAt(indexFromEvent(e));
  });
  plot.addEventListener("pointerdown", (e) => {
    if (!geo || tableOn) return;
    clearTimeout(touchHideTimer);
    showAt(indexFromEvent(e));
  });
  plot.addEventListener("pointerleave", (e) => {
    if (e.pointerType === "mouse") hideTip();
    else { clearTimeout(touchHideTimer); touchHideTimer = setTimeout(hideTip, 3500); }
  });
  plot.addEventListener("pointerup", (e) => {
    if (e.pointerType !== "mouse") { clearTimeout(touchHideTimer); touchHideTimer = setTimeout(hideTip, 3500); }
  });
  plot.addEventListener("keydown", (e) => {
    if (!geo) return;
    const stepBig = Math.max(1, Math.round(geo.n / 12));
    if (e.key === "ArrowLeft") { showAt((hover < 0 ? geo.n : hover) - (e.shiftKey ? stepBig : 1)); e.preventDefault(); }
    else if (e.key === "ArrowRight") { showAt((hover < 0 ? -1 : hover) + (e.shiftKey ? stepBig : 1)); e.preventDefault(); }
    else if (e.key === "Home") { showAt(0); e.preventDefault(); }
    else if (e.key === "End") { showAt(geo.n - 1); e.preventDefault(); }
    else if (e.key === "Escape" && hover >= 0) { hideTip(); e.stopPropagation(); e.preventDefault(); }
  });
  plot.addEventListener("blur", hideTip);

  function drawTable() {
    clear(tableWrap);
    if (!model) return;
    const { t, series, unit, range } = model;
    const shown = series.filter((se) => se.values.some(isNum));
    if (!t.length || !shown.length) {
      tableWrap.append(h("p", { class: "chart-empty-inline", text: "No readings for this stretch yet." }));
      return;
    }
    const group = Math.max(1, Math.ceil(t.length / 36));
    const head = h("tr", null, h("th", { scope: "col", text: "Time" }), shown.map((se) => h("th", { scope: "col", text: se.label })));
    const body = h("tbody");
    for (let end = t.length; end > 0; end -= group) {           // newest first
      const start = Math.max(0, end - group);
      const row = h("tr", null, h("th", { scope: "row", text: tipTime(t[start], range) }));
      for (const se of shown) {
        const vals = se.values.slice(start, end).filter(isNum);
        let val = null;
        if (vals.length) val = se.kind === "peak" ? Math.max(...vals) : vals.reduce((a, b) => a + b, 0) / vals.length;
        row.append(h("td", { text: val === null ? "no reading" : unit.full(val), class: val === null ? "is-none" : "" }));
      }
      body.append(row);
    }
    const table = h("table", { class: "chart-table" }, h("thead", null, head), body);
    const refs = (model.thresholds || []).map((th) => th.label).join(" · ");
    tableWrap.append(table);
    if (refs) tableWrap.append(h("p", { class: "chart-table-note", text: "Lines Nadi watches: " + refs + "." }));
    if (group > 1) tableWrap.append(h("p", { class: "chart-table-note", text: `Each row averages ${group} readings.` }));
  }

  const ro = new ResizeObserver((entries) => {
    const w = Math.round(entries[0].contentRect.width);
    if (w && w !== W) { W = w; draw(); }
  });
  ro.observe(plot);

  return {
    set(next) {
      model = next;
      plot.classList.toggle("is-loading", !!next.loading);
      if (tableOn) drawTable(); else draw();
    },
    setLoading(on) { plot.classList.toggle("is-loading", on); },
    showTable(on) {
      tableOn = on;
      plot.hidden = on;
      tableWrap.hidden = !on;
      if (on) drawTable(); else { hideTip(); draw(); }
    },
    destroy() { ro.disconnect(); clearTimeout(touchHideTimer); },
  };
}

/** Units for the charts: how to label the axis and how to say a value in full. */
export const UNITS = {
  pct: { domain: [0, 100], ticks: () => [0, 50, 100], tick: (v) => num(v) + "%", full: (v) => num(v, 1, true) + "%" },
  temp: {
    pad: 6, lo: (dmin) => Math.floor((dmin - 6) / 20) * 20, ceil: (top) => Math.ceil(top / 20) * 20,
    ticks: (lo, hi) => { const out = []; for (let v = lo; v <= hi; v += 20) out.push(v); return out; },
    tick: (v) => num(v) + "°", full: (v) => num(v, 1, true) + " °C",
  },
  load: { floor: 0, minTop: 1.5, tick: (v) => num(v, 1), full: (v) => num(v, 2) },
  rpm: { floor: 0, minTop: 1000, tick: (v) => num(v), full: (v) => num(v) + " rpm" },
  rate: (() => {
    const pick = (hi) => (hi >= 1e9 ? [1e9, "GB/s"] : hi >= 1e6 ? [1e6, "MB/s"] : hi >= 1e3 ? [1e3, "KB/s"] : [1, "B/s"]);
    return {
      floor: 0, minTop: 20000,
      tick: (v, hi) => { const [div] = pick(hi); return num(v / div, v / div < 10 && v ? 1 : 0); },
      axisUnit: (hi) => pick(hi)[1],
      full: (v) => {
        const [div, u] = pick(Math.max(v, 1));
        return num(v / div, v / div < 100 ? 1 : 0) + " " + u;
      },
    };
  })(),
};
