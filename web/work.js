// 작업 화면: 의견 목록, 원고, 고른 의견의 판단과 사람의 차례.
import { $, api, app, ask, carried, copyButton, glue, h, icon, lines, post, showStart, talk } from "./common.js";
import { around, buildPaper, drawPaper, inTable, jump, place, proposedEdits, reference } from "./paper.js";
import { activeSteps, decided, item, mates, leans, needed, needsOk, no, picked, requests, resting, result, undecided, working } from "./state.js";
import { MOST, lessons, openLessons, remember, showCount } from "./lessons.js";
import { closeSheet, drawSheet, openSheet } from "./sheet.js";
import { drawFinish, leaveFinish, openFinish } from "./finish.js";

const VERDICT = { fix: "이렇게 고칩니다", already: "이미 반영되어 있습니다", ask: "교수님께 여쭤봐야 합니다", student: "직접 하셔야 합니다", unsolved: "풀지 못했습니다" };
export const SHORT = { fix: "고칠 수 있음", already: "이미 반영됨", ask: "교수님께 여쭤보기", student: "직접 할 일", unsolved: "풀지 못함" };
const NOW = { received: "차례를 기다립니다", solving: "원고를 읽고 풀고 있습니다", reviewing: "답을 검토하고 있습니다" };
const DOING = { outline: "원고를 읽는 중", read: "원고를 읽는 중", find: "같은 말을 찾는 중", count: "수를 세는 중", calc: "계산하는 중", submit: "답을 검사받는 중" };
const WHO = { solver: "푸는 에이전트", reviewer: "검토하는 에이전트", professor: "교수님의 답", student: "내가 알려 준 것", returned: "내가 돌려보낸 까닭", moved: "이어진 의견" };
const FLAWS = { missed: "빠뜨린 자리가 있습니다", wrong_value: "값이 틀렸습니다", wrong_meaning: "뜻이 다른 값입니다", overreach: "고치지 말아야 할 자리입니다", wrong_decision: "판단이 다릅니다", unsupported: "근거가 없습니다" };
const ONLY_SCRIPT = "예시에는 넣을 답이 준비되어 있지 않습니다. 직접 올린 원고에서는 쓸 수 있습니다.", NO_RETURN = "돌려보내기는 직접 올린 원고에서 쓸 수 있습니다.";

const names = (ids) => ids.map((i) => `${no(i)}번`).join(", ");
const status = (text) => ($("bar-status").textContent = text);
const failureTitle = () => app.run.failureTitle ?? "처리하지 못했습니다";

// --- 시작과 끝 ---

export function openRun(id, sent = null) {
  app.run = { id, doc: null, script: {}, lessons: [], replay: false, opinions: [], items: {}, groups: [], links: [], order: [], picked: null, follow: true, busy: true, first: true, failed: null, error: null, approved: {}, skipped: {}, notice: {}, along: {}, drafts: {}, compose: null, copied: {}, sheet: null, typed: {}, used: {}, cause: null, lesson: null, made: null, after: 0, polling: false };
  if (sent) listen(app.run, sent);
  else follow(app.run);
}

const STEP = 100; // 예시의 한 걸음을 보이는 시간(ms)

/** 공개 서버의 일을 끝까지 듣는다. 끊기면 앞에서 받은 상태로 다시 할 수 있게 둔다. */
async function listen(run, sent) {
  let ended = false;
  try {
    for await (const got of sent) {
      run.state = got.state ?? run.state;
      ended = !got.busy;
      for (const e of got.events) {
        if (e.type === "step" && run.replay && !run.skipping) await new Promise((ok) => setTimeout(ok, STEP));
        if (app.run !== run) return;
        apply(e);
      }
    }
  } catch { /* 아래에서 끊긴 것으로 알린다 */ }
  if (app.run !== run) return;
  if (!ended && !run.doc) {
    app.run = null;
    $("form-error").textContent = "서버와 연결이 끊겼습니다. 처음부터 다시 시작해 주세요.";
    $("form-error").hidden = false;
    return;
  }
  if (!ended && run.state) apply({ type: "failed", message: "서버와 연결이 끊겨 마치지 못했습니다. 다시 해 주세요." });
  else if (!run.state && !run.failed) { // 마무리에 쓸 상태를 받지 못했다
    Object.assign(run, { busy: false, focus: true, failureTitle: "작업이 사라졌습니다", failed: `${ended ? run.error ?? "" : "서버와 연결이 끊겼습니다."} 처음부터 다시 시작해 주세요.`.trim() });
    document.body.dataset.view = "detail";
  }
  draw();
}

async function follow(run) {
  if (run.polling) return;
  run.polling = true;
  try {
    for (;;) {
      const got = await api(`runs/${run.id}/events?after=${run.after}`);
      if (app.run !== run) return;
      run.after = got.next;
      got.events.forEach(apply);
      if (!got.busy && !got.events.length) break; // 사람의 차례에는 새 일이 오지 않는다
    }
    run.busy = false;
  } catch (e) {
    if (app.run === run) run.error = e.message;
    run.busy = false;
  } finally {
    run.polling = false;
    if (app.run === run) draw();
  }
}

/** 답을 보내고 다시 푸는 일을 따라간다. 받지 않으면 이유를 던진다. */
export async function send(kind, body, said = null) {
  const run = app.run;
  let sent = null;
  run.busy = true; // 답을 기다리는 짧은 동안에도 다른 일을 시키지 않는다
  try {
    if (app.config.public) sent = await lines(`runs/now/${kind}`, carried(run, body));
    else await post(`runs/${run.id}/${kind}`, { ...body });
  } catch (e) {
    run.busy = false;
    throw e;
  }
  run.error = null;
  run.cause = { id: body.opinion, ...said };
  run.follow = true;
  run.lesson = null;
  run.skipping = false;
  const x = item(body.opinion);
  x.state = "solving";
  x.filled = kind === "recount"; // 값은 이미 넣었고, 에이전트는 글만 마무리한다
  x.steps.push({ said: said ?? { by: "student", text: "다시 풀어 달라고 했습니다." } });
  delete run.notice[body.opinion];
  draw();
  if (sent) listen(run, sent);
  else follow(run);
}

function apply(e) {
  const run = app.run;
  if (e.type === "document") {
    Object.assign(run, { doc: e.document, replay: e.replay, script: e.script ?? {}, lessons: e.lessons ?? [] });
    showStart(false);
    for (const id of ["work", "bar-file", "bar-actions", "views"]) $(id).hidden = false;
    document.body.dataset.view = "list";
    $("bar-file").textContent = e.document.name;
    buildPaper(e.document);
    drawUnread();
    showCount();
    $("opinions-title").focus();
    if (!history.state?.work) history.pushState({ work: true }, "");  // 뒤로 가기를 누르면 처음 화면으로 간다
  } else if (e.type === "opinions") {
    run.opinions = e.opinions;
    document.body.classList.toggle("long-numbers", e.opinions.some((o) => o.id.includes("-")));
    for (const o of requests()) run.items[o.id] = { state: "received", steps: [], result: null };
    run.picked = requests()[0]?.id ?? null;
  } else if (e.type === "state") {
    const x = item(e.opinion), from = run.cause && run.cause.id !== e.opinion ? run.cause.id : null;
    if (x.result && !working(e.opinion) && (e.state === "solving" || e.state === "reviewing")) x.steps.push({ said: { by: "moved", text: !from ? "다른 의견과 맞추려고 다시 풉니다." : x.result.tied.includes(from) ? `${no(from)}번과 함께 다시 풉니다.` : `${no(from)}번에서 바뀐 것을 받아 다시 풉니다.` } });
    x.state = e.state;
  } else if (e.type === "step") {
    item(e.opinion).steps.push(e.step);
    if (run.follow && run.picked === e.opinion && !run.held) {
      const c = e.step.calls.findLast((x) => x.blocks?.length);
      if (c) run.jump = c.blocks[["find", "count"].includes(c.tool) ? 0 : Math.floor(c.blocks.length / 2)];
    }
  } else if (e.type === "result") {
    take(e.result);
  } else if (e.type === "settled") {
    Object.assign(run, { groups: e.groups, links: e.links, order: e.order });
  } else if (e.type === "idle") {
    rest();
  } else if (e.type === "failed") {
    run.busy = false;
    if (Object.values(run.items).some((x) => x.result)) {
      run.error = e.message;
      for (const x of Object.values(run.items)) if (x.result) x.state = "settled";
      rest();
    } else {
      Object.assign(run, { failed: e.message, failureTitle: e.title, focus: true });
      document.body.dataset.view = "detail"; // 좁은 화면에서도 멈춘 까닭과 돌아가는 단추를 바로 보인다
    }
  }
  if (run.follow && run.busy) lead();
  schedule();
}

