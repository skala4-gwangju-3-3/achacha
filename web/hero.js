// 첫 화면의 예시. 돋보기 하나가 원고를 훑고, 멈춘 자리의 판단을 옆에 보여 준다.
// 곰은 돋보기가 움직이는 동안 원고를 읽고, 멈춘 자리에서 자세를 바꿔 까닭을 말한다. 멈추기 전까지 되풀이한다.
// 돋보기는 불투명한 긴 자다. 원고의 세 줄을 온전히 덮고, 가운데 줄에서 낱말 단위로 잘라 키워 보인다.
import { LINES, PAGE, STOPS } from "./hero-map.js";

const SVG = "http://www.w3.org/2000/svg";
const MARKED = "assets/page-marked.svg";
const ZOOM = 2.2;
const RULER = { x: 14, w: 448, pad: 18 };  // 돋보기의 왼쪽 끝, 폭, 안쪽 여백(원고 그림의 좌표). 글과 표의 폭을 모두 덮는다
const NAMES = { glow: "glow", line: "strike", fill: "word", dots: "dots", wash: "wash" };
const $ = (id) => document.getElementById(id);
const view = $("trace-view"), sheet = $("trace-sheet"), list = $("trace-stops"), play = $("trace-play");
const rows = [...list.children];
const say = $("trace-say"), bear = $("trace-bear");
const help = $("help-dialog");
const BEAR = (pose) => `assets/hero-${pose}.png`;
const NEXT = "승인하시면 이 두 곳만|워드 파일에 들어가요.";  // 한 바퀴를 돈 뒤에 하는 말. |는 줄을 나눌 구절 사이에만 넣는다
const PAUSE = { first: 2400, stop: 2200, end: 2800, idle: 12000 };  // 멈춘 자리에서 말풍선을 읽을 시간, 손을 뗀 뒤 다시 움직이기까지
for (const pose of ["read", "found", "point", "good"]) new Image().src = BEAR(pose);  // 바꿔 끼울 때 깜박이지 않게 미리 받는다
const still = matchMedia("(prefers-reduced-motion: reduce)");
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

const at = { x: STOPS[0].x, y: STOPS[0].y, pan: 0 };  // x, y는 원고 그림의 좌표, pan은 원고를 위로 민 화면 거리
let size = { s: 1, top: 40 };
let now = 0, aim = 0, lens = null, scrap = null, print = null, moving = 0, telling = null, shown = true;
let quiet = false, idle = null;  // quiet: 사용자가 멈췄거나 원고를 넣는 중이라 저절로 다시 움직이지 않는다

// --- 원고 위의 표시 ---

const marks = document.createElementNS(SVG, "svg");
marks.setAttribute("viewBox", `0 0 ${PAGE.w} ${PAGE.h}`);
marks.setAttribute("class", "trace-marks");
marks.setAttribute("aria-hidden", "true");
for (const stop of STOPS) {
  const g = document.createElementNS(SVG, "g");
  for (const [how, d] of stop.marks) {
    const p = document.createElementNS(SVG, "path");
    p.setAttribute("d", d);
    p.setAttribute("class", NAMES[how]);
    g.append(p);
  }
  marks.append(g);
}
sheet.append(marks);

function see(i, on = true) {
  rows[i].classList.toggle("trace-seen", on);
  marks.children[i].classList.toggle("trace-seen", on);
}
const seeAll = (on = true) => STOPS.forEach((_, i) => see(i, on));

/** 멈춘 자리에서 그 판단까지 원고 옆에 긋는 선. */
function tie() {
  const line = $("trace-line"), all = $("trace").getBoundingClientRect();
  const on = now >= 0 && getComputedStyle(line).display !== "none";
  line.classList.toggle("on", on);
  if (!on) return;
  const page = sheet.getBoundingClientRect(), row = rows[now].firstElementChild.getBoundingClientRect();
  const x0 = page.right - all.left, x1 = row.left - all.left, y1 = row.top - all.top + row.height / 2, from = page.top - all.top + at.y * size.s, y0 = Math.abs(from - y1) < 8 ? y1 : from;  // 거의 나란하면 곧게 긋는다
  const mid = (x0 + x1) / 2, r = Math.min(8, Math.abs(y1 - y0) / 2, (x1 - x0) / 2), dir = Math.sign(y1 - y0);
  line.firstElementChild.setAttribute("d", `M${x0} ${y0}H${mid - r}Q${mid} ${y0} ${mid} ${y0 + r * dir}V${y1 - r * dir}Q${mid} ${y1} ${mid + r} ${y1}H${x1}`);
}

