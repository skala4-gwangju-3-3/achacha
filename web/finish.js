// 마무리: 의견마다 어떻게 되었는지 보고, 승인한 것만 파일로 만들고, 남은 일을 가져간다.
import { $, app, ask, copyButton, glue, h, talk, icon } from "./common.js";
import { jump, shape } from "./paper.js";
import { no, requests, result, undecided } from "./state.js";
import { draw, pick } from "./work.js";

const FATE = {
  fix: ["undecided", "아직 정하지 않음"], already: ["undecided", "확인하지 않음"], ask: ["ask", "교수님께 여쭤볼 것"], student: ["todo", "직접 할 일"], unsolved: ["unsolved", "풀지 못함"],
};

export function openFinish() {
  $("work").hidden = true;
  $("finish").hidden = false;
  document.body.dataset.view = "finish";
  $("to-finish").textContent = "원고로 돌아가기";
  $("to-finish").className = "btn line";
  draw();
  scrollTo(0, 0);
  $("finish-title").focus();
}

export function leaveFinish(id = null) {
  $("finish").hidden = true;
  $("work").hidden = false;
  document.body.dataset.view = "detail";
  $("to-finish").textContent = "마무리";
  if (id) pick(id);
  else draw();
}

function fate(o) {
  const run = app.run, r = result(o.id);
  if (run.approved[o.id] !== undefined) return ["yes", r.status === "fix" ? `${r.edits.length}곳 고침${r.doubts.length ? `, 지적 ${r.doubts.length}개` : ""}` : "이미 반영됨"];
  if (run.skipped[o.id] !== undefined) return ["skip", "반영하지 않음"];
  return FATE[r.status];
}

/** 의견 하나가 원고의 처음부터 끝까지 어디에 닿았는지 한 줄로 보인다. */
function reach(o) {
  const run = app.run, r = result(o.id), all = run.doc.blocks, at = new Map(all.map((b, i) => [b.id, i]));
  const marks = new Map();
  const add = (b, k) => at.has(b) && !marks.has(b) && marks.set(b, k);
  if (run.skipped[o.id] === undefined) r.edits.forEach((e) => add(e.block, "fix"));
  r.spots.forEach((x) => x.answer !== "fix" && add(x.block, r.status === "ask" ? "ask" : x.answer));
  r.quotes.forEach((q) => add(q.block, "source"));
  r.todos.forEach((t) => t.places.forEach((p) => add(p.block, "todo")));
  const line = h("span", { class: "reach", role: "img", "aria-label": `원고에서 ${marks.size}곳에 닿았습니다` });
  // 가까워서 겹치면 고친 곳을 남긴다
  const spots = [...marks].map(([b, k]) => [(at.get(b) / Math.max(1, all.length - 1)) * 100, k]).sort((x, y) => (y[1] === "fix") - (x[1] === "fix") || x[0] - y[0]), put = [];
  for (const [x, k] of spots) {
    if (put.some((p) => Math.abs(p - x) < 3.5)) continue;
    put.push(x);
    const m = shape(k);
    m.style.left = `${x}%`;
    line.append(m);
  }
  return line;
}

export function drawFinish() {
  const run = app.run;
  if ($("finish").hidden) return;
  $("to-finish").disabled = false;
  $("to-finish").className = "btn line";
  const all = requests(), yes = all.filter((o) => run.approved[o.id] !== undefined), wait = undecided();
  $("finish-title").textContent = run.made ? "파일을 만들었습니다" : yes.length ? `의견 ${all.length}개 가운데 ${yes.length}개를 반영합니다` : "아직 반영할 것이 없습니다";
  $("finish-lead").textContent = run.made ? (wait.length ? `정하지 않은 의견 ${wait.length}개는 수정대조표에 남은 일로 적었습니다.` : "모든 의견을 수정대조표에 적었습니다.") : wait.length ? `아직 정하지 않은 의견이 ${wait.length}개 있습니다. 이대로 만들면 남은 일로 적습니다.` : "승인하지 않은 의견도 빠뜨리지 않고 수정대조표에 적습니다.";
  $("finish-rows").replaceChildren(...all.map((o) => {
    const [cls, text] = fate(o);
    const why = cls === "unsolved" ? h("small", { class: "fate-why" }, glue(result(o.id).unsolved_reason)) : null;
    return h("li", {}, h("button", { type: "button", class: "fate", "data-key": `fate-${o.id}`, onclick: () => leaveFinish(o.id) }, h("span", { class: "num" }, no(o.id)), h("span", { class: "fate-text" }, glue(o.display_text ?? o.text), why), reach(o), h("span", { class: `fate-now ${cls}` }, cls === "yes" ? icon("check") : cls === "skip" ? icon("x") : null, h("span", {}, text))));
  }));

  const asks = new Map(); // 함께 푼 의견은 질문이 하나이므로 한 번만 적는다
  for (const o of all) if (result(o.id).status === "ask" && result(o.id).question) asks.set(result(o.id).question, [...(asks.get(result(o.id).question) ?? []), o.id]);
  const todos = all.flatMap((o) => {
    const r = result(o.id), out = r.todos.map((t) => [o, t.text]);
    if (r.status === "unsolved" && !out.length) out.push([o, `직접 확인하기: ${o.text}`]);
    if (wait.includes(o)) out.push([o, r.status === "fix" ? "고칠 내용을 보고 승인할지 정하기" : "이미 반영됐는지 확인하기"]);
    if (run.skipped[o.id] !== undefined) return [[o, `반영하지 않기로 함: ${o.text}`]];
    return out;
  });
  const plain = (list) => list.map(([o, t]) => `${no(o.id)}번. ${t}`).join("\n");
  $("finish-asks").replaceChildren(h("h2", {}, "교수님께 여쭤볼 것"), ...(asks.size ? [h("ul", {}, [...asks].map(([question, ids]) => h("li", {}, h("span", { class: "nums" }, ids.map((i) => h("span", { class: "num" }, no(i)))), h("p", {}, question)))), copyButton("여쭤볼 것 복사", () => [...asks.keys()].join("\n\n"), { "data-key": "copy-asks" })] : [h("p", { class: "none" }, "여쭤볼 것이 없습니다.")]));
  $("finish-todos").replaceChildren(h("h2", {}, "남은 일"), ...(todos.length ? [h("ul", {}, todos.map(([o, t]) => h("li", {}, h("span", { class: "num" }, no(o.id)), h("p", {}, t)))), copyButton("남은 일 복사", () => plain(todos), { "data-key": "copy-todos" })] : [h("p", { class: "none" }, "남은 일이 없습니다.")]));
  const kind = run.opinions.filter((o) => !o.is_request);
  $("finish-praise").replaceChildren(...(kind.length ? [h("b", {}, "고칠 것이 없는 말씀"), ...kind.map((o) => h("span", {}, `「${o.text}」`, o.ignored_reason ? [" ", o.ignored_reason] : null))] : []));
  drawFiles(yes.length);
}

