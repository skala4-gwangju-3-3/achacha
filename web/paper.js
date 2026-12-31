// 원고, 여백의 표시, 그리고 고른 의견이 원고 어디까지 이어지는지 그리는 길.
import { $, app, h, s } from "./common.js";
import { activeSteps, no, picked, requests, result, working } from "./state.js";

/** 한 자리에 뜻이 여럿이면 앞의 것을 보인다. */
const KINDS = { doubt: "지적", fix: "고침", recalc: "재계산", ask: "여쭐 곳", todo: "할 일", keep: "그대로", found: "찾음", source: "근거", memo: "메모", read: "읽음" };
const RANK = Object.keys(KINDS);
const still = matchMedia("(prefers-reduced-motion: reduce)");

let blocks = new Map(); // 자리 번호 → { el, sig, block }
let parts = [];         // 여백과 길에서 한 덩어리로 보는 것: 문단 하나 또는 표의 한 줄
let segments = [];
let threadKey = "";

// --- 원고 ---

/** 첫 줄이 제목인지. 제목 없이 본문으로 시작하는 원고도 있다. */
const isTitle = (b) => b.kind === "heading" ? !b.number && !/^(초록|요약|서론|abstract|[\dⅠ-Ⅹ]+[.\s])/i.test(b.text) : b.kind === "para" && b.text.length <= 60 && !/[.?!:]\s*$/.test(b.text);

export function buildPaper(doc) {
  blocks = new Map();
  parts = [];
  threadKey = "";
  const out = [], all = doc.blocks;
  const add = (b, tag, cls) => {
    const el = h(tag, { class: cls, "data-id": b.id });
    blocks.set(b.id, { el, sig: null, block: b });
    return el;
  };
  for (let i = 0; i < all.length; i++) {
    const b = all[i];
    if (!b.table) {
      const el = add(b, "p", i === 0 && isTitle(b) ? "b first" : `b ${b.kind} l${b.level}`);
      parts.push({ el, ids: [b.id], kind: b.kind });
      out.push(el);
      continue;
    }
    const rows = new Map();
    for (; i < all.length && all[i].table === b.table; i++) {
      const c = all[i];
      if (!rows.has(c.row)) rows.set(c.row, new Map());
      if (!rows.get(c.row).has(c.col)) rows.get(c.row).set(c.col, []);
      rows.get(c.row).get(c.col).push(c);
    }
    i--;
    const width = Math.max(...[...rows.values()].flatMap((cols) => [...cols.keys()]));
    const trs = [...rows.values()].map((cols) => {
      // 빈 칸과 병합한 칸도 자리를 지킨다
      const tr = h("tr", {}, Array.from({ length: width }, (_, c) => h("td", {}, (cols.get(c + 1) ?? []).map((x) => add(x, "p", "")))));
      parts.push({ el: tr, ids: [...cols.values()].flat().map((x) => x.id), kind: "row", table: b.table, cells: width });
      return tr;
    });
    out.push(h("div", { class: "table" }, h("table", {}, h("tbody", {}, trs))));
  }
  $("paper").replaceChildren(...out, h("div", { class: "margin", id: "margin", "aria-hidden": "true" }));
}

/** 새 값을 적는 동안에는 아직 넣지 않은 값도 원고에 미리 보인다. */
function sheetEdits(sheet) {
  return sheet.rows.flatMap((r) => {
    const v = sheet.values[r.id]?.trim();
    if (!v || v === r.old) return [];
    return r.spots.map((x) => {
      const old = blocks.get(x.block)?.block.text.slice(x.start, x.end) ?? "";
      return { ...x, old, new: (old.startsWith("=") && !/^[=<>≤≥]/.test(v) ? "=" : "") + v, op: sheet.id, on: true, sure: false };
    });
  });
}

/** 승인 여부와 무관하게 지금 비교할 수 있는 고침. 다시 푸는 중인 옛 답은 쓰지 않는다. */
export function proposedEdits() {
  const run = app.run;
  return requests().flatMap(({ id }) => {
    const r = result(id);
    if (r?.status !== "fix" || run.skipped[id] !== undefined || working(id) || run.sheet?.id === id) return [];
    return r.edits.map((e) => ({ ...e, op: id, on: id === run.picked, sure: run.approved[id] !== undefined }));
  });
}