/** 새 답이 오면 옛 답을 보고 한 승인은 풀고, 왜 풀렸는지 남긴다. */
function take(r) {
  const run = app.run, x = item(r.id), had = decided(r.id), old = x.result;
  x.result = r;
  x.filled = false;
  if (!old || r.version <= old.version) return;
  run.made = null;
  if (!had) return;
  const was = run.approved[r.id] !== undefined ? "승인" : "반영하지 않기로 한 것";
  delete run.approved[r.id];
  delete run.skipped[r.id];
  delete run.along[r.id];
  const why = !run.cause ? "다른 의견과 맞추려고 다시 풀었습니다." : run.cause.id === r.id ? "답을 받아 다시 풀었습니다." : `${no(run.cause.id)}번에서 바뀐 것을 받아 이 의견도 다시 풀었습니다.`;
  run.notice[r.id] = `${why} 앞의 ${was}은 풀었으니 새 답을 보고 다시 정해 주세요.`;
  loosen([r.id], `${no(r.id)}번을 다시 풀어`);
}

/** 값을 빌려 준 의견의 승인이 풀리면 그 값을 쓴 의견의 승인도 풀고 까닭을 남긴다. */
function loosen(ids, why) {
  const run = app.run;
  for (const m of resting(ids)) {
    delete run.approved[m];
    delete run.along[m];
    run.notice[m] = `${why} 이 의견의 승인도 풀었습니다. 그 의견에서 고친 값을 쓰는 답이기 때문입니다.`;
  }
}

/** 사람의 차례가 되면 할 일이 있는 의견을 먼저 보인다. */
function rest() {
  const run = app.run, cause = run.cause;
  run.busy = false;
  if (run.follow) {
    const next = cause?.id ?? (run.first ? (undecided()[0] ?? requests()[0])?.id : null);
    if (next) run.picked = next;
    run.jump = firstPlace(run.picked);
    run.focus = true;
  }
  run.first = false;
  run.cause = null;
  if (cause?.by === "returned" && !run.error) suggest(cause);
}

async function suggest({ id, text }) {
  const run = app.run;
  try {
    const got = await ask(run, "lesson", { opinion: id, reason: text });
    if (app.run !== run || !got.text || lessons().includes(got.text)) return;
    run.lesson = { id, text: got.text };
    draw();
    if (run.picked === id) $("detail-body").scrollTop = 0;
  } catch { /* 기억할 말을 얻지 못해도 하던 일에는 영향이 없다 */ }
}

/** 보던 의견이 끝나면 아직 풀고 있는 의견으로 옮겨 간다. */
function lead() {
  const run = app.run;
  if (run.picked && working(run.picked) && item(run.picked).state !== "received") return;
  if (run.compose || run.sheet) return;
  const live = requests().filter((o) => ["solving", "reviewing"].includes(item(o.id).state));
  if (live.length) run.picked = live.sort((a, b) => item(b.id).steps.length - item(a.id).steps.length)[0].id;
}

const firstPlace = (id) => {
  const r = result(id);
  return r?.edits[0]?.block ?? r?.quotes[0]?.block ?? r?.spots[0]?.block ?? r?.todos[0]?.places[0]?.block ?? app.run.opinions.find((o) => o.id === id)?.block_id;
};

export function pick(id, { view = "detail", byUser = true } = {}) {
  const run = app.run;
  if (run.sheet && run.sheet.id !== id) closeSheet();
  if (run.compose?.id !== id) run.compose = null;
  run.picked = id;
  if (byUser) run.follow = false;
  document.body.dataset.view = view;
  $("detail-body").scrollTop = 0;
  draw();
  const to = working(id) ? null : firstPlace(id);
  if (to && view !== "list" && matchMedia("(min-width: 1024px)").matches) jump(to, false);
}

// --- 그리기 ---

let queued = false;
function schedule() {
  if (queued) return;
  queued = true;
  requestAnimationFrame(() => {
    queued = false;
    if (app.run) draw();
  });
}

export function draw() {
  const run = app.run;
  if (!run?.doc) return;
  const key = document.activeElement?.dataset?.key;
  drawBar();
  drawList();
  drawPaper();
  drawBody();
  drawAct();
  drawFinish();
  if (key && document.activeElement?.dataset?.key !== key) document.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus({ preventScroll: true }); // 다시 그려도 키보드 자리를 지킨다
  if (run.focus) {
    run.focus = false;
    if (!document.activeElement || document.activeElement === document.body || document.activeElement.id === "opinions-title") $("verdict")?.focus({ preventScroll: true });
  }
  if (run.jump) {
    const to = run.jump;
    run.jump = null;
    if (matchMedia("(min-width: 1024px)").matches) requestAnimationFrame(() => jump(to, false));
  }
}

function drawBar() {
  const run = app.run, all = requests(), left = undecided().length, live = all.filter((o) => working(o.id));
  const unsolved = all.filter((o) => result(o.id)?.status === "unsolved").length;
  const head = run.replay ? "예시: " : "";
  let text;
  if (run.failed) text = failureTitle();
  else if (run.error) text = run.error;
  else if (!all.length) text = `${head}피드백을 의견으로 나누는 중`;
  else if (run.busy) text = run.first ? `${run.replay ? "예시를 빠르게 재생하는 중: " : ""}의견 ${all.length}개 가운데 ${all.length - live.length}개를 마쳤습니다` : `${head}${live.length ? live.map((o) => `${no(o.id)}번`).join(", ") + " 의견을 다시 푸는 중" : "마무리하는 중"}`;
  else if (unsolved) text = `${head}의견 ${unsolved}개를 풀지 못했습니다. 카드에서 다시 풀어 주세요`;
  else if (run.made) text = `${head}파일을 만들었습니다`;
  else if (!left && waiting().length) text = `${head}이제 ${names(waiting().map((o) => o.id))}에 답을 넣어 이어 볼 수 있습니다`;
  else text = head + (left ? `승인할지 정할 의견이 ${left}개 있습니다` : "정할 것을 모두 정했습니다. 마무리에서 파일을 만드세요");
  if ($("bar-status").textContent !== text) status(text);
  $("skip").hidden = !run.replay || !run.busy || Boolean(run.failed || run.skipping);
  const ready = !run.busy && !run.failed && !left && all.length > 0;
  $("to-finish").disabled = run.busy || !all.length || Boolean(run.failed);
  $("to-finish").className = `btn ${ready ? "main" : "line"}`;
}