const again = (el, name) => { el.classList.remove(name); void el.offsetWidth; el.classList.add(name); };

/** 곰의 자세와 말풍선을 함께 바꾼다. 할 말이 없으면 읽는 중이라는 점 셋을 보인다. */
function speak(pose, text = "") {
  const key = `${pose}|${text}`;
  if (say.dataset.now === key) return;
  say.dataset.now = key;
  if (bear.getAttribute("src") !== BEAR(pose)) {
    bear.src = BEAR(pose);
    again(bear, "pose-in");
  }
  if (text) {
    const line = document.createElement("span");
    for (const part of text.split("|")) {
      const phrase = document.createElement("span");
      phrase.className = "phrase";
      phrase.textContent = part;
      if (line.firstChild) line.append(" ");
      line.append(phrase);
    }
    say.replaceChildren(line);
  } else {
    const dots = document.createElement("span");
    dots.className = "dots";
    dots.setAttribute("role", "img");
    dots.setAttribute("aria-label", "원고를 읽는 중");
    dots.append(...[0, 1, 2].map(() => document.createElement("i")));
    say.replaceChildren(dots);
  }
  again(say, "say-in");
}
const speakOf = (i) => speak(rows[i].dataset.pose, rows[i].dataset.say);

function mark(i) {
  now = i;
  rows.forEach((li, k) => li.firstElementChild.setAttribute("aria-current", String(k === i)));
  tie();
  if (i < 0) return;
  see(i);
  speakOf(i);
  lens?.setAttribute("aria-valuenow", String(i + 1));
  lens?.setAttribute("aria-valuetext", `${rows[i].innerText.replace(/\s+/g, " ")}. ${rows[i].dataset.say.replaceAll("|", " ")}`);
}

// --- 자리 잡기 ---

function measure() {
  const w = sheet.clientWidth;
  if (!w) return;
  size = { s: w / PAGE.w, top: parseFloat(getComputedStyle(view).getPropertyValue("--top")) };  // 세 칸의 윗선은 style.css 한 곳에서 정한다
  put();
}

const panMax = () => Math.max(0, PAGE.h * size.s + size.top * 2 - view.clientHeight);
const panFor = (y) => clamp(y * size.s + size.top - view.clientHeight * 0.46, 0, panMax());

const middle = (l) => (l[0] + l[1]) / 2;
const nearest = (y) => LINES.reduce((a, b) => (Math.abs(middle(b) - y) < Math.abs(middle(a) - y) ? b : a));

/** 덮을 위와 아래. 줄과 줄 사이에서는 부드럽게 잇는다. */
function cover(y) {
  const i = clamp(LINES.findIndex((l) => middle(l) >= y), 1, LINES.length - 1), a = LINES[y > middle(LINES.at(-1)) ? LINES.length - 1 : i - 1], b = LINES[i];
  const k = a === b ? 0 : clamp((y - middle(a)) / (middle(b) - middle(a)), 0, 1);
  return [a[2] + (b[2] - a[2]) * k, a[3] + (b[3] - a[3]) * k];
}

/** x에 가장 가까운 낱말에서 시작해 들어가는 만큼 양옆의 낱말을 더한 폭. */
function phrase(words, x, room) {
  const gap = (w) => Math.max(w[0] - x, x - w[1], 0);
  let i = words.reduce((a, w, n) => (gap(w) < gap(words[a]) ? n : a), 0), j = i;
  for (;;) {
    const left = i > 0 && words[j][1] - words[i - 1][0] <= room, right = j < words.length - 1 && words[j + 1][1] - words[i][0] <= room;
    if (!left && !right) return [words[i][0], words[j][1]];
    if (left && (!right || x - words[i - 1][0] <= words[j + 1][1] - x)) i -= 1; else j += 1;
  }
}

