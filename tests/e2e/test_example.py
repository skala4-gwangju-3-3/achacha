import re
from time import monotonic

import pytest

from conftest import DESKTOP, PHONE
from helpers import approve_one, erase, expect, finish_and_download, key, opinion, settled, skip_example, verify_word_files

pytestmark = pytest.mark.e2e


def replay_with_deadlines(page, *, tap=False):
    example, status = page.locator("#example"), page.locator("#bar-status")
    start = monotonic()
    (example.tap if tap else example.click)(timeout=2000)
    expect(status).to_contain_text("예시를 빠르게 재생하는 중", timeout=3000)
    expect(status).to_be_in_viewport()
    expect(opinion(page, 1).locator(".op-state")).to_contain_text("승인 전", timeout=5000)
    first = monotonic() - start
    assert first <= 5, f"첫 의견까지 {first:.2f}초"
    settled(page, timeout=max(1, int((20 - first) * 1000)))
    elapsed = monotonic() - start
    assert elapsed <= 20, f"여섯 의견까지 {elapsed:.2f}초"
    expect(status).to_contain_text("예시:")
    expect(status).to_be_in_viewport()
    assert not page.locator("#opinions .op.busy").count()


def test_example_replay_timing_and_label(ui, tmp_path):
    page, _ = ui
    replay_with_deadlines(page)
    page.screenshot(path=tmp_path / "예시_완료.png")


@pytest.mark.parametrize("ui", [(*DESKTOP, "reduce"), (*PHONE, "reduce")], indirect=True, ids=["1512", "390"])
def test_recount_preview_shows_other_opinion_and_removes_it_when_skipped(ui, tmp_path):
    page, audit = ui
    phone = page.viewport_size["width"] == PHONE[0]

    def select(i):
        if phone:
            tab(page, "의견")
        opinion(page, i).click()

    replay_with_deadlines(page, tap=phone)
    select(1)
    expect(page.locator("#detail .source").first).to_have_text("표 1. 응답자 특성 (N=118), 6행 3열 118")
    select(2)
    key(page, "sheet").click()
    page.locator("#value-sheet").get_by_role("button", name="새 값을 원고에 넣기").click()
    expect(page.locator("#verdict")).to_have_text("새 값을 이렇게 넣습니다", timeout=15000)
    settled(page)

    detail = page.locator("#detail")
    change = detail.locator(".change").first
    after = change.locator(".after")
    paper = page.locator('#paper [data-id="p2"]')
    chip = change.get_by_role("button", name="2번 의견의 수정 보기")
    select(1)
    check_recount_source(page)
    change.locator(".source .related-op").click()
    expect(page.locator("#verdict")).to_have_text("새 값을 이렇게 넣습니다")
    select(5)
    expect(opinion(page, 2)).to_contain_text("승인 전")
    expect(after.locator(".related-edit del")).to_have_text(["14.2", "9.6"])
    expect(after.locator(".related-edit ins")).to_have_text(["14.3", "9.5"])
    expect(after.locator(".related-edit .sr")).to_have_text(["2번 의견의 수정:"] * 2)
    expect(after.locator(":scope > ins")).to_have_text("약 33.6%")
    expect(after.locator(".related-edit ins").first).to_have_css("text-decoration-style", "dotted")
    expect(after.locator(".related-edit del").first).to_have_css("text-decoration-line", "line-through")
    amounts = after.locator(".amount").evaluate_all("""elements => elements.map(e => {
      const unit = document.createRange();
      unit.selectNodeContents(e.lastChild);
      const value = e.querySelector('ins').getBoundingClientRect();
      return [e.lastChild.textContent, Math.abs(value.bottom - unit.getBoundingClientRect().bottom) < 8];
    })""")
    assert amounts == [["분에서", True], ["분으로", True]]
    expect(chip).to_have_text("2번")
    if phone:
        change.scroll_into_view_if_needed()
    expect(change).to_be_in_viewport(ratio=1)
    expect(key(page, "yes")).to_be_in_viewport(ratio=1)
    body = page.locator("#detail-body")
    assert body.evaluate("e => e.scrollWidth === e.clientWidth")
    if not phone:
        assert body.evaluate("e => e.scrollTop") == 0
    page.screenshot(path=tmp_path / ("5번_390.png" if phone else "5번_고친_뒤.png"))

    if phone:
        tab(page, "원고")
    expect(paper.locator(".related-edit ins")).to_have_text(["113", "14.3", "9.5"])
    expect(paper.locator(".edit.on ins")).to_have_text("약 33.6%")
    expect(paper.locator(".related-op")).to_have_text(["1번", "2번"])
    paper_value = paper.locator(".related-edit ins").filter(has_text="14.3")
    paper_color = paper_value.evaluate("e => getComputedStyle(e).color")
    if phone:
        tab(page, "판단")
    chip.focus()
    chip.press("Enter")
    expect(page.locator("#verdict")).to_be_focused()
    expect(page.locator("#verdict")).to_have_text("새 값을 이렇게 넣습니다")
    select(5)
    key(page, "yes").click()
    expect(opinion(page, 2)).to_contain_text("5번과 함께 승인함")
    select(5)
    expect(after.locator(".related-edit ins").first).to_have_css("text-decoration-style", "dotted")
    expect(paper_value).to_have_css("color", paper_color)
    select(2)
    key(page, "no").click()
    select(5)
    expect(opinion(page, 2)).to_contain_text("반영하지 않음")
    expect(opinion(page, 5)).to_contain_text("승인이 풀렸습니다")
    expect(detail.locator(".alert").first).to_contain_text("2번을 반영하지 않기로 해 이 의견의 승인도 풀었습니다.")
    expect(detail.locator(".act-notes")).to_contain_text("2번에서 고친 값을 쓰므로 2번도 함께 반영합니다.")
    expect(after.locator(".related-edit")).to_have_count(0)
    expect(chip).to_have_count(0)
    expect(after).to_contain_text("14.2분에서 9.6분으로")
    expect(paper.locator(".related-op")).to_have_text(["1번"])
    if not phone:
        page.screenshot(path=tmp_path / "5번_2번을_뺀_뒤.png")
        # UI는 5번을 다시 승인할 때 2번도 승인한다. 서버도 5번만으로는 파일을 만들지 않는다.
        run, version = page.evaluate('() => import("/common.js").then(({app}) => [app.run.id, app.run.items.o5.result.version])')
        response = page.request.post(f"{audit.origin}/api/runs/{run}/finalize", headers={"X-Doejipi": "1"},
                                     data={"approved": {"o5": version}})
        assert response.status == 409
        assert "5번 의견은 2번 의견에서 고친 값으로 풀었습니다." in response.json()["error"]

    for i, title in [(1, "이렇게 고칩니다"), (3, "이렇게 고칩니다"), (4, "이미 반영되어 있습니다")]:
        select(i)
        expect(page.locator("#verdict")).to_have_text(title)
        # 같은 문단이어도 지금 보여 주는 발췌 밖이면 달라지지 않는다.
        expect(detail.locator(".change .related-op")).to_have_count(0)
    audit.checkpoint()


