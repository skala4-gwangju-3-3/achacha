// 다시 계산한 값을 채우는 표. 채우는 대로 원고에 미리 보인다.
import { $, api, app, ask, h, icon } from "./common.js";
import { drawPaper, inTable, jump } from "./paper.js";
import { result } from "./state.js";
import { draw, send } from "./work.js";

let bulk = []; // 묶음마다 「모두 그대로」 단추를 새로 적는 일
let lines = new Map(); // 줄 번호 → { el, input, keep, why }

const asked = (sheet) => sheet.rows.filter((r) => !r.derived);
const empty = (sheet, r) => sheet.values[r.id] !== null && !sheet.values[r.id]?.trim();

export async function openSheet(id) {
  const run = app.run;
  try {
    const { rows } = await (app.config.public ? ask(run, "sheet", { opinion: id }) : api(`runs/${run.id}/sheet?opinion=${encodeURIComponent(id)}`));
    if (app.run !== run) return;
    run.sheet = { id, rows, values: run.replay ? { ...run.script[id].values } : { ...Object.fromEntries(rows.filter((r) => r.given && !r.derived).map((r) => [r.id, r.given])), ...run.typed[id] }, at: null, fixed: run.replay, wrong: {}, error: null };
    run.compose = null;
    build();
    draw();
    const first = asked(run.sheet).find((r) => empty(run.sheet, r)) ?? run.sheet.rows[0];
    (run.sheet.fixed ? $("sheet-title") : lines.get(first.id).input).focus();
  } catch (e) {
    run.error = e.message;
    draw();
  }
}

export function closeSheet() {
  const run = app.run;
  if (!run.sheet) return;
  if (!run.sheet.fixed) run.typed[run.sheet.id] = run.sheet.values;
  run.sheet = null;
}

export function drawSheet() {
  const on = Boolean(app.run.sheet);
  $("value-sheet").hidden = !on;
  $("detail-body").hidden = on;
  if (!on) lines.size && ($("value-sheet").replaceChildren(), lines.clear());
}

function build() {
  const sheet = app.run.sheet, groups = new Map();
  lines = new Map();
  bulk = [];
  for (const r of sheet.rows) {
    const name = r.again ? "함께 바뀌는지 봐 주실 값" : r.group || "분석한 인원";
    groups.set(name, [...(groups.get(name) ?? []), r]);
  }
  const body = [...groups].map(([name, rows]) => h("section", { class: "vs-group", "aria-label": name }, h("div", { class: "vs-title" }, rows[0].is_count ? null : h("h3", {}, name), sameAll(name, rows)), rows[0].again ? h("p", { class: "hint" }, "이 값도 함께 바뀌는지 봐 주세요. 상관없는 값이면 「그대로」를 고릅니다.") : null, h("ul", {}, rows.map(line))));
  const form = h("form", { class: "vs", novalidate: true },
    h("header", {}, h("h2", { id: "sheet-title", tabIndex: -1 }, "다시 계산한 값 넣기"),
      h("p", {}, sheet.fixed ? "예시에서는 준비한 답으로 보여 드립니다. 고칠 수 없습니다." : "바뀌지 않은 값은 「그대로」를 고르세요. 엑셀에서 여러 칸을 복사해 한 칸에 붙여 넣으면 아래로 이어서 채웁니다."),
      h("div", { class: "vs-line vs-head", "aria-hidden": "true" }, h("span", {}, "값"), h("span", {}, "지금"), h("span", {}, "새 값"))),
    h("div", { class: "vs-body" }, body),
    h("footer", {}, h("p", { id: "vs-left", role: "status" }), h("div", { class: "act-row" }, h("button", { type: "submit", class: "btn main" }, "새 값을 원고에 넣기"), h("button", { type: "button", class: "btn quiet", onclick: () => { closeSheet(); draw(); $("detail-act").querySelector('[data-key="sheet"]')?.focus(); } }, "닫기"))));
  form.addEventListener("submit", submit);
  form.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.target.tagName !== "INPUT" || e.isComposing) return;
    e.preventDefault(); // 엔터는 다음 칸으로. 다 채웠을 때만 넣기 단추로 간다
    const all = asked(sheet), next = all.slice(all.findIndex((r) => r.id === e.target.dataset.row) + 1).find((r) => empty(sheet, r)) ?? all.find((r) => empty(sheet, r));
    (next ? lines.get(next.id).input : form.querySelector("[type=submit]")).focus();
  });
  $("value-sheet").replaceChildren(form);
  refresh();
}