function put() {
  const { s, top } = size;
  sheet.style.transform = `translate3d(0, ${top - at.pan}px, 0)`;
  if (!lens) return;
  const [y0, y1] = cover(at.y), w = Math.round(RULER.w * s), h = Math.round((y1 - y0) * s), sharp = clamp(devicePixelRatio || 1, 1, 2);
  Object.assign(lens.style, { width: `${w}px`, height: `${h}px`, transform: `translate(${RULER.x * s}px, ${y0 * s}px)` });
  if (scrap.width !== w * sharp || scrap.height !== h * sharp) Object.assign(scrap, { width: w * sharp, height: h * sharp });
  const line = nearest(at.y), stop = STOPS.find((p) => nearest(p.y) === line && Math.abs(p.x - at.x) < 80), room = RULER.w - RULER.pad * 2;
  const [a, b] = stop?.show ?? phrase(line[4], at.x, room / ZOOM), W = b - a + 1.6, zoom = Math.min(ZOOM, room / W);  // 표의 줄은 이름부터 값까지 보인다
  const above = { fix: 10, source: 0.8 }[stop?.kind ?? (STOPS.some((p) => p.kind === "fix" && nearest(p.y) === line) ? "fix" : "")] ?? 3, t = line[0] - above, H = line[1] + 3.5 - t;
  const k = print.width / (PAGE.w + PAGE.edge * 2), z = s * zoom * sharp, pen = scrap.getContext("2d");
  pen.clearRect(0, 0, scrap.width, scrap.height);
  pen.drawImage(print, (a - 0.8 + PAGE.edge) * k, (t + PAGE.edge) * k, W * k, H * k, (scrap.width - W * z) / 2, (scrap.height - H * z) / 2, W * z, H * z);
}

function go(i, ms) {
  aim = i;
  cancelAnimationFrame(moving);
  const from = { ...at }, to = { x: STOPS[i].x, y: STOPS[i].y, pan: panFor(STOPS[i].y) };
  if (still.matches || !ms) {
    Object.assign(at, to);
    put();
    mark(i);
    return Promise.resolve();
  }
  $("trace-line").classList.remove("on");
  if (telling) speak("read");
  return new Promise((done) => {
    let t = 0, last = performance.now();
    const step = (time) => {
      if (help.open) { last = time; moving = requestAnimationFrame(step); return; }
      t = Math.min(1, t + Math.min(time - last, telling ? 50 : 250) / ms);  // 처음 보여 줄 때는 끊겨도 건너뛰지 않는다
      last = time;
      const k = t < 0.5 ? 4 * t ** 3 : 1 - (-2 * t + 2) ** 3 / 2;
      for (const a of ["x", "y", "pan"]) at[a] = from[a] + (to[a] - from[a]) * k;
      put();
      if (t < 1) moving = requestAnimationFrame(step);
      else { mark(i); done(); }
    };
    moving = requestAnimationFrame(step);
  });
}

// --- 저절로 보여 주기 ---

/** 화면에 보이는 동안만 흐르는 시간. */
const rest = (ms, mine) => new Promise((done) => {
  const tick = () => {
    if (mine.off) return;
    if (shown && !document.hidden && !help.open) ms -= 100;
    if (ms <= 0) done(); else setTimeout(tick, 100);
  };
  tick();
});

async function tell() {
  stop();
  const mine = (telling = { off: false });
  clearIdle();
  play.textContent = "멈추기";
  $("trace").classList.add("trace-live");
  for (;;) {  // 멈추기 전까지 되풀이한다
    list.classList.add("trace-waiting");
    seeAll(false);
    mark(-1);
    for (let i = 0; i < STOPS.length; i++) {
      const far = Math.hypot(STOPS[i].x - at.x, STOPS[i].y - at.y);
      await go(i, clamp(far * 3.2, 700, 1700));
      if (mine.off) return;
      await rest(i === 0 ? PAUSE.first : PAUSE.stop, mine);
      if (mine.off) return;
    }
    list.classList.remove("trace-waiting");
    speak("good", NEXT);
    await rest(PAUSE.end, mine);
    if (mine.off) return;
  }
}

function stop() {
  if (telling) telling.off = true;
  telling = null;
  cancelAnimationFrame(moving);
  list.classList.remove("trace-waiting");
  $("trace").classList.remove("trace-live");
  seeAll();
  play.textContent = "다시 보기";
}

/** 손을 뗀 뒤 한동안 아무것도 하지 않으면 다시 움직인다. 사용자가 멈췄거나 원고를 넣는 중이면 그대로 둔다. */
function clearIdle() {
  if (idle) idle.off = true;
  idle = null;
}

async function later() {
  clearIdle();
  if (quiet || still.matches) return;
  const mine = (idle = { off: false });
  await rest(PAUSE.idle, mine);
  if (!mine.off && !telling && !quiet && !still.matches) tell();
}

/** 가던 길을 멈추면 가려던 자리에 마저 가서 그 자리의 말을 한다. */
const halt = () => { quiet = true; clearIdle(); stop(); go(aim, 260); };
const step = (i) => { stop(); go(clamp(i, 0, STOPS.length - 1), 520); later(); };

