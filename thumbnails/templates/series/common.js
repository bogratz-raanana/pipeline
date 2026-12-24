// Hebrew display type, fitted to a box by its real ink (canvas metrics) and drawn as SVG text.
const NS = "http://www.w3.org/2000/svg";
const F = (s, f) => /^\d/.test(f) ? f.replace(" ", ` ${s}px `) : `${s}px ${f}`;   // "800 B" -> "800 200px B"
const cv = document.createElement("canvas").getContext("2d");
function ink(text, font) {
  cv.font = F(200, font); cv.wordSpacing = `${(window.WS || {})[font.split(" ").at(-1)] || 0}px`; cv.direction = "rtl"; cv.textAlign = "center";
  const m = cv.measureText(text), h = cv.measureText("ה");
  return { l: m.actualBoundingBoxLeft, r: m.actualBoundingBoxRight,
           w: m.actualBoundingBoxLeft + m.actualBoundingBoxRight, cap: h.actualBoundingBoxAscent,
           asc: m.actualBoundingBoxAscent, desc: Math.max(0, m.actualBoundingBoxDescent) };
}
function put(parent, text, font, tf, cls) {
  const t = document.createElementNS(NS, "text");
  t.textContent = text; t.setAttribute("class", cls || "");
  t.setAttribute("style", `font:${F(200, font)};direction:rtl;text-anchor:middle;word-spacing:${(window.WS || {})[font.split(" ").at(-1)] || 0}px`);
  t.setAttribute("transform", tf); parent.appendChild(t); return t;
}
// one line filling box {x,y,w,h}; ratio = how tall/wide letters may be stretched
function fitLine(parent, text, font, b, o = {}) {
  const m = ink(text, font); let sx = b.w / m.w, sy = b.h / m.cap;
  sy = Math.min(sy, sx * (o.maxY || 1)); sx = Math.min(sx, sy * (o.maxX || 1));
  const w = m.w * sx, right = o.align === "left" ? b.x + w : o.align === "center" ? b.x + (b.w + w) / 2 : b.x + b.w;
  const cx = right - m.r * sx, base = b.y + (o.valign === "top" ? m.cap * sy : (b.h + m.cap * sy) / 2);
  (o.layers || [o.cls || ""]).forEach(c => put(parent, text, font, `translate(${cx} ${base}) scale(${sx} ${sy})`, c));
  return { x: right - w, right, y: base - m.cap * sy, base, w, bottom: base + m.desc * sy };
}
// several lines, every one justified to the same width
function fitStack(parent, lines, font, b, o = {}) {
  const gap = o.gap ?? 26, ms = lines.map(t => ink(t, font));
  let sx = ms.map(m => b.w / m.w), sy = sx.map((s, i) => Math.min(s * (o.maxY || 1), (o.capMax || 999) / ms[i].cap));
  // descenders / lamed between two lines need air
  const air = ms.map((m, i) => i ? gap + Math.max(ms[i - 1].desc * sy[i - 1], 0) * .55 + Math.max(m.asc - m.cap, 0) * sy[i] * .75 : Math.max(m.asc - m.cap, 0) * sy[i]);
  const tot = sy.reduce((a, s, i) => a + s * ms[i].cap + air[i], 0) + ms.at(-1).desc * sy.at(-1);
  const k = Math.min(1, b.h / tot); sy = sy.map(s => s * k); sx = sx.map((s, i) => Math.min(s, sy[i] * (o.maxX || 1)));
  let y = b.y + (o.valign === "center" ? (b.h - tot * k) / 2 : 0), out = [];
  lines.forEach((t, i) => {
    y += air[i] * k; const cap = ms[i].cap * sy[i];
    const f = typeof font === "string" ? font : font[i];
    out.push(fitLine(parent, t, f, { x: b.x, y, w: Math.min(b.w, ms[i].w * sx[i] + .5), h: cap }, { ...o, maxY: 9, maxX: 9, align: "left" }));
    const slack = b.w - ms[i].w * sx[i];
    if (o.align !== "left" && slack > 1) shift(parent, o, out.at(-1), o.align === "center" ? slack / 2 : slack);
    y += cap;
  });
  return { lines: out, bottom: Math.max(y, out.at(-1).bottom) };
}
function shift(parent, o, r, dx) {
  const n = (o.layers || [1]).length, k = [...parent.children].slice(-n);
  k.forEach(e => e.setAttribute("transform", `translate(${dx} 0) ` + e.getAttribute("transform")));
  r.x += dx; r.right += dx;
}
// free width of the text column between y0 and y1 (the rabbi is always on top, so text keeps clear of him)
const room = (D, x, max, y0, y1, pad = 22) => Math.max(240, Math.min(max, Math.min(...D.left.slice(Math.max(0, y0 >> 3), (y1 >> 3) + 1)) - pad - x));