/** 지금 화면에 겹쳐 그릴 것을 자리마다 모은다. */
function collect() {
  const run = app.run, id = run.picked, r = working(id) ? null : picked(), kinds = new Map(), marks = new Map(), edits = new Map();
  const kind = (block, k) => {
    if (!block) return;
    const had = kinds.get(block);
    if (!had || RANK.indexOf(k) < RANK.indexOf(had)) kinds.set(block, k);
  };
  const mark = (block, start, end, cls) => {
    if (block && end > start) (marks.get(block) ?? marks.set(block, []).get(block)).push({ start, end, cls });
  };
  const quote = (block, text, cls) => {
    const at = blocks.get(block)?.block.text.indexOf(text) ?? -1;
    if (text && at >= 0) mark(block, at, at + text.length, cls);
  };
  const put = (e) => (edits.get(e.block) ?? edits.set(e.block, []).get(e.block)).push(e);

  for (const c of run.doc.comments) if (c.start !== null) mark(c.block, c.start, c.end, "memo");
  const mine = run.opinions.find((o) => o.id === id);
  if (mine?.block_id) kind(mine.block_id, "memo");

  proposedEdits().forEach(put);
  if (run.sheet && run.sheet.id === id) {
    sheetEdits(run.sheet).forEach(put);
    for (const row of run.sheet.rows) {
      const v = run.sheet.values[row.id], now = row.id === run.sheet.at;
      for (const x of row.spots) {
        kind(x.block, row.derived ? "read" : !v && v !== null ? "recalc" : v === null || v.trim() === row.old ? "keep" : "fix");
        mark(x.block, x.start, x.end, `spot ${v === null || v?.trim() === row.old ? "keep" : "recalc"} on${now ? " here" : ""}`);
      }
    }
  } else if (r) {
    if (run.skipped[id] === undefined) for (const e of r.edits) kind(e.block, "fix");
    for (const e of r.edits) for (const x of e.sources) if (x.kind === "block") { kind(x.block, "source"); quote(x.block, x.value, "cited"); }
    for (const x of r.spots) if (x.answer !== "fix") { const k = r.status === "ask" ? "ask" : x.answer; kind(x.block, k); mark(x.block, x.start, x.end, `spot ${k} on`); }
    for (const q of r.quotes) { kind(q.block, "source"); quote(q.block, q.text, "cited"); }
    for (const d of r.doubts) { kind(d.block, "doubt"); quote(d.block, d.quote, "doubted"); }
    if ((r.status === "student" && !r.spots.length) || r.status === "unsolved") for (const t of r.todos) for (const p of t.places) kind(p.block, "todo");
  } else if (id && run.items[id]) {
    for (const st of activeSteps(id)) {
      for (const c of st.calls) for (const b of c.blocks ?? []) kind(b, ["find", "count"].includes(c.tool) ? "found" : "read");
      for (const o of st.objections ?? []) quote(o.block, o.quote, "doubted");
    }
  }
  return { kinds, marks, edits };
}

const overlap = (e, k) => (e.start < k.end && k.start < e.end) || (e.start === k.start && e.end === k.end);

/** 같은 자리의 수정은 한 번만 보여 준다. 겹치는 대안은 지금 고른 의견을 우선한다. */
function distinctEdits(edits) {
  const kept = [];
  for (const e of edits) if (!kept.some((k) => overlap(e, k))) kept.push(e);
  return kept.sort((a, b) => a.start - b.start || a.end - b.end);
}

const changeText = (e) => [e.old ? h("del", {}, e.old) : null,
  e.new ? h("ins", { class: /^(?:약 )?[\d.,]+%\s*$/u.test(e.new) ? "amount" : null }, e.new) : null];
const relatedText = (e) => [h("span", { class: "sr" }, `${no(e.op)}번 의견의 수정: `), ...changeText(e)];
// 숫자 뒤의 단위와 조사가 행 처음으로 떨어지지 않게 같이 놓는다.
const numericPair = (e) => /^[\d.,%]{1,12}$/u.test(e.old) && /^[\d.,%]{1,12}$/u.test(e.new);
const unitEnd = (text, e, limit) => e.end + (text.slice(e.end, limit).match(/^[가-힣%]{1,8}(?![가-힣%])/u)?.[0].length ?? 0);
const withUnit = (edit, unit) => h("span", { class: "amount" }, edit, unit);