$("help-legend").replaceChildren(...[["fix", "고침"], ["keep", "그대로"], ["ask", "여쭐 곳"], ["todo", "할 일"], ["source", "근거"]].map(([k, name]) => h("li", {}, shape(k), name)));

function drawFiles(count) {
  const run = app.run, made = run.made, base = `/api/runs/${run.id}/files`;
  const file = (to, name, note, extra = "") => h("a", { class: `file ${extra}`, ...(app.config.public ? held(run, to) : { href: `${base}/${to}`, download: "" }), "data-key": `file-${to}` }, icon("down"), h("span", {}, h("b", {}, name), note ? h("small", {}, note) : null));
  const make = h("button", { type: "button", class: "btn main", "data-key": "make", disabled: run.busy || run.making, onclick: finalize }, run.making ? "승인한 것을 다시 검사하고 만드는 중" : count ? "승인한 것만 워드 파일로 만들기" : "남은 일만 적은 파일 만들기");
  const unread = run.doc.unread.length ? h("p", { class: "hint" }, `읽지 못한 ${run.doc.unread.map((x) => `${x.kind} ${x.count}개`).join(", ")}는 직접 확인해 주세요.`) : null;
  const failure = run.finishError;
  $("finish-files").replaceChildren(...[
    failure ? h("div", { class: "alert", role: "alert" }, icon("warn"), h("div", {}, h("p", {}, failure.message),
      (failure.opinions ?? []).filter((id) => result(id)).map((id) => h("button", { type: "button", class: "where", "data-key": `finish-retry-${id}`, onclick: () => leaveFinish(id) }, `${no(id)}번 의견 보기`)),
      failure.block ? h("button", { type: "button", class: "where", "data-key": "finish-problem-place", onclick: () => {
        leaveFinish();
        requestAnimationFrame(() => jump(failure.block));
      } }, "막힌 자리 보기") : null)) : null,
    ...(made ? [file("revised", "수정본", `변경 내용 추적 ${made.edits}곳, 새로 단 메모 ${made.notes}개`), file("report", "수정대조표"), unread]
      : [make, h("p", { class: "hint" }, "만들기 전에 승인한 것을 처음부터 다시 검사합니다."), unread]),
    h("div", { class: "later" }, h("h2", {}, "나중에 이어서 하기"), h("p", { class: "hint" }, "원고가 들어 있으니 남에게 보내지 마세요. 승인은 다시 눌러야 합니다."), run.busy ? null : file("resume", "이어하기 파일", null, "small")),
    talk(count || made ? "good" : "pointing", made ? "올린 원고는 그대로예요. 받은 뒤 워드에서 한 번 더 읽어 보세요." : count ? "승인한 것만 원고에 넣고, 나머지는 수정대조표에 적을게요." : "아직 승인한 것이 없어요. 지금 만들면 남은 일만 적을게요."),
  ].filter(Boolean));
}

/** 공개 서버에서는 받아 둔 파일을 이 창에서 내려 준다. */
function held(run, to) {
  const data = to === "resume" ? run.state : run.made.files[to];
  run.urls ??= {};
  if (run.urls[to]?.data !== data) {
    if (run.urls[to]) URL.revokeObjectURL(run.urls[to].href);
    run.urls[to] = { data, href: URL.createObjectURL(new Blob([Uint8Array.from(atob(data), (c) => c.charCodeAt(0))])) };
  }
  const name = { revised: "수정본.docx", report: "수정대조표.docx", resume: "이어하기.doejipi" }[to];
  return { href: run.urls[to].href, download: `${run.doc.name.replace(/\.docx$/i, "")}_${name}` };
}

async function finalize() {
  const run = app.run;
  Object.assign(run, { making: true, finishError: null });
  draw();
  try {
    run.made = await ask(run, "finalize", { approved: run.approved });
  } catch (e) {
    run.finishError = e;
  }
  run.making = false;
  if (app.run !== run) return;
  draw();
  const files = $("finish-files");
  const next = run.made ? files.querySelector('[data-key="file-revised"]') : files.querySelector('[data-key^="finish-retry-"], [data-key="finish-problem-place"]') ?? files.querySelector('[data-key="make"]');
  next?.focus();
}
