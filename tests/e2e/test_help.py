"""사용 안내의 실제 렌더링과 첫 화면·작업 화면의 동작."""
import json
import re

import pytest

from conftest import DESKTOP, PHONE
from helpers import MANUSCRIPT, expect, key, opinion, settled, skip_example

pytestmark = pytest.mark.e2e


def boxes(page, *selectors):
    return [page.locator(s).bounding_box() for s in selectors]


SIZES = [(*DESKTOP, "reduce"), (1280, 720, "reduce"), (768, 1024, "reduce"), (*PHONE, "reduce")]


def within(outer, inner):
    return all(outer[axis] - 1 <= inner[axis] and inner[axis] + inner[size] <= outer[axis] + outer[size] + 1
               for axis, size in (("x", "width"), ("y", "height")))


def separated(a, b):
    return any(a[p] + a[s] <= b[p] + 1 or b[p] + b[s] <= a[p] + 1
               for p, s in (("x", "width"), ("y", "height")))


# 렌더링된 낱말의 세로 위치로 줄을 센다. 문단 하나가 한 줄인 경우는 제외한다.
TEXT_LINES = r"""elements => elements.map(e => {
  const lines = [], walker = document.createTreeWalker(e, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  for (let node; (node = walker.nextNode());) {
    for (const word of node.data.matchAll(/[^\s—]+/gu)) {
      range.setStart(node, word.index);
      range.setEnd(node, word.index + word[0].length);
      for (const rect of range.getClientRects()) {
        if (!rect.width || !rect.height) continue;
        let line = lines.find(line => Math.abs(line.top - rect.top) < 3);
        if (!line) lines.push(line = {top: rect.top, words: []});
        line.words.push(word[0]);
      }
    }
  }
  return lines.sort((a, b) => a.top - b.top).map(line => line.words);
})"""


def tooltip_for(page, control):
    before = control.bounding_box()
    control.hover()
    tooltip = page.locator(".button-tooltip")
    expect(tooltip).to_be_visible(timeout=1000)
    expect(tooltip).to_have_text(control.get_attribute("aria-label"))
    assert control.get_attribute("title") is None
    assert control.bounding_box() == before
    box = tooltip.bounding_box()
    assert within(dict(x=0, y=0, **page.viewport_size), box)
    assert separated(before, box)
    return box


