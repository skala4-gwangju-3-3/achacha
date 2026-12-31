// 첫 화면과 작업 화면이 함께 쓰는 것.
import { NAME } from "./theme.js";

export const $ = (id) => document.getElementById(id);

/** config는 서버가 알려 준 설정, run은 지금 보는 원고. */
export const app = { config: {}, run: null };

/** 같은 안내 단추를 지금 보이는 머리로 옮긴다. */
export function showStart(on) {
  $("start").hidden = !on;
  document.querySelector(on ? ".start-brand" : "header.bar").append($("help"));
}

export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat(Infinity).filter((x) => x !== null && x !== undefined && x !== false));
  if (tag === "button" && el.hasAttribute("aria-label") && !el.textContent.trim()) {
    el.removeAttribute("title");
    el.setAttribute("data-tooltip", "");
  }
  return el;
}

/** 글 없는 단추의 이름을 그대로 쓴다. 작업 중 다시 그리는 단추도 위임해서 받는다. */
export function installButtonTooltips() {
  const tip = h("div", { class: "button-tooltip", popover: "manual", "aria-hidden": "true", hidden: true });
  const hover = matchMedia("(any-hover: hover)");
  const button = (el) => el instanceof Element ? el.closest("button[data-tooltip][aria-label]") : null;
  let anchor, pressed, show, leave;

  const hide = () => {
    clearTimeout(show);
    clearTimeout(leave);
    observer.disconnect();
    if (!tip.hidden) {
      tip.hidePopover?.();
      tip.hidden = true;
    }
    anchor = null;
  };
  const position = () => {
    const modal = document.querySelector("dialog[open]");
    if (!anchor?.isConnected || !anchor.getClientRects().length || !hover.matches ||
        (modal && !modal.contains(anchor))) return hide();
    if (tip.hidden) return;
    const edge = 8, viewport = window.visualViewport;
    const left = viewport?.offsetLeft ?? 0, top = viewport?.offsetTop ?? 0;
    const right = left + (viewport?.width ?? document.documentElement.clientWidth);
    const bottom = top + (viewport?.height ?? document.documentElement.clientHeight);
    const b = anchor.getBoundingClientRect();
    if (b.bottom <= top || b.top >= bottom || b.right <= left || b.left >= right) return hide();
    tip.style.maxWidth = `${Math.min(320, right - left - 2 * edge)}px`;
    const { width, height } = tip.getBoundingClientRect();
    const x = Math.max(left + edge, Math.min(right - edge - width, (b.left + b.right - width) / 2));
    const y = b.bottom + edge + height <= bottom - edge ? b.bottom + edge : b.top - edge - height;
    tip.style.left = `${x}px`;
    tip.style.top = `${Math.max(top + edge, Math.min(bottom - edge - height, y))}px`;
  };
  const observer = new MutationObserver(position);
  const offer = (b) => {
    clearTimeout(leave);
    if (b === anchor || b === pressed || !hover.matches) return;
    hide();
    anchor = b;
    show = setTimeout(() => {
      position();
      if (!anchor) return;
      tip.textContent = b.getAttribute("aria-label");
      (b.closest("dialog[open]") ?? document.body).append(tip);
      tip.hidden = false;
      tip.showPopover?.();
      position();
      if (anchor) observer.observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["hidden", "open"] });
    }, 150);
  };

  document.addEventListener("pointerover", (e) => {
    if (e.pointerType === "touch") return;
    if (tip.contains(e.target)) return clearTimeout(leave);
    const b = button(e.target);
    if (!b || b.contains(e.relatedTarget)) return;
    if (pressed === b) pressed = null;
    offer(b);
  });
  document.addEventListener("pointerout", (e) => {
    if (!anchor || e.pointerType === "touch" || (!anchor.contains(e.target) && !tip.contains(e.target))) return;
    if (anchor.contains(e.relatedTarget) || tip.contains(e.relatedTarget) || anchor.matches(":focus-visible")) return;
    if (tip.hidden) hide();
    else leave = setTimeout(hide, 120);  // 단추와 이름표 사이를 건널 수 있게 한다
  });
  document.addEventListener("focusin", (e) => {
    const b = button(e.target);
    if (b?.matches(":focus-visible")) offer(b);
  });
  document.addEventListener("focusout", (e) => {
    if (e.target === anchor && !anchor.matches(":hover")) hide();
  });
  for (const type of ["pointerdown", "click"]) document.addEventListener(type, (e) => {
    pressed = button(e.target);
    hide();
  }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && (!document.querySelector("dialog[open]") || pressed?.closest("dialog[open]"))) pressed = null;
    if (e.key === "Escape") {
      if (anchor) pressed = anchor;
      hide();
    }
  }, true);
  document.addEventListener("scroll", () => { if (anchor) position(); }, true);
  window.addEventListener("resize", () => { if (anchor) position(); });
  for (const type of ["resize", "scroll"]) window.visualViewport?.addEventListener(type, () => { if (anchor) position(); });
  hover.addEventListener("change", hide);
  return hide;
}