function stateLine(o) {
  const run = app.run, x = item(o.id), r = x.result, id = o.id;
  if (run.failed) return ["", null, "멈췄습니다"];
  if (x.state === "received") return ["wait", null, "차례를 기다리는 중"];
  if (x.state === "reviewing") return ["review", null, "검토를 받는 중"];
  if (x.state === "solving" && x.filled) return ["live", null, "새 값에 글을 맞추는 중"];
  if (x.state === "solving" && x.result && !run.cause) return ["live", null, "다른 의견과 맞추려고 다시 푸는 중"];
  if (x.state === "solving") return ["live", null, DOING[x.steps.at(-1)?.calls?.at(-1)?.tool] ?? "생각하는 중"];
  if (run.notice[id]) return ["warn", "warn", "승인이 풀렸습니다"];
  if (run.approved[id] !== undefined && run.along[id]) return ["yes", "check", `${no(run.along[id])}번과 함께 승인함`];
  if (run.approved[id] !== undefined) return ["yes", "check", r.status === "fix" ? `${r.edits.length}곳 승인함` : "확인함"];
  if (run.skipped[id] !== undefined) return ["", "x", "반영하지 않음"];
  if (r.status === "fix") return ["todo", null, `${r.edits.length}곳 고침, ${r.doubts.length ? `지적 ${r.doubts.length}개 남음` : "승인 전"}`];
  if (r.status === "student" && r.reanalysis) return ["hand", null, "다시 계산한 값이 필요함"];
  if (r.status === "ask" && run.replay && !blocked(id, "professor")) return ["hand", null, "답을 넣을 차례"];
  return [r.status === "unsolved" ? "warn" : "hand", r.status === "unsolved" ? "warn" : null, r.status === "already" ? "이미 반영됨, 확인 전" : SHORT[r.status]];
}

const ruler = document.createElement("canvas").getContext("2d");
/** 의견마다 줄 수가 비슷하게 칸의 폭을 글 길이에 맞춘다. 두 줄로 다 들어가지 않으면 한 줄씩 늘린다. */
function fitList() {
  const box = $("opinions"), all = [...box.children];
  if (!all.length || !box.clientWidth || turnList(box, all)) return;
  const look = getComputedStyle(box.querySelector(".op-text")), pad = 24, least = 172;
  ruler.font = `600 ${look.fontSize} ${look.fontFamily}`;
  const long = all.map((li) => ruler.measureText(li.querySelector(".op-text").textContent).width), room = box.clientWidth - 2 * parseFloat(getComputedStyle(box).paddingLeft) - 8 * (all.length - 1);
  const widths = (n) => long.map((w) => Math.max(least, (w / n) * 1.16 + pad));
  let n = 2;
  while (n < 4 && widths(n).reduce((a, b) => a + b) > room) n += 1;
  const wide = widths(n), lines = (li) => Math.round(li.querySelector(".op-text").getBoundingClientRect().height / parseFloat(look.lineHeight));
  const set = () => wide.forEach((w, i) => all[i].style.setProperty("--w", `${w}px`));
  set();
  wide.forEach((w, i) => {
    all[i].style.setProperty("--grow", long[i]);
    all[i].style.setProperty("--most", `${Math.max(least, long[i] * 0.9 + pad)}px`);  // 짧은 의견도 두 줄이 되게 한다
  });
  for (let k = 0; k < 20; k++) {  // 낱말이 길어 더 넘어간 의견에 남은 폭을 옮긴다
    const now = all.map(lines), most = Math.max(...now);
    if (most - Math.min(...now) < 2 || wide.reduce((a, b) => a + b) + 8 > room) break;
    wide[now.indexOf(most)] += 8;
    set();
  }
}

const MANY = 6, GAP = 8;  // 의견이 이보다 많고 한 줄에 다 들어가지 않으면 넘겨 본다
/** 카드 폭을 같게 해 온전한 카드만 보인다. 글이 네 줄(낮은 창은 세 줄) 안에 들어가는 만큼만 한 번에 놓는다. */
function turnList(box, all) {
  const panel = $("opinions-panel"), look = getComputedStyle(box.querySelector(".op-text")), least = 172, pad = 24;
  const room = panel.clientWidth - 2 * parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--edge"));
  let on = matchMedia("(min-width: 1024px)").matches && all.length > MANY;
  if (on) {
    ruler.font = `600 ${look.fontSize} ${look.fontFamily}`;
    const long = all.map((li) => ruler.measureText(li.querySelector(".op-text").textContent).width);
    on = long.reduce((sum, w) => sum + Math.max(least, (w / 4) * 1.16 + pad), GAP * (all.length - 1)) > room;
    if (on) {
      const inner = room - 2 * (44 + GAP), most = matchMedia("(max-height: 760px)").matches ? 3 : 4;
      const wide = (k) => (inner - GAP * (k - 1)) / k;
      let k = Math.min(all.length - 1, Math.floor((inner + GAP) / (least + GAP)));
      while (k > 3 && (Math.max(...long) * 1.16) / most + pad > wide(k)) k -= 1;
      box.style.setProperty("--shown", k);
    }
  }
  panel.classList.toggle("turning", on);
  $("ops-prev").hidden = $("ops-next").hidden = !on;
  if (on) markTurn();
  return on;
}

/** 줄에 보이는 카드의 앞과 뒤에 몇 개가 남았는지. */
function turnState() {
  const box = $("opinions"), all = box.children, k = Number(box.style.getPropertyValue("--shown")), step = all[1].getBoundingClientRect().left - all[0].getBoundingClientRect().left;
  const first = Math.round(box.scrollLeft / step);
  return { box, k, step, first, before: first, after: Math.max(0, all.length - first - k) };
}

function markTurn() {
  const { before, after } = turnState();
  for (const [id, left] of [["ops-prev", before], ["ops-next", after]]) {
    $(id).setAttribute("aria-disabled", String(!left));  // 끝에 닿아도 키보드 자리를 잃지 않게 disabled는 쓰지 않는다
    $(id).lastElementChild.textContent = left ? `${left}개` : "";
  }
}

const turning = () => app.run && $("opinions-panel").classList.contains("turning") && $("opinions").children.length > 1;
/** 고른 카드가 보이는 자리까지만 옮긴다. */
function showPicked() {
  const { box, k, step, first } = turnState(), at = [...box.children].findIndex((li) => li.dataset.op === app.run.picked);
  if (at >= 0 && (at < first || at >= first + k)) box.scrollLeft = (at < first ? at : at - k + 1) * step;
  markTurn();
}
for (const [id, way] of [["ops-prev", -1], ["ops-next", 1]]) $(id).addEventListener("click", () => {
  const { box, k, step, first } = turnState();
  box.scrollLeft = (first + way * k) * step;
  markTurn();
});
$("opinions").addEventListener("scroll", () => turning() && markTurn(), { passive: true });
addEventListener("resize", () => {
  if (!app.run) return;
  fitList();
  if (turning()) showPicked();
});
document.fonts.addEventListener("loadingdone", () => app.run && fitList());

