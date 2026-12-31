// 사용 안내의 세 갈래. 예시 시작은 첫 화면의 단추에 맡긴다.
import { $, app, h, installButtonTooltips } from "./common.js";

const dialog = $("help-dialog"), guide = $("help-guide"), faq = $("help-faq");
const trigger = $("help"), hideTooltip = installButtonTooltips();
const tabs = [...dialog.querySelectorAll('[role="tab"]')];
const panels = tabs.map((tab) => $(tab.getAttribute("aria-controls")));
const scenes = [...guide.querySelectorAll(".help-scene")];
const dots = [...guide.querySelectorAll(".help-dots button")];
const prev = $("help-prev"), next = $("help-next"), example = $("example");
const answer = faq.querySelector(".help-answer"), articles = [...answer.children];
const questions = articles.map((article, i) => h("button", {
  type: "button", "aria-controls": `help-answer-${i + 1}`, onclick: () => questionAt(i),
}, h("span", { "aria-hidden": "true", class: "help-question-no" }, String(i + 1).padStart(2, "0")),
  h("span", { class: "help-question-text" }, article.querySelector("h3").textContent)));
faq.querySelector(".help-questions").append(...questions);
articles.forEach((article, i) => { article.id = `help-answer-${i + 1}`; });
let step = 0, fromStart = false;

function questionAt(index) {
  questions.forEach((question, i) => {
    question.setAttribute("aria-pressed", String(i === index));
    articles[i].hidden = i !== index;
  });
  answer.scrollTo({ top: 0, behavior: "instant" });
}

function tabAt(index) {
  tabs.forEach((tab, i) => {
    const selected = i === index;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    panels[i].hidden = !selected;
  });
}

const canStartExample = () => fromStart && !$("start").hidden && !example.hidden && !example.disabled;

function stepAt(index, announce = true) {
  const changed = step !== index;
  step = index;
  scenes.forEach((scene, i) => scene.setAttribute("aria-hidden", String(i !== step)));
  dots.forEach((dot, i) => {
    if (i === step) dot.setAttribute("aria-current", "step");
    else dot.removeAttribute("aria-current");
  });
  prev.setAttribute("aria-disabled", String(step === 0));
  next.textContent = step < scenes.length - 1 ? "다음" : canStartExample() ? example.textContent : "닫기";
  const status = guide.querySelector(".help-announcement");
  if (!announce) status.textContent = "";
  else if (changed) status.textContent = `${step + 1}/${scenes.length}. ${scenes[step].querySelector("h3").textContent}. ${scenes[step].querySelector(".bubble").textContent}`;
}

export function updateHelp() {
  const { sends_to, max_mb, max_feedback_chars, max_opinions } = app.config;
  const phrase = (text) => h("span", { class: "phrase" }, text);
  $("help-sends").replaceChildren(...(sends_to ? [phrase("내 원고로 시작하면"), " ",
    phrase(`원고와 피드백이 ${sends_to}로 보내집니다.`)] : []));
  $("help-sends").hidden = !sends_to;
  const ko = new Intl.NumberFormat("ko-KR");
  $("help-size").textContent = max_mb ? `${ko.format(max_mb)}MB까지 받습니다.` : "받습니다.";
  const limits = [max_feedback_chars && `피드백 ${ko.format(max_feedback_chars)}자`,
    max_opinions && `수정 요청 ${ko.format(max_opinions)}개`].filter(Boolean);
  const limitParts = limits.length === 2 ? [phrase(`${limits[0]},`), " ", phrase(`${limits[1]}까지 받습니다.`)] :
    limits.map((limit) => `${limit}까지 받습니다.`);
  $("help-limits").replaceChildren(...limitParts);
  $("help-limits").hidden = !limits.length;
  // 마무리 화면이 그린 모양을 그대로 쓰고 안내에서만 뜻을 덧붙인다.
  const meanings = { fix: "바뀌는 글", keep: "까닭이 있어 둠", ask: "답을 기다림", todo: "직접 할 자리", source: "새 값의 출처" };
  for (const li of $("help-legend").children) {
    const kind = Object.keys(meanings).find((name) => li.querySelector(`.shape.${name}`));
    if (kind && !li.querySelector(".help-meaning")) li.append(h("span", { class: "help-meaning" }, ` — ${meanings[kind]}`));
  }
  if (dialog.open) stepAt(step, false);
}

tabs.forEach((tab, index) => {
  const select = (i) => {
    tabAt(i);
    tabs[i].focus({ preventScroll: true });
  };
  tab.addEventListener("click", () => select(index));
  tab.addEventListener("keydown", (e) => {
    const order = { ArrowLeft: (index + tabs.length - 1) % tabs.length, ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1 };
    if (!Object.hasOwn(order, e.key)) return;
    e.preventDefault();
    select(order[e.key]);
  });
});
dots.forEach((dot, index) => dot.addEventListener("click", () => stepAt(index)));
prev.addEventListener("click", () => { if (step > 0) stepAt(step - 1); });
guide.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  e.preventDefault();
  stepAt(Math.max(0, Math.min(scenes.length - 1, step + (e.key === "ArrowRight" ? 1 : -1))));
  if (dots.includes(e.target)) dots[step].focus({ preventScroll: true });
});
next.addEventListener("click", () => {
  if (step < scenes.length - 1) return stepAt(step + 1);
  const start = canStartExample();
  dialog.close();
  if (start) example.click();
});

trigger.addEventListener("click", () => {
  if (dialog.open) return;
  fromStart = !$("start").hidden;
  const index = fromStart ? 0 : 1;
  tabAt(index);
  stepAt(0, false);
  questionAt(0);
  dialog.showModal();
  tabs[index].focus({ preventScroll: true });
});
$("help-close").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => {
  if (dialog.open) return;
  trigger.focus({ preventScroll: true });
  hideTooltip();
});

const outside = (e) => {
  const box = dialog.getBoundingClientRect();
  return e.target === dialog && (e.clientX < box.left || e.clientX >= box.right || e.clientY < box.top || e.clientY >= box.bottom);
};
let onBackdrop = false;
dialog.addEventListener("pointerdown", (e) => { onBackdrop = outside(e); });
dialog.addEventListener("click", (e) => {
  if (onBackdrop && outside(e)) dialog.close();
  onBackdrop = false;
});

// 모달 밖은 inert다. 양끝에서도 브라우저 주소창으로 나가지 않고 되돌아온다.
dialog.addEventListener("keydown", (e) => {
  if (e.key !== "Tab" || e.defaultPrevented) return;
  const items = [...dialog.querySelectorAll("button, [tabindex]")]
    .filter((el) => el.tabIndex >= 0 && !el.disabled && el.getClientRects().length);
  const [first, last] = [items[0], items.at(-1)];
  if (document.activeElement !== (e.shiftKey ? first : last)) return;
  e.preventDefault();
  (e.shiftKey ? last : first).focus();
});