/** 곰이 하는 말. 그림은 꾸밈이라 읽어 주지 않고, 말은 글로 읽힌다. */
export const talk = (how, ...say) => h("div", { class: "talk" }, h("p", { class: "bubble" }, ...say), h("img", { src: `assets/bear-${how}.png`, alt: "", decoding: "sync" }));

/** 닫는 따옴표와 조사 사이에서 줄이 바뀌지 않게 붙인다. */
export const glue = (text) => text.replace(/([’”」』)\]])(?=[가-힣])/g, "$1\u2060");

const NS = "http://www.w3.org/2000/svg";
export function s(tag, props = {}, ...kids) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(props)) if (v !== null && v !== undefined && v !== false) el.setAttribute(k, v);
  el.append(...kids.flat());
  return el;
}

export const icon = (name) => s("svg", { "aria-hidden": "true", class: "ic" }, s("use", { href: `#i-${name}` }));

const LOCAL = ["127.0.0.1", "localhost"].includes(location.hostname);

async function call(path, options) {
  let res;
  try {
    res = await fetch(`/api/${path}`, { ...options, headers: { "X-Doejipi": "1", "Content-Type": "application/json" } });
  } catch {
    throw new Error(`${NAME}에 연결하지 못했습니다. ${LOCAL ? "터미널에서 다시 켠 뒤 새로고침해" : "인터넷 연결을 확인한 뒤 다시 눌러"} 주세요.`);
  }
  if (res.ok) return res;
  const data = await res.json().catch(() => ({})); // 서버에 닿기 전에 막히면 글로 온다
  throw Object.assign(new Error(data.error || "요청을 처리하지 못했습니다."), { rows: data.rows, block: data.block, opinions: data.opinions });
}

/** 실패하면 화면에 그대로 보일 문장을 던진다. 값 표처럼 줄마다 이유가 오면 rows에 담는다. */
export async function api(path, options = {}) {
  return (await call(path, options)).json();
}

export const post = (path, body) => api(path, { method: "POST", body: JSON.stringify(body) });

/** 공개 서버가 한 줄씩 보내는 답. 받지 않으면 이유를 던진다. */
export async function lines(path, body) {
  const res = await call(path, { method: "POST", body: JSON.stringify(body) });
  return (async function* () {
    const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
    try {
      for (let rest = ""; ;) {
        const { value, done } = await reader.read();
        if (done) return;
        const parts = (rest + value).split("\n");
        rest = parts.pop();
        for (const x of parts) yield JSON.parse(x);
      }
    } finally {
      reader.cancel().catch(() => {});
    }
  })();
}

/** 공개 서버는 작업을 들고 있지 않아서 지금 상태를 함께 보낸다. */
export const carried = (run, body) => ({ ...body, file: run.state, example: run.replay, consent: true, lessons: run.lessons });

/** 지금 보는 원고에 시키고 답을 바로 받는 일. */
export const ask = (run, what, body) => app.config.public ? post(`runs/now/${what}`, carried(run, body)) : post(`runs/${run.id}/${what}`, body);

/** 누르면 복사하고, 복사했다고 잠시 알린다. */
export function copyButton(label, text, props = {}, done = () => {}) {
  const say = h("span", {}, label);
  const b = h("button", { type: "button", class: "btn line", ...props, onclick: async () => {
    try {
      await navigator.clipboard.writeText(text());
      say.textContent = "복사했습니다";
      done();
    } catch {
      say.textContent = "복사하지 못했습니다. 글을 직접 골라 복사해 주세요";
    }
    setTimeout(() => (say.textContent = label), 2400);
  } }, icon("copy"), say);
  return b;
}