function drawList() {
  const run = app.run;
  $("opinions").replaceChildren(...requests().map((o) => {
    const [cls, ic, text] = stateLine(o), on = run.picked === o.id;
    return h("li", { "data-op": o.id }, h("button", { type: "button", class: `op${working(o.id) && item(o.id).state !== "received" ? " busy" : ""}`, "data-key": `op-${o.id}`, "aria-current": String(on), onclick: () => pick(o.id) },
      h("span", { class: "num" }, h("span", { class: "sr" }, "의견 "), no(o.id)),
      h("span", { class: "op-text" }, glue(o.display_text ?? o.text)),
      h("span", { class: `op-state ${cls}` }, ic ? icon(ic) : null, h("span", {}, text))));
  }));
  fitList();
  const rest = run.opinions.filter((o) => !o.is_request), ignored = rest.filter((o) => o.ignored_reason), ordinary = rest.filter((o) => !o.ignored_reason);
  const praise = $("praise");
  praise.classList.toggle("has-ignored", ignored.length > 0);
  praise.replaceChildren(...[
    ...(ordinary.length ? [h("p", {}, "고칠 것이 없는 말씀"), ...ordinary.map((o) => h("p", {}, `「${o.text}」`))] : []),
    ...(ignored.length ? [h("details", { open: praise.querySelector("details")?.open }, h("summary", { "data-key": "ignored-opinions" }, ignored[0].ignored_reason), ignored.map((o) => h("p", {}, `「${o.text}」`)))] : []),
  ]);
  if (run.shown !== run.picked) {
    run.shown = run.picked;
    const box = $("opinions-panel"), on = box.querySelector('[aria-current="true"]')?.getBoundingClientRect(), all = box.getBoundingClientRect();
    if (on && all.height && (on.top < all.top || on.bottom > all.bottom)) box.scrollTop += on.top < all.top ? on.top - all.top - 12 : on.bottom - all.bottom + 12;
    if (turning()) return showPicked();
    const row = $("opinions"), side = row.getBoundingClientRect();  // 의견이 많으면 옆으로 넘긴다
    if (on && (on.left < side.left || on.right > side.right)) row.scrollLeft += on.left < side.left ? on.left - side.left - 40 : on.right - side.right + 40;
  }
}

function drawUnread() {
  const doc = app.run.doc, u = doc.unread, lines = [];
  if (u.length) lines.push(`읽지 못한 것이 있습니다. ${u.map((x) => `${x.kind} ${x.count}개(${x.near.join(", ")} 근처)`).join(", ")}. 그 안의 글자와 숫자는 직접 확인해 주세요.`);
  if (doc.resolved) lines.push(`워드에서 해결 표시한 메모 ${doc.resolved}개는 처리하지 않습니다.`);
  $("unread").hidden = !lines.length;
  $("unread").replaceChildren(...lines.map((x) => h("p", {}, x)));
}

// --- 고른 의견 ---

const where = (id, text, key = "") => id ? h("button", { type: "button", class: "where", "data-key": `where-${key}${id}`, onclick: () => jump(id) }, text) : h("span", { class: "where plain" }, text);

const short = (text, value, room = 22) => {
  const at = value ? text.indexOf(value) : -1;
  if (at < 0) return [text.length > 70 ? `${text.slice(0, 70)}…` : text];
  const from = Math.max(0, at - room), to = at + value.length + room;
  return [from ? "…" : "", text.slice(from, at), h("mark", {}, value), text.slice(at + value.length, to), to < text.length ? "…" : ""];
};

function sourceLine(x, key, edits) {
  if (x.kind === "answer") return h("p", {}, h("b", {}, x.where), " ", x.text ? short(x.text, x.value) : h("mark", {}, x.value));
  if (x.kind === "calc") return h("p", {}, h("b", {}, "계산"), " ", h("span", { class: "calc" }, sum(x.text)));
  if (x.kind === "feedback") return h("p", {}, h("b", {}, "교수님 피드백"), " ", short(x.text, x.value));
  const { label, content, combined, opinions } = reference(x, edits);
  const inline = combined || x.where === x.text;
  const text = content ?? short(x.text, x.value);
  return h("p", { class: "source" }, where(x.block, inline && !combined ? text : label, key),
    inline ? null : [" ", text], opinions.length ? [" ", relatedButtons(opinions, key)] : null);
}

function citedPassage(x, key, edits) {
  const { label, content, combined, opinions } = reference(x, edits);
  const original = x.answer === "keep" ? h("b", {}, x.text) : h("q", {}, x.value ?? x.text);
  return [previewPlace({ ...x, where: label }, key, opinions), combined ? null : h("p", {}, content ?? original)];
}

function relatedButtons(opinions, key) {
  return opinions.map((id) => h("button", {
    type: "button", class: "related-op", "aria-label": `${no(id)}번 의견의 수정 보기`,
    "data-key": `related-${key}-${id}`, onclick: () => { pick(id); $("verdict")?.focus({ preventScroll: true }); },
  }, `${no(id)}번`));
}

function previewPlace(x, key, opinions) {
  const location = where(x.block, x.where, key);
  return opinions.length ? h("div", { class: "change-place" }, location, relatedButtons(opinions, key)) : location;
}

/** 전에는 원본을, 뒤에는 같은 발췌에 함께 들어가는 고침을 보여 준다. */
function change(e, i, all, edits) {
  const table = inTable(e.block);
  const row = (name, ...kids) => [h("dt", {}, name), h("dd", {}, kids)];
  const shown = e.new ? h("ins", {}, e.new) : "";
  const before = e.old ? h("del", {}, e.old) : null;
  const { content, opinions } = table ? { content: shown, opinions: [] } : around(e, shown, all, edits.get(e.block)?.filter((a) => !a.on));
  return h("li", { class: "change" }, previewPlace(e, `e${i}-`, opinions), h("dl", {},
    before ? row("전", h("span", { class: "before" }, table ? before : around(e, before).content)) : null,
    row("뒤", h("span", { class: "after" }, content, e.new ? null : [" ", h("i", {}, "(지움)")])),
    e.sources.length ? row("출처", e.sources.map((x, k) => sourceLine(x, `s${i}-${k}-`, edits))) : null));
}

/** 다시 계산한 값은 자리가 많으므로 어디서 온 값인지로 나누고 자리마다 모아 보인다. */
function moved(r, edits) {
  const number = (e) => /^[=<>≤≥]*\s*-?[\d.,]+$/.test(e.new), made = (e) => e.sources[0]?.kind === "calc";
  const values = r.edits.filter(number), words = r.edits.filter((e) => !number(e));
  const text = words.length ? [h("section", {}, h("h3", {}, "새 값에 맞춰 고친 글 ", h("span", {}, String(words.length))), h("ul", { class: "changes" }, words.map((e, i) => change(e, i, r.edits, edits))))] : [];
  return [...text, ...[["알려 주신 값을 넣은 곳", values.filter((e) => !made(e))], ["코드가 새로 계산한 곳", values.filter(made)]].filter(([, list]) => list.length).map(([title, list], g) => {
    const at = new Map();
    for (const e of list) at.set(tableName(e.where), [...(at.get(tableName(e.where)) ?? []), e]);
    const bare = (x) => x.replace(/^=/, "");
    return h("section", {}, h("h3", {}, `${title} `, h("span", {}, String(list.length))), h("ul", { class: "kept" }, [...at].map(([name, es], i) => h("li", {}, where(es[0].block, reference({ block: es[0].block, where: name }, edits).label, `m${g}-${i}-`),
      made(es[0]) ? es.map((e) => h("p", { class: "calc-line" }, h("del", {}, e.old), " ", h("ins", {}, e.new), h("small", {}, sum(e.sources[0].text)))) : h("p", { class: "pairs" }, es.map((e) => h("span", {}, h("del", {}, bare(e.old)), " ", h("ins", {}, bare(e.new)))))))));
  })];
}