/** 상관없는 표는 한 번에 넘긴다. 이미 적은 값은 건드리지 않는다. */
function sameAll(name, rows) {
  const sheet = app.run.sheet, mine = rows.filter((r) => !r.derived);
  if (sheet.fixed || mine.length < 2) return null;
  const b = h("button", { type: "button", class: "btn keep", onclick: () => {
    const undo = mine.every((r) => sheet.values[r.id] === null);
    for (const r of mine) if (undo || empty(sheet, r)) {
      sheet.values[r.id] = undo ? "" : null;
      clean(r.id);
    }
    refresh();
  } }, icon("check"), h("span", {}));
  bulk.push(() => {
    const same = mine.every((r) => sheet.values[r.id] === null), some = mine.some((r) => !empty(sheet, r));
    b.lastChild.textContent = same || !some ? `${name.startsWith("표") || name.startsWith("<표") ? "이 표는" : "여기는"} 모두 그대로` : "남은 칸은 그대로";
    b.setAttribute("aria-label", `${name}, ${b.lastChild.textContent}`);
    b.setAttribute("aria-pressed", String(same));
    b.disabled = !same && !mine.some((r) => empty(sheet, r));
  });
  return b;
}

function line(r) {
  const sheet = app.run.sheet, table = inTable(r.spots[0].block);
  const names = table && !r.is_count ? r.label.split(", ").slice(-2) : [r.label];
  const label = h("span", { class: "vs-name", id: `n-${r.id}` }, r.is_count || !table ? h("b", {}, r.label) : [h("b", {}, names[0]), names[1] ? h("small", {}, names[1]) : null], r.spots.length > 1 ? h("small", { class: "many" }, `${r.spots.length}곳이 함께 바뀝니다`) : null, r.given && !r.derived ? h("small", { class: "many given" }, "앞에서 넣은 값") : null);
  const old = h("span", { class: "vs-old" }, h("span", { class: "sr" }, "지금 값 "), r.old, r.unit ? h("small", {}, r.unit) : null);
  const see = () => {
    if (sheet.at === r.id) return;
    sheet.at = r.id;
    drawPaper();
    jump(r.spots[0].block, false);
    document.body.dataset.view = "detail";
  };
  if (r.derived) {
    const el = h("li", { class: "vs-line derived" }, label, old, h("span", { class: "vs-auto" }, icon("calc"), "인원에서 코드가 계산합니다"));
    return el;
  }
  const input = h("input", { type: "text", inputMode: "decimal", autocomplete: "off", spellcheck: false, "data-row": r.id, "aria-labelledby": `n-${r.id}`, "aria-describedby": `w-${r.id}`, readOnly: sheet.fixed, onfocus: see });
  const keep = h("button", { type: "button", class: "btn keep", disabled: sheet.fixed, "aria-label": `${r.label} 그대로`, onfocus: see, onclick: () => {
    sheet.values[r.id] = sheet.values[r.id] === null ? "" : null;
    clean(r.id);
    refresh();
    if (sheet.values[r.id] === "") input.focus();
  } }, icon("check"), "그대로");
  const why = h("p", { class: "vs-why", id: `w-${r.id}` });
  input.addEventListener("input", () => { sheet.values[r.id] = input.value; clean(r.id); refresh(r.id); });
  input.addEventListener("paste", (e) => paste(e, r));
  const el = h("li", { class: "vs-line" }, label, old, h("span", { class: "vs-new" }, input, r.unit ? h("small", {}, r.unit) : null), keep, why);
  lines.set(r.id, { el, input, keep, why });
  return el;
}

const clean = (id) => {
  delete app.run.sheet.wrong[id];
  app.run.sheet.error = null;
};