@pytest.mark.parametrize("browser", ["webkit"], indirect=True, scope="session")
def test_webkit_example_console_without_screenshot(ui):
    page, audit = ui
    skip_example(page)
    opinion(page, 2).click()
    key(page, "sheet").click()
    page.locator("#value-sheet").get_by_role("button", name="새 값을 원고에 넣기").click()
    expect(page.locator("#verdict")).to_have_text("새 값을 이렇게 넣습니다", timeout=15000)
    settled(page)
    opinion(page, 1).click()
    check_recount_source(page)
    audit.checkpoint()
    page.locator("#to-finish").click()
    expect(page.locator("#finish-title")).to_be_visible()


def test_skip_reaches_final_state(ui):
    page, _ = ui
    page.locator("#example").click()
    skip = page.locator("#skip")
    expect(skip).to_be_visible()
    expect(page.locator("#to-finish")).to_be_disabled()
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/skip")) as sent:
        skip.click()
    assert sent.value.status == 202
    settled(page, timeout=2000)
    expect(skip).to_be_hidden()
    expect(page.locator("#bar-status")).to_contain_text("예시:")
    expect(page.locator("#opinions .op.busy")).to_have_count(0)


def test_open_each_opinion_and_jump_to_manuscript(ui):
    page, audit = ui
    skip_example(page)
    # 예시 기록에서 각 판단이 처음 가리켜야 하는 문단과 원고 표시.
    for num, block, marker, value in [
        (1, "p2", ".edit.on ins", "118"),
        (2, "p10", ".spot.recalc.on", "118"),
        (3, "p5", ".edit.on ins", "대기"),
        (4, "p10", ".cited", "설문"),
        (5, "p2", ".edit.on ins", "32.4%"),
        (6, "p11", ".spot.ask.on", "4.0"),
    ]:
        desk = page.locator("#desk")
        old_scroll = desk.evaluate("e => (e.scrollTop = e.scrollHeight, e.scrollTop)")
        card = opinion(page, num)
        card.click()
        expect(card).to_have_attribute("aria-current", "true")
        expect(page.locator("#detail-body .said p")).to_have_text(card.locator(".op-text").inner_text())
        expect(page.locator("#verdict")).to_be_visible()
        mark = page.locator(f'#paper [data-id="{block}"] {marker}').filter(has_text=value)
        expect(mark).to_be_in_viewport(ratio=1)
        assert desk.evaluate("e => e.scrollTop") < old_scroll
        audit.checkpoint()