const tableName = (name) => name.replace(/, \d+행 \d+열.*$/, "");
const sum = (text) => text.replaceAll(" * ", " × ").replaceAll(" / ", " ÷ ");
const objection = (o, key) => h("div", { class: "flaw" }, h("b", {}, FLAWS[o.kind] ?? "지적이 있습니다", o.should ? `. 맞는 판단은 「${SHORT[o.should] ?? o.should}」이라고 봅니다` : ""), h("p", {}, glue(o.why)), h("p", { class: "flaw-at" }, where(o.block, o.where, key), " ", h("q", {}, o.quote)));

function folded(items, most, unit = "곳") {
  return items.length <= most + 1 ? items : [items.slice(0, most), h("li", { class: "more" }, h("details", { open: app.run.more?.has(unit + app.run.picked), ontoggle: (e) => (app.run.more ??= new Set())[e.target.open ? "add" : "delete"](unit + app.run.picked) }, h("summary", { "data-key": `more-${unit}` }, `${items.length - most}${unit} 더 보기`), h("ul", {}, items.slice(most))))];
}

function todoList(r, title) {
  if (!r.todos.length) return null;
  return h("section", {}, h("h3", {}, title), h("ul", { class: "todos" }, r.todos.map((t, i) => h("li", {}, h("p", {}, glue(t.text)), t.places.length ? h("p", { class: "places" }, t.places.slice(0, 6).map((p) => where(p.block, p.where, `t${i}-`)), t.places.length > 6 ? h("span", {}, `외 ${t.places.length - 6}곳`) : null) : null))));
}

function drawBody() {
  const run = app.run, box = $("detail-body"), id = run.picked, o = run.opinions.find((x) => x.id === id);
  $("detail").classList.toggle("sheeting", Boolean(run.sheet));
  $("work").classList.toggle("sheeting", Boolean(run.sheet));
  drawSheet();
  const top = box.scrollTop, end = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  if (!o) {
    box.replaceChildren(...(run.failed ? [stopped(), talk("asking", "고른 원고와 피드백은 그대로 남아 있어요.")] : [talk("reading", "받은 피드백을 읽고 있어요.")]));
    return;
  }
  const head = h("header", { class: "said" }, h("span", { class: "num" }, no(id)), h("p", {}, glue(o.display_text ?? o.text)), o.where ? h("small", {}, "원고의 메모: ", where(o.block_id, o.where, "memo-")) : null);
  if (run.failed) return box.replaceChildren(head, stopped(), talk("asking", "고른 원고와 피드백은 그대로 남아 있어요."));
  if (working(id)) {
    const now = h("div", { class: "now-head" }, head, h("h2", { class: "doing" }, NOW[item(id).state]), stages(item(id))), said = feed(item(id).steps);
    box.replaceChildren(now, said, nowSaying());  // 지금 무엇을 하는 중인지는 위에 붙어 있고 기록만 넘어간다
    box.scrollTop = end || run.seen !== id ? box.scrollHeight : top;
    if (end || run.seen !== id) {  // 맨 위의 말이 중간부터 보이지 않게 다음 말의 첫 줄에 맞춘다
      const line = now.getBoundingClientRect().bottom + 16, first = [...said.querySelectorAll(".turn, .note, .call")].find((e) => e.getBoundingClientRect().top >= line);
      if (first && box.scrollTop) {
        said.style.paddingBottom = `${first.getBoundingClientRect().top - line}px`;
        box.scrollTop = box.scrollHeight;
      }
    }
    run.seen = id;
    return;
  }
  box.replaceChildren(...(result(id).status === "ask" ? [bear("asking")] : []), head, ...verdict(o, result(id)), result(id).status === "already" ? talk("pointing", run.approved[id] === undefined ? "원고에 적힌 자리를 보고 맞으면 「맞습니다」를 눌러 주세요." : "이미 반영된 의견으로 적어 둘게요.") : result(id).status === "unsolved" ? talk("asking", "아는 것을 알려 주면 그걸 보고 다시 풀어 볼게요.") : "");
  box.scrollTop = run.seen ? 0 : top; // 막 끝난 의견은 처음부터 읽게 한다
  run.seen = null;
}

/** 꾸미는 그림이라 읽어 주지 않는다. 같은 뜻을 옆의 큰 글이 전한다. */
const bear = (how) => h("img", { class: "bear", src: `assets/bear-${how}.png`, alt: "", decoding: "sync" });

const stopped = () => h("div", { class: "stopped" }, h("h2", { id: "verdict", "data-key": "verdict", tabIndex: -1 }, failureTitle()), h("p", {}, app.run.failed), h("button", { type: "button", class: "btn main", "data-key": "back", onclick: goBack }, "올린 내용으로 돌아가기"));

/** 의견 하나가 지나는 세 단계. 지금 어디인지 글과 모양으로 함께 보인다. */
function stages(x) {
  const now = x.state === "reviewing" ? 1 : 0, steps = activeSteps(app.run.picked), been = steps.some((e) => e.by === "reviewer"), told = steps.some((e) => e.objections?.length);
  return h("ol", { class: "stages" }, [x.filled ? "새 값에 글 맞추기" : "조사하고 풀기", "검토받기", "판단"].map((t, i) => h("li", { class: i === now ? "now" : i < now || (i === 1 && been) ? "past" : "", "aria-current": i === now ? "step" : null }, h("span", {}, t), i === now ? h("small", {}, x.state === "received" ? "차례를 기다리는 중" : i === 0 && told ? "지적을 받아 다시 푸는 중" : "지금 여기") : null)));
}

/** 두 에이전트와 사람이 주고받은 말. 말한 쪽이 바뀔 때만 이름을 적는다. */
function feed(steps) {
  const out = [];
  let who = null;
  steps.forEach((st, n) => {
    const by = st.said?.by ?? st.by ?? "solver";
    if (by !== who) out.push(h("li", { class: `turn ${by}` }, h("p", { class: "who" }, WHO[by])));
    who = by;
    const at = out.at(-1);
    if (st.said) return at.append(h("p", { class: "note" }, st.said.text));
    if (st.note) at.append(h("p", { class: "note" }, glue(st.note)));
    for (const c of st.calls) {
      if (c.tool === "review") continue;
      at.append(h("p", { class: `call ${c.tool === "submit" ? (c.ok ? "pass" : "fail") : ""}` }, icon(c.tool === "submit" ? (c.ok ? "check" : "back") : c.tool === "find" ? "search" : ["calc", "count"].includes(c.tool) ? "calc" : "read"), h("span", {}, c.text, c.detail ? h("small", {}, c.detail.join(" ")) : null)));
    }
    if (st.objections) at.append(...(st.objections.length ? st.objections.map((o, k) => objection(o, `f${n}-${k}-`)) : [h("p", { class: "call pass" }, icon("check"), h("span", {}, "지적할 것이 없습니다"))]), ...(st.dropped ? [h("p", { class: "call" }, icon("x"), h("span", {}, `원고에서 근거를 찾지 못한 지적 ${st.dropped}개는 버렸습니다`))] : []));
    for (const text of st.checked_drops ?? []) at.append(h("p", { class: "call" }, icon("x"), h("span", {}, text)));
  });
  return h("ol", { class: "feed" }, out);
}

/** 지금 하는 일을 곰이 칸 아래에서 알려 준다. 기록이 길어져도 늘 보인다. */
function nowSaying() {
  return talk("reading", h("i", { class: "beat", "aria-hidden": "true" }), h("span", {}, app.run.items[app.run.picked].state === "reviewing" ? "결과만 보고 틀린 곳을 찾고 있습니다" : app.run.items[app.run.picked].state === "received" ? "앞의 의견이 끝나면 시작합니다" : app.run.items[app.run.picked].filled ? "새 값을 넣었습니다. 값과 맞지 않게 된 글이 있는지 봅니다" : "다음에 볼 곳을 정하고 있습니다"));
}

