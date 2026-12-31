// 기억한 말. 이 브라우저에만 두고, 새 원고를 시작할 때 함께 보낸다.
import { $, app, h, icon } from "./common.js";

const KEY = "doejipi.lessons";
export const MOST = 12;

export function lessons() {
  try {
    const kept = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(kept) ? kept.filter((x) => typeof x === "string" && x.trim()).slice(0, MOST) : [];
  } catch {
    return [];
  }
}

function keep(list) {
  try {
    localStorage.setItem(KEY, JSON.stringify(list));
  } catch { /* 저장을 막아 둔 브라우저에서는 이번에만 쓰지 않는다 */ }
  showCount();
}

/** 기억했으면 true. 자리가 없으면 false. */
export function remember(text) {
  const list = lessons();
  if (list.includes(text)) return true;
  if (list.length >= MOST) return false;
  keep([...list, text]);
  return true;
}

export function showCount() {
  const n = lessons().length;
  $("memory").hidden = !n && !app.run?.lessons?.length;
  $("memory-count").textContent = n ? `기억한 것 ${n}` : "기억한 것";
}

export function openLessons() {
  drawLessons();
  $("lessons").showModal();
}

function drawLessons() {
  const list = lessons(), used = app.run?.lessons ?? [];
  const rows = list.map((text, i) => {
    const input = h("textarea", { rows: 2, value: text, maxLength: 80, "aria-label": `기억한 말 ${i + 1}` });
    const save = h("button", { type: "button", class: "btn line", disabled: true, onclick: () => {
      const next = input.value.trim().replace(/\s+/g, " ");
      if (next) keep(lessons().map((x) => (x === text ? next : x)));
      drawLessons();
    } }, "고친 말 저장");
    input.addEventListener("input", () => (save.disabled = !input.value.trim() || input.value.trim() === text));
    return h("li", {}, input,
      h("div", { class: "lesson-act" }, h("small", {}, used.includes(text) ? "이번 원고에 썼습니다" : "다음 원고부터 씁니다"), save,
        h("button", { type: "button", class: "btn quiet", onclick: () => {
          keep(lessons().filter((x) => x !== text));
          drawLessons();
          ($("lesson-list").querySelector("textarea") ?? $("lessons").querySelector("form button")).focus();
        } }, "지우기")));
  });
  $("lesson-list").replaceChildren(...rows);
  $("lesson-empty").hidden = list.length > 0;
}

$("memory").prepend(icon("mark"));
$("memory").addEventListener("click", openLessons);