def check_recount_source(page):
    sources = page.locator("#detail .change .source")
    expect(sources).to_have_count(2)
    for source in sources.all():
        expect(source.locator("del")).to_have_text(["118", "118"])
        expect(source.locator("ins")).to_have_text(["113", "113"])
        expect(source.locator(".related-op")).to_have_text("2번")
        assert source.evaluate("""e => {
          const copy = e.cloneNode(true);
          copy.querySelectorAll('del,.sr').forEach(n => n.remove());
          return copy.textContent;
        }""") == "표 1. 응답자 특성 (N=113), 6행 3열 113 2번"


def test_example_answer_and_recount(ui):
    page, _ = ui
    skip_example(page)
    status = page.locator("#bar-status")
    expect(status).to_contain_text("승인할지 정할 의견이 4개")
    opinion(page, 1).click()
    approve_one(page)
    expect(status).to_contain_text("승인할지 정할 의견이 3개")

    opinion(page, 6).click()
    expect(page.locator("#verdict")).to_have_text("교수님께 여쭤봐야 합니다")
    key(page, "say-professor").click()
    expect(page.locator("#compose-text")).to_have_value("4.0점으로 하세요.")
    page.get_by_role("button", name="답을 넣고 이어서 풀기").click()
    expect(page.locator("#detail-body .answers")).to_contain_text("4.0점으로 하세요.", timeout=10000)
    expect(opinion(page, 6)).to_contain_text("승인 전")
    expect(page.locator("#to-finish")).to_be_enabled()

    opinion(page, 2).click()
    key(page, "sheet").click()
    sheet = page.locator("#value-sheet")
    expect(sheet).to_be_visible()
    expect(sheet.locator('input[data-row="t1r6c3p0:0-3"]')).to_have_value("113")
    expect(sheet.get_by_text("인원에서 코드가 계산합니다").first).to_be_visible()
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/recount")) as recount:
        sheet.get_by_role("button", name="새 값을 원고에 넣기").click()
    assert recount.value.status == 202
    expect(sheet).to_be_hidden()
    expect(page.locator("#verdict")).to_have_text("새 값을 이렇게 넣습니다", timeout=10000)
    expect(page.locator("#to-finish")).to_be_enabled()
    calculated = page.locator("#detail-body .calc-line").filter(has_text=re.compile(r"17\s*[/÷]\s*113"))
    expect(calculated).to_contain_text("15.0")
    expect(page.locator('#paper [data-id="t1r5c4p0"] .edit.on ins')).to_have_text("15.0")
    expect(opinion(page, 1)).to_contain_text("승인이 풀렸습니다")
    opinion(page, 1).click()
    expect(page.locator("#detail-body .alert").first).to_contain_text("다시 정해 주세요")
    expect(key(page, "yes")).to_have_text("승인하기")
    check_recount_source(page)
    key(page, "yes").click()
    expect(opinion(page, 1)).to_contain_text("승인함")


def test_example_downloads_only_approved_edits(ui, tmp_path):
    page, _ = ui
    skip_example(page)
    opinion(page, 1).click()
    approve_one(page)
    expect(opinion(page, 3)).to_contain_text("승인 전")
    verify_word_files(*finish_and_download(page, tmp_path, 6), unapproved="'웨이팅 시간'을 섞어 쓰고 있습니다")


@pytest.mark.parametrize("via", ["logo", "history", "erase", "reload"])
def test_return_to_start(ui, via):
    page, audit = ui
    skip_example(page)
    audit.checkpoint()
    if via == "logo":
        page.locator("#home").click()
    elif via == "history":
        page.go_back(wait_until="commit")
    elif via == "erase":
        page.locator("#erase").click()
        dialog = page.locator("#leave")
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="취소").click()
        expect(dialog).to_be_hidden()
        expect(page.locator("#work")).to_be_visible()
        erase(page)
    else:
        prompts = []

        def confirm(dialog):
            prompts.append(dialog.type)
            dialog.accept()

        page.once("dialog", confirm)
        page.reload(wait_until="load")
        assert prompts == ["beforeunload"]
    expect(page.locator("#example")).to_be_visible()
    expect(page.locator("#work")).to_be_hidden()
    expect(page.locator("#finish")).to_be_hidden()