function verdict(o, r) {
  const run = app.run, id = o.id, out = [];
  if (run.notice[id]) out.push(h("div", { class: "alert" }, icon("warn"), h("p", {}, run.notice[id])));
  if (run.error && run.picked === id) out.push(h("div", { class: "alert" }, icon("warn"), h("p", {}, run.error)));
  if (run.lesson?.id === id) out.push(asking(run.lesson));
  out.push(h("h2", { id: "verdict", "data-key": "verdict", tabIndex: -1, class: `v-${r.status}` }, r.recounted ? "새 값을 이렇게 넣습니다" : r.status === "student" && r.reanalysis ? "분석을 다시 해야 합니다" : VERDICT[r.status]), h("p", { class: "reason" }, glue(r.reason)));
  if (r.issues.length) out.push(h("div", { class: "alert" }, icon("warn"), h("div", {}, r.issues.map((x) => h("p", {}, x)))));

  // 다시 계산한 값은 코드가 넣고 검토만 받으므로 맞서는 말이 없다
  if (r.doubts.length) out.push(h("section", { class: "clash" }, h("h3", {}, r.recounted ? "새 값을 넣은 뒤 검토에서 찾은 것" : "두 에이전트의 말이 다릅니다"), h("p", { class: "hint" }, r.recounted ? "값은 그대로 넣었습니다. 아래 지적은 원고를 보고 직접 살펴 주세요." : "한 번 더 풀어도 뜻이 모이지 않았습니다. 원고를 보고 직접 정해 주세요."),
    h("div", { class: "side reviewer" }, h("p", { class: "who" }, WHO.reviewer), r.doubts.map((d, i) => objection(d, `d${i}-`))),
    r.recounted ? null : h("div", { class: "side solver" }, h("p", { class: "who" }, WHO.solver), h("p", {}, glue(r.reason)))));
  else out.push(h("p", { class: `checked${r.reviewed ? "" : " not"}` }, icon(r.reviewed ? "search" : "warn"), r.reviewed ? (r.revised ? "검토에서 지적을 받아 답을 고쳤고, 남은 지적은 없습니다" : "검토하는 에이전트가 살펴봤고 지적은 없습니다") : r.reviewed === false ? "검토를 마치지 못했습니다. 더 꼼꼼히 봐 주세요" : "검토를 받지 않은 답입니다"));
  if (r.revised) out.push(before(r));

  if (r.status === "ask" && r.question) out.push(h("section", {}, h("h3", {}, "교수님께 보낼 글"), h("p", { class: "letter" }, glue(r.question))));
  const edits = new Map();
  for (const e of proposedEdits()) (edits.get(e.block) ?? edits.set(e.block, []).get(e.block)).push(e);
  out.push(ways(id, r, edits));
  if (r.tied.length) out.push(h("p", { class: "hint" }, r.status === "ask" ? `${names(r.tied)} 의견과 서로 어긋나 질문 하나로 묶었습니다. 답 하나를 넣으면 함께 풉니다.` : `${names(r.tied)}과 함께 풀었습니다.`));
  const byHand = r.status === "student" || r.status === "unsolved";
  if (byHand) out.push(todoList(r, "할 일"));
  if (r.recounted) out.push(...moved(r, edits));
  else if (r.edits.length) out.push(h("section", {}, h("h3", {}, `${run.approved[id] !== undefined ? "고친" : "고칠"} 곳 `, h("span", {}, String(r.edits.length))), h("ul", { class: "changes" }, r.edits.map((e, i) => change(e, i, r.edits, edits)))));
  for (const [answer, title] of [["recalc", "다시 계산할 값"], ["keep", r.status === "ask" ? "답을 기다리는 자리" : "살펴보고 그대로 둔 곳"]]) {
    const list = r.spots.filter((x) => x.answer === answer);
    if (!list.length) continue;
    if (answer === "recalc") { // 값이 많으므로 자리마다 모은다
      const at = new Map();
      for (const x of list) {
        const name = tableName(x.where);
        at.set(name, [...(at.get(name) ?? []), x]);
      }
      out.push(h("section", {}, h("h3", {}, `${title} `, h("span", {}, String(list.length))), h("ul", { class: "kept" }, folded([...at].map(([name, xs], i) => h("li", {}, where(xs[0].block, name, `r${i}-`), h("p", {}, xs.map((x) => h("span", { class: "spot recalc" }, x.text)).flatMap((x, k) => (k ? [", ", x] : [x]))))), 4))));
    } else out.push(h("section", {}, h("h3", {}, `${title} `, h("span", {}, String(list.length))), h("ul", { class: "kept" }, folded(list.map((x, i) => {
      return h("li", {}, citedPassage(x, `k${i}-`, edits), x.reason ? h("p", { class: "why" }, glue(x.reason)) : null);
    }), 4, "자리"))));
  }
  if (r.quotes.length) out.push(h("section", {}, h("h3", {}, "원고에 있는 문장"), h("ul", { class: "kept" }, r.quotes.map((q, i) => h("li", {}, citedPassage(q, `q${i}-`, edits))))));
  if (!byHand) out.push(todoList(r, "더 확인할 일"));
  if (r.answers.length) out.push(h("section", {}, h("h3", {}, "받은 답"), h("ul", { class: "answers" }, r.answers.map((a) => h("li", {}, h("b", {}, a.about && a.about !== id ? `${no(a.about)}번 의견에서 온 값` : { professor: "교수님", student: "학생", returned: "돌려보낸 까닭" }[a.by] ?? "받은 답"), h("p", {}, a.text), a.values.length ? h("p", { class: "pairs" }, pairs(a.values)) : null)))));
  const steps = item(id).steps, count = (by) => steps.filter((x) => (x.by ?? "") === by).length;
  if (steps.length) out.push(h("details", { class: "log", open: run.logOpen === id, ontoggle: (e) => (run.logOpen = e.target.open ? id : null) }, h("summary", { "data-key": "log" }, `이 답이 나온 과정 `, h("small", {}, `조사 ${count("solver")}번, 검토 ${count("reviewer")}번`)), feed(steps, false)));
  return out.filter(Boolean);
}

/** 의견대로 하는 길이 둘 이상일 때: 여쭤보는 답이면 교수님이 고르실 것을, 고친 답이면 그렇게 읽은 근거를 보인다. */
function ways(id, r, edits) {
  const run = app.run, all = r.ways ?? [];
  if (all.length < 2) return null;
  if (r.status === "ask") {
    const take = (w) => () => { run.drafts[`${id}-professor`] = w; run.compose = { id, by: "professor" }; draw(); $("compose-text").focus(); };
    return h("section", {}, h("h3", {}, "교수님이 고르실 것 ", h("span", {}, String(all.length))),
      h("ul", { class: "ways" }, all.map((w, i) => h("li", {}, run.replay ? w : h("button", { type: "button", "data-key": `way-${i}`, onclick: take(w) }, w)))),
      run.replay ? null : h("p", { class: "hint" }, "교수님이 고른 쪽을 누르면 답 칸에 들어갑니다."));
  }
  if (!r.basis) return null;
  const basis = citedPassage(r.basis, "basis-", edits);
  return h("section", {}, h("h3", {}, "이렇게 읽은 근거"), h("ul", { class: "kept" }, h("li", {}, basis)), h("p", { class: "hint" }, `다르게 읽으면: ${all.slice(1).join(" / ")}`));
}

/** 같은 값이 여러 자리에 들어가면 한 번만 적는다. */
const pairs = (values) => [...new Map(values.map((v) => [`${v.old}>${v.new}`, v])).values()].map((v) => h("span", {}, h("del", {}, v.old), " ", h("ins", {}, v.new)));