@pytest.mark.parametrize("ui", SIZES, indirect=True, ids=["1512", "1280", "768", "390"])
def test_guide_tabs_steps_and_home_example_keep_their_places(ui, tmp_path):
    page, audit = ui
    help_button, dialog = page.locator("#help"), page.locator("#help-dialog")
    guide, screen, faq = (dialog.get_by_role("tab", name=name) for name in ("따라 하기", "화면 읽기", "궁금한 것"))
    prev, next_ = page.locator("#help-prev"), page.locator("#help-next")
    viewport = page.viewport_size
    mobile = viewport["width"] == PHONE[0]
    data = {"viewport": viewport, "tips": {}, "checks": []}
    if not mobile:
        help_button.evaluate("""e => {
          e.addEventListener('pointerover', () => {
            const start = performance.now();
            const observer = new MutationObserver(() => {
              if (document.querySelector('.button-tooltip:not([hidden])')) {
                window.helpDelay = performance.now() - start;
                observer.disconnect();
              }
            });
            observer.observe(document.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['hidden']});
          }, {once: true});
        }""")
        data["tips"]["home"] = tooltip_for(page, help_button)
        data["delay_ms"] = page.evaluate("window.helpDelay")
        assert 110 <= data["delay_ms"] <= 500
        page.screenshot(path=tmp_path / "이름표_처음.png")
    help_button.click()
    expect(page.locator(".button-tooltip:visible")).to_have_count(0)
    expect(guide).to_be_focused()
    frame = ("#help-dialog", "#help-title", "#help-close", ".help-tabs")
    pane = ("#help-prev", "#help-next", ".help-dots")
    common, nav = boxes(page, *frame), boxes(page, *pane)
    assert all(box and box["height"] > 0 for box in [*common, *nav])
    data["dialog"] = common[0]
    assert all(within(common[0], box) for box in [*common[1:], *nav])
    assert (common[0]["width"], common[0]["height"]) == (
        (366, 696) if mobile else (640, 736) if viewport["width"] == 768 else (880, 520))

    def check_panel(selector, *parts):
        panel = page.locator(selector)
        size = panel.bounding_box()
        assert within(common[0], size)
        assert separated(size, common[-1])
        for i, box in enumerate(boxes(page, *parts)):
            assert within(size, box), (selector, parts[i], size, box)
        if len(parts) > 1:
            a, b = boxes(page, parts[0], parts[1])
            assert separated(a, b), (selector, a, b)
        overflow = panel.evaluate("e => [e.scrollWidth - e.clientWidth, e.scrollHeight - e.clientHeight]")
        assert overflow == [0, 0], (selector, overflow)
        data["checks"].append([selector, overflow])

    guide.press("ArrowRight")
    expect(screen).to_be_focused()
    notes = page.locator("#help-screen")
    expect(notes.locator(".help-states dt")).to_have_text(["정할 차례", "확인할 차례", "내가 할 일", "끝난 것", "대기·멈춤"])
    if not mobile:
        assert all(len(lines) == 1 for lines in notes.locator(".help-states dd").evaluate_all(TEXT_LINES))
    expect(notes.locator("#help-legend li")).to_have_count(5)
    expect(notes.locator("#help-legend")).to_contain_text("새 값의 출처")
    assert all(len(lines) == 1 for lines in notes.locator("#help-legend li").evaluate_all(TEXT_LINES))
    assert len(notes.locator(".help-note .phrase").filter(has_text="반영하지 않기").evaluate_all(TEXT_LINES)[0]) == 1
    assert boxes(page, *frame) == common
    check_panel("#help-screen", ".help-map", ".help-screen-notes")
    page.screenshot(path=tmp_path / "화면_읽기.png")

    screen.press("ArrowRight")
    expect(faq).to_have_attribute("aria-selected", "true")
    expect(faq).to_be_focused()
    assert boxes(page, *frame) == common
    questions = page.locator(".help-questions button")
    answer = page.locator(".help-answer")
    expect(questions).to_have_count(8)
    assert all(len(lines) == 1 for lines in questions.locator(".help-question-no").evaluate_all(TEXT_LINES))
    expect(questions.first).to_have_attribute("aria-pressed", "true")
    expect(answer).to_contain_text("검사와 파일 만들기는 지금 실제로 합니다.")
    check_panel("#help-faq", ".help-questions", ".help-answer-wrap")
    page.screenshot(path=tmp_path / "궁금한_것.png")
    faq_racks = boxes(page, ".help-questions", ".help-answer-wrap", ".help-answer")
    config = page.request.get(audit.origin + "/api/config").json()
    orphans = []
    text_blocks = 0
    for i in range(8):
        chosen = questions.nth(i)
        chosen.click()
        expect(chosen).to_have_attribute("aria-pressed", "true")
        expect(answer.locator("article:visible h3")).to_have_text(re.sub(r"^\d\d", "", chosen.inner_text()).strip())
        assert boxes(page, *frame) == common
        assert boxes(page, ".help-questions", ".help-answer-wrap", ".help-answer") == faq_racks
        w, h = answer.evaluate("e => [e.scrollWidth - e.clientWidth, e.scrollHeight - e.clientHeight]")
        assert w == 0 and ((mobile and i == 1) or h == 0), (i, w, h)
        lines = answer.locator("article:visible :is(h3, p):visible").evaluate_all(TEXT_LINES)
        text_blocks += len(lines)
        orphans.extend((i + 1, block) for block in lines if len(block) > 1 and len(block[-1]) == 1)
        bear = page.locator(".help-faq-bear").bounding_box()
        if bear:
            assert separated(answer.locator("article:visible").bounding_box(), bear)
        if i == 1:
            expect(answer.locator("article:visible")).to_contain_text(f'{config["max_mb"]:,}MB')
            data["faq_answer_scroll"] = h
            page.screenshot(path=tmp_path / "궁금한_것_파일.png")
            if mobile:
                assert h > 0
                answer.focus()
                answer.press("End")
                page.wait_for_function("""() => {
                  const e = document.querySelector('.help-answer');
                  return e.scrollHeight - e.clientHeight - e.scrollTop <= 1;
                }""")
                page.screenshot(path=tmp_path / "궁금한_것_파일_아래.png")
        if i == 2:
            expect(answer.locator("article:visible")).to_contain_text(f'{config["max_feedback_chars"]:,}자')
            expect(answer.locator("article:visible")).to_contain_text(f'{config["max_opinions"]:,}개')
            assert answer.evaluate("e => e.scrollTop") == 0
        if i == 6:
            expect(answer.locator("article:visible")).to_contain_text(config["sends_to"])
    assert not orphans, orphans
    data.update(faq_orphans=len(orphans), faq_text_blocks=text_blocks)
    faq.press("Home")
    expect(guide).to_be_focused()

    def step(number):
        active = '.help-scene[aria-hidden="false"]'
        expect(dialog.locator(f"{active} .help-count")).to_have_text(f"{number}/5")
        expect(dialog.get_by_role("button", name=f"{number}단계")).to_have_attribute("aria-current", "step")
        assert boxes(page, *frame) == common
        assert boxes(page, *pane) == nav
        check_panel("#help-guide", ".help-stage", ".help-nav")
        preview, mini, story, head, bubble, bear = boxes(page, *(f"{active} {s}" for s in (
            ".help-preview", ".help-mini", ".help-story", "h3", ".bubble", "img")))
        assert within(preview, mini) and all(within(story, part) for part in (head, bubble, bear))
        assert all(separated(a, b) for a, b in ((preview, story), (head, bubble), (bubble, bear)))
        assert dialog.locator(f"{active} h3").evaluate("e => e.clientHeight <= parseFloat(getComputedStyle(e).lineHeight) + 1")

    expect(prev).to_have_attribute("aria-disabled", "true")
    for number in range(1, 6):
        if number > 1:
            next_.click()
        step(number)
        page.screenshot(path=tmp_path / f"따라하기_{number}.png")
    expect(next_).to_have_text("예시로 먼저 보기")
    prev.click()
    step(4)
    expect(next_).to_have_text("다음")
    prev.press("ArrowLeft")
    step(3)
    dialog.get_by_role("button", name="5단계").click()
    step(5)
    expect(next_).to_have_text("예시로 먼저 보기")
    next_.click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#skip")).to_be_visible()
    assert audit.posts == ["/api/runs"]
    page.locator("#skip").click()
    settled(page)
    if not mobile:
        data["tips"]["work"] = tooltip_for(page, help_button)
        data["work_button"] = help_button.bounding_box()
        page.screenshot(path=tmp_path / "이름표_작업.png")
    else:
        help_button.hover()
        assert page.evaluate("() => new Promise(resolve => setTimeout(() => resolve(!document.querySelector('.button-tooltip:not([hidden])')), 200))")
        help_button.tap()
        expect(dialog).to_be_visible()
        page.locator("#help-close").tap()
        expect(dialog).to_be_hidden()
        assert page.evaluate("!matchMedia('(any-hover: hover)').matches")
        expect(page.locator(".button-tooltip:visible")).to_have_count(0)
    data["page_overflow"] = audit.overflow()
    data["console_errors"] = len(audit.console) + len(audit.exceptions)
    (tmp_path / "치수.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_guide_in_work_ends_with_close(ui, tmp_path):
    page, audit = ui
    page.evaluate('localStorage.setItem("doejipi.lessons", JSON.stringify(["인용한 글은 그대로 둡니다."]))')
    skip_example(page)
    dialog = page.locator("#help-dialog")
    help_button, next_ = page.locator("#help"), page.locator("#help-next")
    expect(key(page, "yes")).to_have_text("승인하기")
    expect(key(page, "say-returned")).to_have_text("돌려보내기")
    expect(key(page, "no")).to_have_text("반영하지 않기")
    assert tooltip_for(page, page.locator(".map-view .stop").first)
    assert tooltip_for(page, page.locator("#memory"))
    help_button.click()
    expect(dialog.get_by_role("tab", name="화면 읽기")).to_be_focused()
    assert tooltip_for(page, page.locator("#help-close"))
    dialog.get_by_role("tab", name="따라 하기").click()
    dialog.get_by_role("button", name="5단계").click()
    expect(next_).to_have_text("닫기")
    page.screenshot(path=tmp_path / "작업_따라하기.png")
    posts = list(audit.posts)
    next_.click()
    expect(dialog).to_be_hidden()
    expect(help_button).to_be_focused()
    expect(page.locator("#work")).to_be_visible()
    assert audit.posts == posts
    opinion(page, 6).click()
    key(page, "say-professor").click()
    expect(page.locator("#compose-text")).to_have_attribute("placeholder", "받은 답을 그대로 적어 주세요")
    expect(page.get_by_role("button", name="답을 넣고 이어서 풀기")).to_be_visible()
    page.get_by_role("button", name="그만두기").click()
    page.locator("#to-finish").click()
    help_button.click()
    expect(dialog.get_by_role("tab", name="화면 읽기")).to_be_focused()
    page.mouse.click(3, 3)
    expect(dialog).to_be_hidden()
    expect(help_button).to_be_focused()


def test_help_tooltip_on_keyboard_focus_and_not_on_activation(ui):
    page, _ = ui
    button = page.locator("#help")
    page.keyboard.press("Tab")
    expect(button).to_be_focused()
    tooltip = page.locator(".button-tooltip")
    expect(tooltip).to_be_visible()
    expect(tooltip).to_have_text("사용 안내")
    expect(tooltip).to_have_css("animation-name", "none")
    page.keyboard.press("Enter")
    expect(page.locator("#help-dialog")).to_be_visible()
    expect(tooltip).to_be_hidden()
    page.keyboard.press("Escape")
    expect(button).to_be_focused()
    # 다시 뜨는 대신 다음 Tab 이동까지 숨겨 둔다.
    assert page.evaluate("() => new Promise(resolve => setTimeout(() => resolve(!document.querySelector('.button-tooltip:not([hidden])')), 250))")


@pytest.mark.parametrize("server", ["fake"], indirect=True)
def test_opinion_arrows_use_their_accessible_names(ui):
    page, _ = ui
    page.locator("#file").set_input_files(MANUSCRIPT)
    page.locator("#feedback").fill("\n".join(f"{i}. 검토할 표의 범위를 정해 주세요." for i in range(1, 11)))
    page.locator("#consent").check()
    page.locator("#submit").click()
    prev, next_ = page.locator("#ops-prev"), page.locator("#ops-next")
    expect(prev).to_be_visible(timeout=8000)
    assert tooltip_for(page, next_)
    next_.click()
    expect(prev).to_have_attribute("aria-disabled", "false")
    assert tooltip_for(page, prev)


@pytest.mark.parametrize("ui", [(*DESKTOP, "no-preference")], indirect=True)
def test_guide_pauses_home_bear_and_lens_until_closed(ui):
    page, _ = ui
    expect(page.locator("#trace.trace-live")).to_be_visible()
    page.locator("#help").click()
    expect(page.locator("#help-dialog")).to_be_visible()
    expect(page.locator("#trace-bear")).to_have_css("animation-play-state", "paused")
    samples = page.evaluate("""() => new Promise(resolve => {
      const samples = new Set(), start = performance.now();
      const sample = () => {
        samples.add(JSON.stringify([document.querySelector('#trace-say').innerText,
          document.querySelector('#trace-bear').getAttribute('src'),
          document.querySelector('#trace-sheet').style.transform]));
        if (performance.now() - start < 3200) requestAnimationFrame(sample);
        else resolve([...samples]);
      };
      requestAnimationFrame(sample);
    })""")
    assert len(samples) == 1, samples
    page.locator("#help-close").click()
    expect(page.locator("#trace-bear")).to_have_css("animation-play-state", re.compile(r"^running(?:, running)*$"))
    page.wait_for_function("old => document.querySelector('#trace-say').innerText !== old", arg=json.loads(samples[0])[0], timeout=6000)
