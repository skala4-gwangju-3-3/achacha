import pytest

from conftest import DESKTOP, PHONE
from helpers import MANUSCRIPT, expect

pytestmark = pytest.mark.e2e
SIZES = [(*DESKTOP, "reduce"), (768, 1024, "reduce"), (*PHONE, "reduce")]
DESKTOPS = [SIZES[0], (1280, 720, "reduce")]


@pytest.mark.parametrize("server", ["fake"], indirect=True)
@pytest.mark.parametrize("ui", [*SIZES, DESKTOPS[1]], indirect=True, ids=["1512", "768", "390", "1280"])
def test_home_layout(ui):
    page, _ = ui
    expect(page.get_by_role("img", name="아차차", exact=True)).to_be_visible()
    expect(page.get_by_role("heading", name="교수님 피드백, 놓친 곳 없이")).to_be_visible()
    expect(page.get_by_role("button", name="예시로 먼저 보기")).to_be_visible()
    for selector in ("#drop", "#feedback", "#consent", "#submit"):
        expect(page.locator(selector)).to_be_visible()
    if page.viewport_size["width"] >= 1280:
        assert page.evaluate("document.scrollingElement.scrollHeight === innerHeight"), "첫 화면이 세로로 넘칩니다"
        for selector in (".start-brand .logo", "#start-title", "#example", "#drop", "#feedback", "#consent", "#submit"):
            expect(page.locator(selector)).to_be_in_viewport(ratio=1)


# offset 체인을 합산해 등장 애니메이션과 곰의 가벼운 상하 변환은 제외한다.
SPEECH = """(ms) => new Promise(resolve => {
  const bubble = document.querySelector('#trace-say'), bear = document.querySelector('#trace-bear');
  const layout = e => {
    let x = 0, y = 0;
    for (let n = e; n; n = n.offsetParent) { x += n.offsetLeft; y += n.offsetTop; }
    return [x, y, e.offsetWidth, e.offsetHeight];
  };
  const words = new Set(), poses = new Set(), places = new Set(), start = performance.now();
  const sample = () => {
    words.add(bubble.innerText.trim());
    poses.add(bear.getAttribute('src'));
    places.add(JSON.stringify([layout(bubble), layout(bear)]));
    if (performance.now() - start < ms) requestAnimationFrame(sample);
    else resolve({words: [...words], poses: [...poses], places: [...places]});
  };
  sample();
})"""


@pytest.mark.parametrize("ui", [(*DESKTOP, "no-preference")], indirect=True)
def test_bear_cycles_pauses_and_resumes(ui):
    page, _ = ui
    play = page.locator("#trace-play")
    expect(play).to_have_text("멈추기")
    cycle = page.evaluate(SPEECH, 22000)
    assert len([s for s in cycle["words"] if s]) >= 6, cycle
    assert len(cycle["poses"]) >= 3, cycle
    assert len(cycle["places"]) == 1, cycle
    play.click()
    expect(play).to_have_text("다시 보기")
    # 이동 중 멈추면 돋보기가 가던 자리에 안착한 뒤 5초 동안 관찰한다.
    expect(page.locator("#trace-stops [aria-current='true']")).to_have_count(1)
    paused = page.evaluate(SPEECH, 5000)
    assert all(len(paused[k]) == 1 for k in ("words", "poses", "places")), paused
    play.click()
    expect(play).to_have_text("멈추기")
    page.wait_for_function("""old => document.querySelector('#trace-say').innerText.trim() !== old""", arg=paused["words"][0])


def test_bear_reduced_motion_does_not_autoplay(ui):
    page, _ = ui
    expect(page.locator("#trace-bear")).to_be_visible()
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    stopped = page.evaluate(SPEECH, 5000)
    assert all(len(stopped[k]) == 1 for k in ("words", "poses", "places")), stopped
    assert stopped["words"][0]


# DOM의 구절 개수가 아닌 실제로 그려진 줄을 Range로 읽는다.
LINES = r"""el => {
  const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), lines = new Map();
  while (w.nextNode()) {
    const node = w.currentNode;
    for (const word of node.data.matchAll(/\S+/g)) {
      const range = new Range();
      range.setStart(node, word.index);
      range.setEnd(node, word.index + word[0].length);
      const rects = [...range.getClientRects()].filter(r => r.width);
      if (rects.length !== 1) throw Error(`낱말이 갈라졌습니다: ${word[0]}`);
      const y = Math.round(rects[0].top);
      (lines.get(y) || lines.set(y, []).get(y)).push(word[0]);
    }
  }
  return [...lines.values()].map(words => words.join(' '));
}"""


@pytest.mark.parametrize("server", ["fake"], indirect=True)
@pytest.mark.parametrize("ui", DESKTOPS, indirect=True, ids=["1512", "1280"])
def test_sentence_wrapping(ui):
    page, _ = ui
    consent = page.locator("#consent-text")
    expect(consent).to_contain_text("보내는 데 동의합니다.")
    assert page.locator(".trace-ask > span:last-child").evaluate(LINES) == [
        "분석 인원이 표와 본문이 다릅니다.", "표에 맞추세요.",
    ]
    assert consent.evaluate(LINES) == [
        "원고와 피드백이 OpenAI로 보내집니다.",
        "다른 사람의 개인정보가 없는지 확인했고, 보내는 데 동의합니다.",
    ]