/** 문단 하나에 수정과 표시를 겹쳐 그린다. */
function marked(text, edits, marks) {
  const kept = distinctEdits(edits.toSorted((a, b) => b.on - a.on || a.start - b.start));
  const plain = (a, b) => {
    const cuts = [...new Set([a, b, ...marks.flatMap((m) => [m.start, m.end]).filter((x) => x > a && x < b)])].sort((x, y) => x - y);
    return cuts.slice(0, -1).map((from, i) => {
      const cls = [...new Set(marks.filter((m) => m.start <= from && cuts[i + 1] <= m.end).map((m) => m.cls))].join(" ");
      const part = text.slice(from, cuts[i + 1]);
      return cls ? h("span", { class: cls }, part) : part;
    });
  };
  const out = [], related = new Set(), together = kept.some((e) => e.on) && !app.run.sheet;
  let at = 0;
  for (const [i, e] of kept.entries()) {
    if (e.start > at) out.push(...plain(at, e.start));
    const other = together && !e.on;
    if (other) related.add(e.op);
    const edit = h("span", { class: `edit${e.on ? " on" : ""}${e.sure ? " sure" : ""}${other ? " related-edit" : ""}` }, other ? relatedText(e) : changeText(e));
    at = other && numericPair(e) ? unitEnd(text, e, kept[i + 1]?.start ?? text.length) : e.end;
    out.push(at > e.end ? withUnit(edit, plain(e.end, at)) : edit);
  }
  if (at < text.length) out.push(...plain(at, text.length));
  if (related.size) out.push(" ", h("span", { class: "related-paper", "aria-hidden": "true" }, [...related].map((id) => h("span", { class: "related-op" }, `${no(id)}번`))));
  return out;
}

export function drawPaper() {
  if (!app.run?.doc) return;
  const { kinds, marks, edits } = collect();
  for (const [id, b] of blocks) {
    const e = edits.get(id) ?? [], m = marks.get(id) ?? [], k = kinds.get(id) ?? "";
    const sig = JSON.stringify([e.map((x) => [x.start, x.end, x.new, x.op, x.on, x.sure]), Boolean(app.run.sheet), m, k]);
    if (sig === b.sig) continue; // 달라진 문단만 다시 그린다
    b.sig = sig;
    b.el.replaceChildren(...(b.block.number ? [`${b.block.number} `] : []), ...marked(b.block.text, e, m)); // 워드가 붙인 번호는 글에 들어 있지 않다
    if (b.block.table) b.el.parentElement.className = [...b.el.parentElement.children].map((p) => kinds.get(p.dataset.id)).filter(Boolean).sort((x, y) => RANK.indexOf(x) - RANK.indexOf(y))[0] ?? "";
  }
  segments = [];
  for (const p of parts) {
    const hit = p.ids.filter((i) => kinds.has(i));
    if (!hit.length) continue;
    const k = hit.map((i) => kinds.get(i)).sort((a, b) => RANK.indexOf(a) - RANK.indexOf(b))[0];
    const last = segments.at(-1);
    if (last && last.kind === k && last.next === p && (k === "read" || (p.table && last.table === p.table))) { last.to = p.el; last.ids.push(...hit); }
    else segments.push({ kind: k, from: p.el, to: p.el, table: p.table, ids: hit });
    segments.at(-1).next = parts[parts.indexOf(p) + 1];
  }
  requestAnimationFrame(place);
}

// --- 여백과 길 ---

/** 글의 높이를 재서 여백의 말과 왼쪽의 길을 제자리에 둔다. */
export function place() {
  const run = app.run;
  if (!run?.doc || $("work").hidden || !$("margin")) return;
  const paper = $("paper").getBoundingClientRect();
  const boxes = segments.map((g) => {
    const a = g.from.getBoundingClientRect(), z = g.to.getBoundingClientRect();
    return { ...g, top: a.top - paper.top, height: z.bottom - a.top };
  });
  let free = -99;
  $("margin").replaceChildren(...boxes.flatMap((g) => {
    const bar = h("i", { class: `mk ${g.kind}` });
    bar.style.top = `${g.top + 3}px`;
    bar.style.height = `${Math.max(8, g.height - 6)}px`;
    if (g.top < free) return [bar];
    free = g.top + 22;
    const tag = h("span", { class: `tag ${g.kind}` }, KINDS[g.kind]);
    tag.style.top = `${g.top + Math.min(3, Math.max(0, (g.height - 24) / 2))}px`;
    return [bar, tag];
  }));
  drawMap(boxes);
}