function before(r) {
  const b = r.revised;
  return h("details", { class: "earlier" }, h("summary", { "data-key": "earlier" }, "검토받기 전의 답 보기"), h("div", {}, b.status && b.status !== r.status ? h("b", {}, `판단: ${SHORT[b.status]}`) : null, h("p", {}, b.reason), h("ul", {}, b.edits.map((e) => h("li", {}, h("span", { class: "where plain" }, e.where), h("p", {}, e.old ? h("del", {}, e.old) : null, " ", h("ins", {}, e.new || "(지움)")))))));
}

function asking(l) {
  const run = app.run, full = lessons().length >= MOST;
  const close = () => { run.lesson = null; draw(); $("verdict")?.focus({ preventScroll: true }); };
  return h("section", { class: "remember" }, h("h3", {}, icon("mark"), "다음 원고에도 이렇게 할까요?"), h("p", { class: "lesson" }, l.text), h("p", { class: "hint" }, full ? `${MOST}개를 모두 기억하고 있습니다. 하나를 지우면 넣을 수 있습니다.` : "기억하면 이 브라우저에만 저장합니다. 언제든 고치거나 지울 수 있습니다."),
    h("div", { class: "row" }, full ? h("button", { type: "button", class: "btn line", "data-key": "lesson-open", onclick: openLessons }, "기억한 것 보기") : h("button", { type: "button", class: "btn line", "data-key": "lesson-yes", onclick: () => { remember(l.text); close(); } }, "기억하기"), h("button", { type: "button", class: "btn quiet", "data-key": "lesson-no", onclick: close }, "이번에만")));
}

// --- 사람의 차례 ---

const ASK = {
  returned: { title: "어디가 맞지 않나요?", hint: "예: 다른 연구를 인용한 문장은 그대로 두세요", go: "돌려보내고 다시 풀기" },
  professor: { title: "교수님이 뭐라고 하셨나요?", hint: "받은 답을 그대로 적어 주세요", go: "답을 넣고 이어서 풀기" },
  student: { title: "무엇을 알려 줄까요?", hint: "예: 설문은 온라인으로도 받았습니다", go: "알려 주고 다시 풀기" },
};

let actKey = "";
function drawAct() {
  const run = app.run, box = $("detail-act"), id = run.picked, r = id && !working(id) ? result(id) : null;
  box.hidden = !r || Boolean(run.sheet) || Boolean(run.failed);
  if (box.hidden) { actKey = ""; return box.replaceChildren(); }
  const c = run.compose, key = JSON.stringify([id, r.version, run.approved[id], run.skipped[id], c, run.copied[id], needed(id).map((m) => [m, working(m)]), run.links, run.used[id], c ? 0 : run.busy]);
  if (key === actKey) return box.update?.(); // 글을 쓰는 동안 칸을 다시 만들면 한글 입력이 끊긴다
  actKey = key;
  box.update = null;
  box.replaceChildren(...(c ? composer(id, c.by, box) : buttons(id, r)));
}

/** 이 답을 지금 넣을 수 없으면 그 까닭. */
function blocked(id, by) {
  const run = app.run;
  if (!run.replay) return null;
  const x = run.script[id];
  if (run.used[id]) return "예시에 준비한 답은 이미 넣었습니다.";
  return x && (by === "values" ? x.values : x.by === by) ? null : by === "returned" ? NO_RETURN : ONLY_SCRIPT;
}

function buttons(id, r) {
  const run = app.run, yes = run.approved[id] !== undefined, skip = run.skipped[id] !== undefined, notes = [], under = [];
  const open = (by) => () => { run.compose = { id, by }; draw(); $("compose-text").focus(); };
  const say = (by, label, main) => h("button", { type: "button", class: `btn ${main ? "main" : "quiet"}`, "data-key": `say-${by}`, disabled: Boolean(blocked(id, by)), onclick: open(by) }, label);
  const sheet = (label, main) => h("button", { type: "button", class: `btn ${main ? "main" : "quiet"}`, "data-key": "sheet", disabled: run.busy || Boolean(blocked(id, "values")), onclick: () => openSheet(id) }, label);
  const no_ = (by) => { const why = blocked(id, by); if (why && !under.includes(why)) under.push(why); };
  let main, rest = [];
  if (r.status === "fix" || r.status === "already") {
    const others = mates(id).filter((m) => m !== id), more = needed(id).filter((m) => m !== id && !others.includes(m)), wait = needed(id).filter(working);
    const same = others.filter((m) => result(m)?.edits.some((b) => r.edits.some((a) => a.block === b.block && a.start === b.start && a.end === b.end && a.new === b.new)));
    if (same.length) notes.push(`${names(same)} 의견과 같은 수정은 한 번만 반영합니다.`);
    if (others.some((m) => !same.includes(m))) notes.push(`${names(others.filter((m) => !same.includes(m)))} 의견과 같은 자리를 고칩니다.`);
    if (others.length) notes.push("함께 승인하거나 함께 뺍니다.");
    if (more.length) notes.push(`${names([...new Set(needed(id).flatMap(leans))])}에서 고친 값을 쓰므로 ${names(more)}도 함께 반영합니다.`);
    if (wait.length) notes.push(`${names(wait)}을 다시 푸는 중입니다. 끝나면 승인할 수 있습니다.`);
    for (const l of run.links) if (l.after === id) notes.push([l.why, " ", h("button", { type: "button", class: "where", "data-key": `go-${l.before}`, onclick: () => pick(l.before) }, `${no(l.before)}번 보기`)]);
    main = h("button", { type: "button", class: `btn main${yes ? " done" : ""}`, "data-key": "yes", disabled: wait.length > 0, "aria-pressed": String(yes), onclick: () => choose(id, "approved") }, yes ? icon("check") : null, yes ? (r.status === "fix" ? "승인했습니다" : "확인했습니다") : r.status === "fix" ? "승인하기" : "맞습니다");
    if (r.recounted) rest.push(sheet("넣은 값 고치기"));
    else { rest.push(say("returned", "돌려보내기")); if (run.replay) no_("returned"); }
    if (r.status === "fix") rest.push(h("button", { type: "button", class: "btn quiet", "data-key": "no", "aria-pressed": String(skip), onclick: () => choose(id, "skipped") }, skip ? icon("x") : null, skip ? "반영하지 않습니다" : "반영하지 않기"));
  } else if (r.status === "ask") {
    const ready = run.replay && !blocked(id, "professor"), sent = ready || run.copied[id] || r.tied.some((t) => run.copied[t]), copy = copyButton("교수님께 보낼 글 복사", () => r.question, { class: `btn ${sent ? "quiet" : "main"}`, "data-key": "copy" }, () => setTimeout(() => { run.copied[id] = true; if (app.run === run) draw(); }, 1200));
    const got = say("professor", "교수님의 답 넣기", sent);
    main = sent ? got : copy;
    rest = [sent ? copy : got];
    if (ready) notes.push("예시에 준비한 답을 넣어 보세요.");
    no_("professor");
  } else if (r.status === "student" && r.reanalysis) {
    main = sheet("다시 계산한 값 넣기", true);
    rest.push(say("student", "다른 것 알려 주기"));
    no_("values");
  } else if (r.status === "student") {
    main = say("student", "알려 주고 이어서 풀기", true);
    no_("student");
  } else {
    main = h("button", { type: "button", class: "btn main", "data-key": "retry", disabled: run.busy || run.replay, onclick: async () => { try { await send("retry", { opinion: id }); } catch (e) { run.error = e.message; draw(); } } }, "다시 풀기");
    rest.push(say("student", "알려 주고 풀기"));
    no_("student");
  }
  if (run.busy && !needsOk(id)) under.push("다른 의견을 다 풀면 누를 수 있습니다.");
  return [notes.length ? h("div", { class: "act-notes" }, notes.map((n) => h("p", {}, n))) : null, h("div", { class: "act-row" }, main, rest), under.length ? h("p", { class: "act-under" }, under.join(" ")) : null].filter(Boolean);
}