def tab(page, name):
    page.locator("#views").get_by_role("button", name=name, exact=True).tap()


@pytest.mark.parametrize("ui", [(*PHONE, "reduce")], indirect=True)
@pytest.mark.parametrize("server", ["slow-result"], indirect=True)
def test_phone_tabs_approve_and_download(ui, tmp_path):
    page, audit = ui
    replay_with_deadlines(page, tap=True)
    tab(page, "의견")
    expect(page.locator("#opinions-panel")).to_be_visible()
    expect(page.locator("#desk")).to_be_hidden()
    opinion(page, 1).tap()
    tab(page, "원고")
    expect(page.locator("#desk")).to_be_visible()
    expect(page.locator('#paper [data-id="p2"] .edit.on ins')).to_have_text("118")
    expect(page.locator("#detail")).to_be_hidden()
    audit.checkpoint()
    tab(page, "판단")
    expect(page.locator("#detail")).to_be_visible()
    expect(page.locator("#desk")).to_be_hidden()
    approve_one(page, tap=True)
    verify_word_files(*finish_and_download(page, tmp_path, 6, tap=True), unapproved="'웨이팅 시간'을 섞어 쓰고 있습니다")


# CSS 상의 박스가 작아도 ::after가 넓힌 부분은 실제 hit-test로 잡는다.
HIT = """e => {
  e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
  const r = e.getBoundingClientRect();
  const x = Math.floor(r.x + r.width/2) + 0.5, y = Math.floor(r.y + r.height/2) + 0.5;
  const hit = (a,b) => e.contains(document.elementFromPoint(a,b));
  // 잰 범위는 가운데에서 양쪽으로 연결되어 실제로 누를 수 있는 CSS 픽셀 수다.
  // 확장 영역이 글자 가운데를 기준으로 꼭 대칭일 필요는 없다.
  const span = (dx,dy) => {
    if (!hit(x,y)) return 0;
    let n = 1;
    for (const side of [-1,1]) {
      for (let i = 1; i < 44 && hit(x+i*side*dx,y+i*side*dy); i++) n++;
    }
    return n;
  };
  const width = span(1,0), height = span(0,1);
  return width >= 44 && height >= 44 ? null : {
    control: e.id || e.dataset.key || e.textContent.trim(),
    hitPixels: [width, height], box: [r.width, r.height],
  };
}"""


@pytest.mark.parametrize("ui", [(*PHONE, "reduce")], indirect=True)
def test_phone_touch_targets_at_least_44px(ui, tmp_path):
    page, _ = ui
    fails = {}

    def audit(stage, scope):
        controls = scope.locator('button:enabled:visible, a[href]:visible, summary:visible, [role=button]:visible')
        assert controls.count() > 0
        small = [miss for control in controls.all() if (miss := control.evaluate(HIT))]
        if small:
            fails[stage] = small
            page.screenshot(path=tmp_path / f"{stage}.png", full_page=True, timeout=5000)

    audit("첫화면", page)
    page.locator("#example").tap()
    expect(page.locator("#skip")).to_be_visible()
    audit("재생중", page.locator("header.bar"))
    home, skip, help_ = (page.locator(s).bounding_box() for s in ("#home", "#skip", "#help"))
    assert home["width"] >= 44 and home["x"] >= 0
    assert home["x"] + home["width"] <= skip["x"]
    assert abs((skip["y"] + skip["height"] / 2) - (help_["y"] + help_["height"] / 2)) <= 4
    page.screenshot(path=tmp_path / "재생중.png")
    page.locator("#skip").tap()
    settled(page)
    tab(page, "의견")
    audit("의견", page)
    opinion(page, 1).tap()
    tab(page, "원고")
    audit("원고", page)
    tab(page, "판단")
    audit("판단", page)
    approve_one(page, tap=True)
    page.locator("#to-finish").tap()
    key(page, "make").tap()
    expect(key(page, "file-revised")).to_be_visible()
    audit("마무리", page)
    assert page.locator("#home").bounding_box()["width"] >= 44
    page.screenshot(path=tmp_path / "마무리.png")
    assert not fails, fails