const TRUNK = 15, NODE = 33, LINES = 47;
const SHAPES = {
  doubt: () => s("path", { d: "M0-6.5 6.5 5H-6.5Z" }),
  fix: () => s("circle", { r: 5 }), keep: () => s("circle", { r: 4.2 }), recalc: () => s("path", { d: "M0-6 6 0 0 6-6 0Z" }), ask: () => s("circle", { r: 4.2 }), todo: () => s("path", { d: "M0-6 6 0 0 6-6 0Z" }),
  source: () => s("rect", { x: -4.5, y: -4.5, width: 9, height: 9 }), memo: () => s("rect", { x: -4.5, y: -3, width: 9, height: 6 }), found: () => s("circle", { r: 3 }), read: () => s("path", { d: "M-4 0H4" }),
};
const shape = (kind) => s("svg", { class: `shape ${kind}`, viewBox: "-8 -8 16 16", "aria-hidden": "true" }, SHAPES[kind]());

function drawMap(boxes) {
  drawCounts(); // 범례의 줄 수에 따라 길의 높이가 달라지므로 먼저 적는다
  const map = $("map-view"), H = map.clientHeight, W = map.clientWidth;
  if (!H || !W) return;
  const desk = $("desk"), scale = H / desk.scrollHeight;
  const y = (px) => px * scale;
  const paperTop = $("paper").getBoundingClientRect().top - desk.getBoundingClientRect().top + desk.scrollTop;
  const kindOf = new Map(segments.flatMap((g) => g.ids.map((i) => [i, g.kind])));

  // 줄여 그린 원고. 실제 문단의 자리와 길이를 따른다
  const lines = [], base = $("paper").getBoundingClientRect().top, right = W - 12 - LINES;
  for (const p of parts) {
    const r = p.el.getBoundingClientRect(), top = y(paperTop + r.top - base), tall = y(r.height);
    const k = p.ids.map((i) => kindOf.get(i)).find(Boolean);
    const cls = `ln ${p.kind}${k ? ` ${k}` : ""}`;
    if (p.kind === "row") {
      const w = right / p.cells;
      for (let c = 0; c < p.cells; c++) lines.push(s("rect", { class: cls, x: LINES + c * w, y: top + 1, width: Math.max(2, w - 2), height: Math.max(1.5, tall - 2) }));
      continue;
    }
    const text = p.ids.length ? blocks.get(p.ids[0]).block.text.length : 0;
    const n = p.kind === "heading" ? 1 : Math.max(1, Math.min(Math.round(tall / 5), 9));
    for (let i = 0; i < n; i++) lines.push(s("rect", { class: cls, x: LINES, y: top + (tall / n) * (i + 0.5) - 1, width: p.kind === "heading" ? Math.min(right, 12 + text * 2.2) : i === n - 1 && n > 1 ? right * 0.6 : right, height: 2 }));
  }

  // 고른 의견에서 나온 선이 닿은 자리마다 갈라진다
  const stops = boxes.filter((g) => g.kind !== "read").map((g) => ({ ...g, y: y(paperTop + g.top + g.height / 2) }));
  for (let i = 1; i < stops.length; i++) stops[i].y = Math.max(stops[i].y, stops[i - 1].y + 15);
  for (let i = stops.length - 1, max = H - 9; i >= 0; i--, max -= 15) stops[i].y = Math.min(stops[i].y, max);
  const row = $("opinions").querySelector('[aria-current="true"] .num')?.getBoundingClientRect();
  const start = row ? Math.min(H - 6, Math.max(6, row.top + row.height / 2 - map.getBoundingClientRect().top)) : 6;
  const paths = [];
  if (stops.length) {
    const top = Math.min(start, stops[0].y + 6), bottom = Math.max(start, stops.at(-1).y - 6);
    paths.push(`M0 ${start}H${TRUNK}`, `M${TRUNK} ${start}V${top}`, `M${TRUNK} ${start}V${bottom}`);
    for (const g of stops) {
      const d = g.y - start;
      paths.push(Math.abs(d) < 6 ? `M${TRUNK} ${start}L${NODE} ${g.y}` : `M${TRUNK} ${g.y - Math.sign(d) * 6}Q${TRUNK} ${g.y} ${TRUNK + 6} ${g.y}H${NODE}`);
    }
  }
  const key = `${app.run.picked}:${picked()?.version ?? ""}:${run_state()}`, fresh = key !== threadKey && stops.length > 0 && !still.matches;
  if (stops.length) threadKey = key;
  const view = s("rect", { class: "view", x: LINES - 6, y: y(desk.scrollTop), width: right + 12, height: Math.max(10, y(desk.clientHeight)), rx: 3 });
  const svg = s("svg", { width: W, height: H, "aria-hidden": "true" }, view, s("g", {}, lines), s("g", { class: `thread${fresh ? " fresh" : ""}` }, paths.map((d) => s("path", { d, pathLength: 1 }))));
  const reach = (a, b) => Math.max(0, Math.min(14, (a && b ? Math.abs(a.y - b.y) : 99) / 2 - 8));  // 위아래 이웃과 겹치지 않는 데까지 누르는 자리를 넓힌다
  const buttons = stops.map((g, i) => {
    const where = blocks.get(g.ids[0]).block, name = `${KINDS[g.kind]}: ${placeName(where)}${g.ids.length > 1 ? ` 등 ${g.ids.length}칸` : ""}`;
    const b = h("button", { type: "button", class: "stop", title: name, "aria-label": `${name}. 원고에서 보기`, "data-key": `stop-${g.ids[0]}`, onclick: () => jump(g.ids[0]) }, shape(g.kind));
    b.style.top = `${g.y - 8}px`;
    b.style.left = `${NODE - 12}px`;
    b.style.setProperty("--up", `${reach(stops[i - 1], g)}px`);
    b.style.setProperty("--down", `${reach(g, stops[i + 1])}px`);
    return b;
  });
  const focus = map.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  map.replaceChildren(svg, ...buttons);
  if (focus) map.querySelector(`[data-key="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true });
}

const run_state = () => (app.run.sheet ? "sheet" : working(app.run.picked) ? "live" : "done");

function placeName(b) {
  const all = app.run.doc.blocks, i = all.indexOf(b);
  for (let k = i; k >= 0; k--) if ((b.table && all[k].kind === "caption") || all[k].kind === "heading") return [all[k].number, all[k].text].filter(Boolean).join(" ");
  return "원고 처음";
}

/** 길 아래에 모양의 뜻과 수를 함께 적는다. */
function drawCounts() {
  const run = app.run, r = working(run.picked) || run.sheet ? null : picked(), n = {};
  if (r) {
    n.doubt = r.doubts.filter((d) => d.block).length;
    if (run.skipped[r.id] === undefined) n.fix = r.edits.length;
    n[r.status === "ask" ? "ask" : "keep"] = r.spots.filter((x) => x.answer === "keep").length;
    n.recalc = r.spots.filter((x) => x.answer === "recalc").length;
    n.source = segments.filter((g) => g.kind === "source").length;
  } else for (const g of segments) n[g.kind] = (n[g.kind] ?? 0) + g.ids.length;
  if (!r && run.sheet) delete n.read;
  $("map-counts").replaceChildren(...RANK.filter((k) => n[k]).map((k) => h("li", {}, shape(k), h("span", {}, KINDS[k]), h("b", {}, String(n[k])))));
}

export function jump(id, flash = true) {
  const el = blocks.get(id)?.el;
  if (!el) return;
  document.body.dataset.view = "paper"; // 좁은 화면에서는 원고로 옮겨 간다
  const desk = $("desk"), box = el.getBoundingClientRect(), top = box.top - desk.getBoundingClientRect().top + desk.scrollTop;
  if (desk.scrollHeight > desk.clientHeight + 4 && getComputedStyle(desk).overflowY !== "visible") desk.scrollTo({ top: top - desk.clientHeight / 2 + box.height / 2, behavior: still.matches ? "auto" : "smooth" });
  else el.scrollIntoView({ block: "center" });
  if (!flash) return;
  const target = el.closest("td") ?? el;
  target.classList.remove("flash");
  void target.offsetWidth;
  target.classList.add("flash");
}

function excerpt(text, start, end, edits, opinions) {
  const out = [];
  let at = start;
  const here = edits.filter((e) => e.start >= start && e.end <= end);
  for (const [i, e] of here.entries()) {
    out.push(text.slice(at, e.start));
    at = e.end;
    if (e.op) {
      opinions.add(e.op);
      const equal = e.old.startsWith("=") && e.new.startsWith("=");
      if (equal) out.push("=");
      const pair = equal ? { ...e, old: e.old.slice(1), new: e.new.slice(1) } : e;
      const edit = h("span", { class: "related-edit" }, relatedText(pair));
      if (numericPair(e)) at = unitEnd(text, e, here[i + 1]?.start ?? end);
      out.push(at > e.end ? withUnit(edit, text.slice(e.end, at)) : edit);
    } else out.push(e.new);
  }
  out.push(text.slice(at, end));
  return out;
}

/** 출처의 위치와 본문은 같은 원고 좌표에서 읽고, 꼬리표는 한 번만 붙인다. */
export function reference(x, edits) {
  const block = blocks.get(x.block)?.block, opinions = new Set();
  const render = (b) => {
    const list = edits.get(b.id);
    if (!list) return null;
    const changes = distinctEdits(list.toSorted((a, b) => b.on - a.on));
    return excerpt(b.text, 0, b.text.length, changes, opinions);
  };
  // 그대로 둔 발췌는 그 자리 자체가 바뀌지 않았다면 기존 강조와 길이를 지킨다.
  if (x.answer === "keep" && block && !block.table && block.kind !== "caption" && block.kind !== "heading") {
    const changes = edits.get(x.block) ?? [];
    if (!changes.some((e) => overlap(e, x))) {
      return { label: x.where, ...around(x, h("b", {}, x.text), [], changes) };
    }
  }
  const content = block && render(block);
  let label = x.where, combined = false;
  const title = block?.table ? blocks.get(app.run.doc.captions[block.table])?.block : block;
  if (title && (title.kind === "caption" || title.kind === "heading")) {
    const shown = title === block ? content : render(title);
    if (shown) {
      const at = x.where.indexOf(title.text.trim());
      if (at >= 0) {
        label = [x.where.slice(0, at), shown, x.where.slice(at + title.text.trim().length)];
        combined = title === block;
      }
    }
  }
  return { label, content, combined, opinions: [...opinions] };
}

/** 같은 발췌 안에 들어오는 다른 의견의 고침만 옅게 덧댄다. 문단 전체는 원고에서 본다. */
export function around(x, shown, own = [], other = []) {
  const text = blocks.get(x.block)?.block.text ?? "";
  const near = distinctEdits([x, ...own.filter((e) => e.block === x.block), ...other.toSorted((a, b) => a.start - b.start)]).filter((e) => e !== x);
  const size = 16;
  const from = Math.max(0, near.reduce((at, e) => e.start < at && at < e.end ? e.start : at, x.start - size));
  const to = near.reduce((at, e) => e.start < at && at < e.end ? e.end : at, x.end + size);
  const opinions = new Set();
  const part = (start, end, edits) => excerpt(text, start, end, edits, opinions);
  const isBefore = (e) => e.start < x.start || (e.start === x.start && e.end === x.start);
  const content = [from ? "…" : "", part(from, x.start, near.filter(isBefore)), shown, part(x.end, to, near.filter((e) => !isBefore(e))), to < text.length ? "…" : ""];
  return { content, opinions: [...opinions] };
}

export const inTable = (id) => Boolean(blocks.get(id)?.block.table);

let waiting = false;
$("desk").addEventListener("scroll", () => {
  if (waiting) return;
  waiting = true;
  requestAnimationFrame(() => {
    waiting = false;
    const v = $("map-view").querySelector(".view"), desk = $("desk");
    v?.setAttribute("y", (desk.scrollTop / desk.scrollHeight) * $("map-view").clientHeight);
  });
}, { passive: true });
$("map-view").addEventListener("click", (e) => {
  if (e.target.closest("button")) return;
  const box = $("map-view").getBoundingClientRect(), desk = $("desk");
  desk.scrollTo({ top: ((e.clientY - box.top) / box.height) * desk.scrollHeight - desk.clientHeight / 2, behavior: still.matches ? "auto" : "smooth" });
});
$("opinions").addEventListener("scroll", () => requestAnimationFrame(place), { passive: true });
$("opinions-panel").addEventListener("scroll", () => requestAnimationFrame(place), { passive: true });
new ResizeObserver(() => requestAnimationFrame(place)).observe($("desk"));
document.fonts.ready.then(() => requestAnimationFrame(place));

export { shape };