function composer(id, by, box) {
  const run = app.run, ask = ASK[by], key = `${id}-${by}`, fixed = run.replay ? run.script[id]?.text : null;
  const text = h("textarea", { id: "compose-text", rows: 3, value: fixed ?? run.drafts[key] ?? "", placeholder: ask.hint, readOnly: fixed !== null, "aria-describedby": "compose-note" });
  const note = h("p", { id: "compose-note", class: "compose-note", role: "status" });
  const go = h("button", { type: "submit", class: "btn main" }, ask.go);
  const cancel = () => { run.compose = null; draw(); $("detail-act").querySelector(`[data-key="say-${by}"]`)?.focus(); };
  box.update = (error) => {
    go.disabled = run.busy || !text.value.trim();
    note.classList.toggle("bad", Boolean(error));
    note.textContent = error ?? (fixed ? "예시에 준비된 답은 고칠 수 없습니다." : run.busy ? "다른 의견을 다 풀면 보낼 수 있습니다. 미리 적어 두어도 됩니다." : "이 의견만 다시 풀고, 이어진 의견도 함께 살핍니다.");
  };
  text.addEventListener("input", () => { run.drafts[key] = text.value; box.update(); });
  text.addEventListener("keydown", (e) => e.key === "Escape" && !e.isComposing && cancel());
  const form = h("form", { class: "compose" }, h("label", { htmlFor: "compose-text" }, ask.title), text, note, h("div", { class: "act-row" }, go, h("button", { type: "button", class: "btn quiet", onclick: cancel }, "그만두기")));
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const value = fixed ?? text.value.trim();
    go.disabled = true;
    try {
      await send("say", { opinion: id, by, text: value }, { by, text: value });
      if (run.replay) run.used[id] = true;
      delete run.drafts[key];
      run.compose = null;
      draw();
      $("opinions-title").focus({ preventScroll: true }); // 끝나면 여기서 새 판단으로 옮겨 간다
    } catch (err) {
      box.update(err.message);
    }
  });
  box.update();
  return [form];
}

/** 예시에서 아직 넣어 보지 않은 답이 있는 의견. */
const waiting = () => (app.run.replay ? requests().filter((o) => app.run.script[o.id] && !app.run.used[o.id] && !working(o.id)) : []);

/** 승인하거나 뺀다. 한 번 더 누르면 되돌린다. */
function choose(id, how) {
  const run = app.run, other = how === "approved" ? "skipped" : "approved", undo = run[how][id] !== undefined;
  const own = mates(id);
  for (const m of how === "approved" && !undo ? needed(id) : own) {
    if (!own.includes(m) && run.approved[m] === undefined) run.along[m] = id;
    if (own.includes(m)) delete run.along[m];
    delete run[other][m];
    delete run.notice[m];
    if (undo) delete run[how][m];
    else run[how][m] = result(m).version;
  }
  if (undo || how === "skipped") loosen(own, `${names(own)}을 ${undo ? "승인하지 않은 것으로 되돌려" : "반영하지 않기로 해"}`);
  run.made = null;
  run.follow = false;
  const next = undecided()[0] ?? waiting()[0];
  if (undo) return draw();
  if (next) {
    pick(next.id);
    $("verdict")?.focus({ preventScroll: true }); // 승인 단추에 두면 읽지 않고 연달아 누르게 된다
  } else {
    draw();
    if (!run.busy) $("to-finish").focus(); // 모두 정했으면 다음은 마무리다
  }
}

// --- 지우기와 돌아가기 ---

async function erase() {
  const old = app.run;
  app.run = null;
  if (app.config.public) return; // 서버에 남은 것이 없다
  await api(`runs/${old.id}`, { method: "DELETE" }).catch(() => {}); // 이미 지웠거나 꺼져 있으면 지울 것이 없다
}

/** 처리하지 못했을 때. 고른 원고와 붙여 넣은 피드백은 그대로 둔다. */
async function goBack() {
  const why = app.run.failed;
  await erase();
  for (const id of ["work", "finish", "bar-file", "bar-actions", "views", "skip"]) $(id).hidden = true;
  showStart(true);
  for (const id of ["opinions", "praise", "paper", "map-view", "map-counts", "detail-body", "detail-act"]) $(id).replaceChildren();
  actKey = "";
  status("");
  $("form-error").textContent = why;
  $("form-error").hidden = false;
  $("feedback").focus();
}

$("erase").addEventListener("click", () => (app.run.failed ? goBack() : $("leave").showModal()));
$("leave").addEventListener("close", async () => {
  if ($("leave").returnValue !== "erase") return;
  await erase();
  leaveWork();
});

/** 처음 화면을 새로 연다. 앞의 의견과 기록이 남지 않는다. 쌓아 둔 뒤로 가기 한 칸도 되돌린다. */
let leaving = false;
function leaveWork() {
  leaving = true;
  if (history.state?.work) history.back();
  else location.reload();
}

/** 처음 화면으로. 예시는 잃을 것이 없어 바로 가고, 내 원고는 지워지므로 먼저 묻는다. */
async function goHome() {
  const run = app.run;
  if (!run) return;
  if (run.failed) return goBack();  // 고른 원고와 붙여 넣은 피드백은 남긴다
  if (!run.replay) return $("leave").open || $("leave").showModal();
  await erase();
  leaveWork();
}
$("home").addEventListener("click", (e) => {
  if (e.metaKey || e.ctrlKey || e.shiftKey) return;
  e.preventDefault();
  goHome();
});
addEventListener("popstate", (e) => {
  if (leaving) return location.reload();
  if (!app.run || e.state?.work) return;  // 처음 화면에서 앞으로 가기를 눌러도 처음 화면이다
  if (!app.run.replay && !app.run.failed) history.pushState({ work: true }, "");  // 묻는 동안은 작업 화면에 머문다
  goHome();
});
$("skip").addEventListener("click", () => {
  app.run.skipping = true;
  drawBar();
  if (!app.config.public) post(`runs/${app.run.id}/skip`, {}).catch(() => {});
});
$("to-finish").addEventListener("click", () => ($("finish").hidden ? openFinish() : leaveFinish()));
for (const b of $("views").querySelectorAll("button")) b.addEventListener("click", () => {
  if (!$("finish").hidden) leaveFinish();
  document.body.dataset.view = b.dataset.to;
  requestAnimationFrame(place);
});
$("lessons").addEventListener("close", () => app.run && draw());

// 원고를 직접 움직이면 에이전트를 따라 옮기지 않는다
for (const type of ["wheel", "touchmove", "keydown"]) $("desk").addEventListener(type, () => app.run && (app.run.held = true), { passive: true });

// 새로고침하거나 창을 닫으면 이어서 볼 수 없으므로 먼저 묻고, 떠나면 올린 원고를 지운다
addEventListener("beforeunload", (e) => app.run && !app.run.failed && e.preventDefault());
addEventListener("pagehide", (e) => {
  if (app.run && !app.config.public && !e.persisted) fetch(`/api/runs/${app.run.id}`, { method: "DELETE", headers: { "X-Doejipi": "1" }, keepalive: true });
});