@pytest.mark.parametrize("ui", SIZES, indirect=True, ids=["1512", "768", "390"])
def test_help_esc_restores_focus(ui):
    page, audit = ui
    help_button, dialog = page.locator("#help"), page.locator("#help-dialog")
    help_button.click()
    expect(dialog).to_be_visible()
    audit.checkpoint()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(help_button).to_be_focused()


@pytest.mark.parametrize("server", ["fake"], indirect=True)
def test_intake_requires_manuscript_and_consent(ui):
    page, audit = ui
    submit, consent = page.locator("#submit"), page.locator("#consent")
    submit.click()
    expect(page.locator("#form-error")).to_have_text("원고를 먼저 골라 주세요.")
    assert audit.posts == []
    page.locator("#file").set_input_files(MANUSCRIPT)
    expect(page.locator("#drop-name")).to_have_text(MANUSCRIPT.name)
    submit.click()
    error = page.locator("#consent-error")
    expect(error).to_contain_text("동의해야 시작할 수 있습니다.")
    expect(error).to_be_visible()
    expect(page.locator("#form-error")).to_be_hidden()
    expect(consent).to_have_attribute("aria-describedby", "consent-error")
    expect(consent).to_be_focused()
    assert error.evaluate("""e => {
      const label = document.querySelector('.consent').getBoundingClientRect();
      const box = e.getBoundingClientRect();
      return box.top >= label.bottom && box.top - label.bottom <= 16 && box.left < label.right;
    }"""), "동의 안내가 체크 상자 곁에 있지 않습니다"
    consent.check()
    expect(error).to_be_empty()
    assert audit.posts == []


@pytest.mark.parametrize("server", ["fake"], indirect=True)
@pytest.mark.parametrize(("extension", "extra"), [
    ("txt", ""),
    ("hwp", " 한글 파일은 워드 형식으로 저장한 뒤 올려 주세요."),
    ("hwpx", " 한글 파일은 워드 형식으로 저장한 뒤 올려 주세요."),
    ("pdf", " PDF는 워드 원본을 올려 주세요."),
])
def test_intake_rejects_non_word_immediately(ui, tmp_path, extension, extra):
    page, audit = ui
    file = page.locator("#file")
    file.set_input_files({"name": f"원고.{extension}", "mimeType": "application/octet-stream", "buffer": b"not Word"})
    expect(page.locator("#form-error")).to_have_text("워드 파일(.docx)만 받습니다." + extra)
    expect(file).to_have_attribute("aria-invalid", "true")
    assert file.evaluate("e => e.files.length") == 0
    page.locator("#submit").click()
    expect(page.locator("#form-error")).to_have_text("워드 파일(.docx)만 받습니다." + extra)
    if extension == "pdf":
        page.screenshot(path=tmp_path / "PDF_안내.png")
    assert audit.posts == []


@pytest.mark.parametrize("server", ["fake"], indirect=True)
@pytest.mark.parametrize("ui", [SIZES[0], SIZES[-1]], indirect=True, ids=["desktop", "phone"])
def test_intake_rejects_51mb_on_pick_and_drop(ui, tmp_path):
    page, audit = ui
    file, error = page.locator("#file"), page.locator("#form-error")
    big, size = tmp_path / "큰_원고.docx", 51 * 1024 * 1024
    message = "파일이 너무 큽니다. 50MB까지 받습니다."
    with big.open("wb") as out:
        out.truncate(size)
    try:
        file.set_input_files(big)
        expect(error).to_have_text(message)
        expect(error).to_be_visible()
        expect(file).to_have_attribute("aria-invalid", "true")
        assert file.evaluate("e => e.files.length") == 0
        page.screenshot(path=tmp_path / "파일_크기.png")
        file.set_input_files(MANUSCRIPT)
        expect(error).to_be_hidden()
        page.locator("#drop").evaluate("""(el, size) => {
          const data = new DataTransfer();
          data.items.add(new File([new ArrayBuffer(size)], '큰_원고.docx'));
          el.dispatchEvent(new DragEvent('drop', { dataTransfer: data, bubbles: true, cancelable: true }));
        }""", size)
        expect(error).to_have_text(message)
        expect(page.locator("#drop-name")).to_have_text("원고 고르기")
        page.locator("#submit").click()
        expect(error).to_have_text(message)
        assert not audit.posts
    finally:
        big.unlink(missing_ok=True)


def test_keyless_server_offers_example_only(ui):
    page, audit = ui
    expect(page.locator("#only-example")).to_contain_text("지금은 예시만 볼 수 있습니다.")
    expect(page.locator("#only-example")).to_be_visible()
    expect(page.get_by_role("heading", name="이렇게 진행됩니다")).to_be_visible()
    expect(page.locator("#example")).to_be_enabled()
    for selector in ("#drop", "#feedback", "#consent", "#submit", "#resume"):
        expect(page.locator(selector)).to_be_hidden()
    assert audit.posts == []