/** 표에서 복사한 여러 칸을 이 줄부터 차례로 채운다. 칸을 건너뛰지 않도록 빈칸은 빈칸으로 둔다. */
function paste(e, r) {
  const sheet = app.run.sheet, text = e.clipboardData.getData("text").replace(/\r/g, "").replace(/\n+$/, "");
  if (sheet.fixed || !/[\t\n]/.test(text)) return;
  e.preventDefault();
  const cells = text.split(/[\t\n]/).map((x) => x.trim()), all = asked(sheet), rows = all.slice(all.indexOf(r));
  rows.slice(0, cells.length).forEach((x, i) => { sheet.values[x.id] = cells[i]; delete sheet.wrong[x.id]; });
  sheet.error = null;
  const n = Math.min(rows.length, cells.length);
  refresh();
  $("vs-left").prepend(cells.length > n ? `붙여 넣은 ${cells.length}칸 가운데 ${n}칸을 넣었습니다. 남은 ${cells.length - n}칸은 들어갈 줄이 없습니다. ` : `${n}칸을 채웠습니다. 줄이 맞는지 봐 주세요. `);
  lines.get((rows[n] ?? rows[n - 1]).id).input.focus();
}

function refresh(typing = null) {
  const sheet = app.run.sheet, left = asked(sheet).filter((r) => empty(sheet, r)).length, wrong = Object.keys(sheet.wrong).length;
  for (const [id, l] of lines) {
    const v = sheet.values[id], same = v === null, bad = sheet.wrong[id];
    if (id !== typing) l.input.value = same ? "" : v ?? "";
    l.input.placeholder = same ? sheet.rows.find((r) => r.id === id).old : "";
    l.keep.setAttribute("aria-pressed", String(same));
    l.input.toggleAttribute("aria-invalid", Boolean(bad));
    l.why.textContent = bad ?? "";
    const given = l.el.querySelector(".given");
    if (given) given.hidden = v !== sheet.rows.find((r) => r.id === id).given; // 고쳐 쓰면 앞에서 넣은 값이 아니다
    l.el.className = `vs-line${bad ? " bad" : same ? " same" : v?.trim() ? " filled" : ""}`;
  }
  bulk.forEach((f) => f());
  const note = $("vs-left");
  note.classList.toggle("bad", Boolean(sheet.error || wrong));
  note.textContent = sheet.error ?? (wrong ? `고쳐야 할 칸이 ${wrong}개 있습니다.` : left ? `${asked(sheet).length}칸 가운데 ${left}칸이 남았습니다.` : "모두 채웠습니다. 넣기 전에 원고에서 한 번 더 보세요.");
  drawPaper();
}

async function submit(e) {
  e.preventDefault();
  const run = app.run, sheet = run.sheet, blank = asked(sheet).filter((r) => empty(sheet, r));
  if (blank.length) {
    for (const r of blank) sheet.wrong[r.id] = "새 값을 넣거나 「그대로」를 골라 주세요.";
    refresh();
    $("vs-left").textContent = `아직 ${blank.length}칸이 비어 있습니다.`;
    return lines.get(blank[0].id).input.focus();
  }
  const values = Object.fromEntries(asked(sheet).map((r) => [r.id, sheet.values[r.id]]));
  const go = e.target.querySelector("[type=submit]");
  go.disabled = true;
  try {
    const n = Object.values(values).filter((v) => v !== null).length;
    const was = result(sheet.id).recounted;
    await send("recount", { opinion: sheet.id, values }, { by: "student", text: `${was ? "다시 계산한 값을 고쳐" : "다시 계산한 값"} ${n}개를 넣었습니다.` });
    if (run.replay) run.used[sheet.id] = true;
    run.typed[sheet.id] = sheet.values;
    run.sheet = null;
    draw();
    $("opinions-title").focus({ preventScroll: true });
  } catch (err) {
    go.disabled = false;
    const known = Object.entries(err.rows ?? {}).filter(([id]) => lines.has(id));
    sheet.wrong = Object.fromEntries(known);
    sheet.error = known.length ? null : err.message;
    refresh();
    if (known.length) lines.get(asked(sheet).find((r) => sheet.wrong[r.id]).id).input.focus();
  }
}