rows.forEach((li, i) => li.firstElementChild.addEventListener("click", () => step(i)));
play.addEventListener("click", () => { if (telling) halt(); else { quiet = false; tell(); } });
$("form").addEventListener("focusin", () => (telling ? halt() : (quiet = true, clearIdle())));  // 원고와 피드백을 넣는 동안 옆에서 움직이지 않는다

// --- 렌즈 ---

function hold(e) {
  if (e.button) return;
  e.preventDefault();
  stop();
  lens.focus({ preventScroll: true });
  lens.setPointerCapture(e.pointerId);
  let px = e.clientX, py = e.clientY, last = performance.now(), frame = 0;
  const box = () => view.getBoundingClientRect();
  const gap = { x: px - box().left - (sheet.offsetLeft + at.x * size.s), y: py - box().top - (size.top - at.pan + at.y * size.s) };
  const loop = (time) => {
    const b = box(), dt = Math.min(time - last, 50);
    last = time;
    if (help.open) { frame = requestAnimationFrame(loop); return; }
    // 끝으로 끌면 원고가 따라 움직인다
    const push = (v, all) => {
      const edge = Math.max(44, all * 0.14);
      return clamp(v < edge ? (v - edge) / edge : v > all - edge ? (v - all + edge) / edge : 0, -1, 1) * dt * 0.7;
    };
    at.pan = clamp(at.pan + push(py - b.top, view.clientHeight), 0, panMax());
    at.x = clamp((px - b.left - gap.x - sheet.offsetLeft) / size.s, 0, PAGE.w);
    at.y = clamp((py - b.top - gap.y - size.top + at.pan) / size.s, middle(LINES[0]), middle(LINES.at(-1)));
    put();
    const line = nearest(at.y), near = STOPS.findIndex((p) => nearest(p.y) === line && Math.abs(p.x - at.x) < 80);
    if (near !== now) mark(near);
    if (near >= 0) aim = near;
    frame = requestAnimationFrame(loop);
  };
  const move = (ev) => { px = ev.clientX; py = ev.clientY; };
  const drop = () => {
    cancelAnimationFrame(frame);
    lens.removeEventListener("pointermove", move);
    later();
    if (now >= 0) return go(now, 220);
    at.y = middle(nearest(at.y));  // 줄 사이에 놓아도 가까운 줄에 맞춘다
    put();
  };
  lens.addEventListener("pointermove", move);
  lens.addEventListener("lostpointercapture", drop, { once: true });
  frame = requestAnimationFrame(loop);
}

const KEYS = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };
function key(e) {
  const i = e.key in KEYS ? aim + KEYS[e.key] : e.key === "Home" ? 0 : e.key === "End" ? STOPS.length - 1 : null;
  if (i === null) return;
  e.preventDefault();
  step(i);
}

function build(picture) {
  print = document.createElement("canvas");  // 벡터 그림을 매번 다시 그리지 않게 한 번 찍어 둔다
  print.width = picture.naturalWidth;
  print.height = picture.naturalHeight;
  print.getContext("2d").drawImage(picture, 0, 0);
  lens = document.createElement("div");
  lens.className = "trace-lens";
  for (const [k, v] of Object.entries({ role: "slider", tabindex: "0", "aria-label": "원고를 훑는 돋보기. 화살표로 다음 자리", "aria-valuemin": "1", "aria-valuemax": String(STOPS.length) })) lens.setAttribute(k, v);
  scrap = document.createElement("canvas");
  scrap.setAttribute("aria-hidden", "true");
  lens.append(scrap);
  sheet.append(lens);
  lens.addEventListener("pointerdown", hold);
  lens.addEventListener("keydown", key);
}

const loaded = (src) => new Promise((ok, no) => Object.assign(new Image(), { onload() { ok(this); }, onerror: no, src }));

seeAll();
measure();
new ResizeObserver(() => { measure(); at.pan = panFor(at.y); put(); tie(); }).observe(view);
new IntersectionObserver(([e]) => { shown = e.isIntersecting; }).observe(view);
try {
  // 그림이 없어도 원고 위의 표시와 옆의 판단은 이미 보인다. 있으면 돋보기를 얹는다
  const [picture] = await Promise.all([loaded(MARKED), loaded("assets/page.svg")]);
  build(picture);
  measure();
  mark(0);
  play.hidden = false;
  if (quiet || still.matches) stop();
  else if (help.open) help.addEventListener("close", () => { if (!help.open && !quiet && !still.matches) tell(); }, { once: true });
  else tell();
} catch {
  mark(0);
}
