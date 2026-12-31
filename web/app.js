// 첫 화면: 원고와 피드백을 받아 작업 화면으로 넘긴다.
import { $, api, app, h, lines, post } from "./common.js";
import { updateHelp } from "./help.js";
import { lessons } from "./lessons.js";
import { openRun } from "./work.js";

// --- 첫 화면 ---

let file = null, fileError = "";
const DOCX_ONLY = "워드 파일(.docx)만 받습니다.";
const countFormat = new Intl.NumberFormat("ko-KR");

function updateFeedback(submit = false) {
  const field = $("feedback"), count = $("feedback-count"), error = $("feedback-error");
  const max = app.config.max_feedback_chars, size = Array.from(field.value).length;
  const show = Boolean(max && size > max * 0.8), over = Boolean(max && size > max);
  $("feedback-meta").hidden = !show;
  count.textContent = show ? `${countFormat.format(size)} / ${countFormat.format(max)}자` : "";
  count.classList.toggle("over", over);
  if (submit && over) error.replaceChildren(
    h("span", { class: "phrase" }, `피드백이 ${countFormat.format(max)}자를 넘습니다.`), " ",
    h("span", { class: "phrase" }, "나눠서 올려 주세요."),
  );
  if (!over) error.textContent = "";
  if (error.textContent) field.setAttribute("aria-invalid", "true");
  else field.removeAttribute("aria-invalid");
  if (show) field.setAttribute("aria-describedby", error.textContent ? "feedback-error feedback-count" : "feedback-count");
  else field.removeAttribute("aria-describedby");
  return over;
}

function formatError(name) {
  if (/\.docx$/i.test(name)) return "";
  if (/\.pdf$/i.test(name)) return `${DOCX_ONLY} PDF는 워드 원본을 올려 주세요.`;
  if (/\.hwpx?$/i.test(name)) return `${DOCX_ONLY} 한글 파일은 워드 형식으로 저장한 뒤 올려 주세요.`;
  return DOCX_ONLY;
}

function takeFile(f) {
  fileError = f ? sizeError(f) || formatError(f.name) : "";
  const input = $("file"), invalid = Boolean(fileError);
  if (invalid) input.value = "";
  input.setAttribute("aria-describedby", invalid ? "drop-help form-error" : "drop-help");
  if (invalid) input.setAttribute("aria-invalid", "true");
  else input.removeAttribute("aria-invalid");
  file = !invalid && f ? f : null;
  $("drop-name").textContent = file ? file.name : "원고 고르기";
  // 채운 단추는 하나만 둔다. 원고를 고르면 시작 단추가 그 자리를 받는다
  $("submit").className = `btn ${file ? "main" : "line"}`;
  $("example").className = `btn ${file ? "line" : "main"}`;
  showError(fileError);
}

function showError(text) {
  if (text) clearConsentError();
  $("form-error").textContent = text;
  $("form-error").hidden = !text;
}

function clearConsentError() {
  $("consent-error").textContent = "";
  $("consent").removeAttribute("aria-invalid");
  $("consent").removeAttribute("aria-describedby");
}

function showConsentError(text) {
  showError("");
  const check = $("consent");
  $("consent-error").textContent = text;
  check.setAttribute("aria-invalid", "true");
  check.setAttribute("aria-describedby", "consent-error");
  check.focus();
}

/** 받는 크기는 서버가 정한다. 넘었을 때만 말한다. */
function sizeError(f, more = 0) {
  const most = app.config.max_mb;
  return most && f.size > (most + more) * 1024 * 1024 ? `파일이 너무 큽니다. ${most}MB까지 받습니다.` : "";
}

function readBase64(f) {
  return new Promise((ok, no) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(",", 2)[1] || "");
    r.onerror = () => no(new Error("파일을 읽지 못했습니다. 다시 골라 주세요."));
    r.readAsDataURL(f);
  });
}

/** 원고를 맡기고 작업 화면을 연다. */
async function begin(path, body) {
  showError("");
  clearConsentError();
  const buttons = [$("example"), $("submit")];
  buttons.forEach((b) => (b.disabled = true));
  try {
    if (app.config.public) return openRun(null, await lines(path, body));
    const { id } = await post(path, body);
    openRun(id);
  } catch (e) {
    showError(e.message);
  } finally {
    buttons.forEach((b) => (b.disabled = false));
  }
}

/** 이어하기 파일을 연다. 첫 화면에서 파일을 고르면 부른다. 동의는 첫 화면의 칸을 그대로 쓴다. */
export async function openResume(f) {
  if (!f) return;
  const error = sizeError(f, app.config.public ? 0.3 : 1);  // 원고에 기록이 더해져 조금 크다
  if (error) return showError(error);
  if (!$("consent").checked) return showConsentError(`이어서 풀 때 원고와 피드백을 ${app.config.sends_to}로 보냅니다. 동의한 뒤 다시 골라 주세요.`);
  try {
    await begin("runs/open", { file: await readBase64(f), consent: true });
  } catch (e) {
    showError(e.message);
  }
}

$("form").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (updateFeedback(true)) return $("feedback").focus();
  if (!file) return showError(fileError || "원고를 먼저 골라 주세요.");
  const error = sizeError(file);
  if (error) return showError(error);
  if (!$("consent").checked) return showConsentError(`원고와 피드백을 ${app.config.sends_to}로 보내는 데 동의해야 시작할 수 있습니다.`);
  const feedback = $("feedback").value;
  try {
    begin("runs", { name: file.name, file: await readBase64(file), feedback, consent: true, lessons: lessons() });
  } catch (err) {
    showError(err.message);
  }
});
$("file").addEventListener("change", (e) => takeFile(e.target.files[0]));
$("feedback").addEventListener("input", () => updateFeedback());
$("consent").addEventListener("change", (e) => { if (e.target.checked) clearConsentError(); });
$("resume-file").addEventListener("change", async (e) => {
  await openResume(e.target.files[0]);
  e.target.value = "";  // 같은 파일을 다시 골라도 열리게 한다
});
$("example").addEventListener("click", () => begin("runs", { example: true }));
for (const type of ["dragover", "dragleave", "drop"]) {
  $("drop").addEventListener(type, (e) => {
    e.preventDefault();
    $("drop").classList.toggle("over", type === "dragover");
    if (type === "drop") {
      $("file").value = "";
      takeFile(e.dataTransfer.files[0]);
    }
  });
}

app.config = await api("config").catch((e) => {
  showError(e.message);
  return {};
});
updateFeedback();
// 서버에 키가 없으면 예시만 볼 수 있다. 눌러도 안 되는 칸은 보이지 않는다
$("form").hidden = $("resume").hidden = Boolean(app.config.needs_key);
$("only-example").hidden = $("steps").hidden = !app.config.needs_key;
if (app.config.public) {
  $("public-note").hidden = false;
  $("only-example-how").textContent = "내 원고로 해 보려면 내려받아 README의 「내 원고로 실행하기」를 따라 주세요.";
  $("help-erase").textContent = "공개 서버는 한 가지 일을 마칠 때마다 원고와 기록을 지웁니다. 이어서 할 내용은 이 창에만 남고, 창을 닫으면 사라집니다.";
}
const destination = `원고와 피드백이 ${app.config.sends_to}로 보내집니다.`;
$("consent-text").replaceChildren(
  h("span", { textContent: destination }), " ",
  h("span", {}, h("span", { class: "phrase", textContent: "다른 사람의 개인정보가 없는지 확인했고," }), " ",
    h("span", { class: "phrase", textContent: "보내는 데 동의합니다." })),
);
$("example").hidden = !app.config.example;
updateHelp();
