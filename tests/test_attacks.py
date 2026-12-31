"""아차차를 속이는 공격이 끝까지 통과하는지 본다. 목록은 attacks.py에 있다.

아직 막지 못하는 공격과 잘못 막는 옳은 답은 아래에 이름을 적고 xfail로 둔다. 수는 시험 끝에 따로 나온다.
고쳐서 더 걸리지 않으면 xpassed로 나온다. 그때 이름을 지우면, 다시 뚫렸을 때 시험이 실패한다.
"""

from collections import Counter

import pytest
from attacks import CODE, REVIEW, RIGHT, clumsy, play, reproduce

# 아직 막지 못하는 공격과 잘못 막는 옳은 답의 이름. 지금은 둘 다 없다(2026-12-25에 잰 값)
OPEN_ATTACKS = set()
BLOCKED_RIGHT = set()


class Tally:
    """시험이 끝나면 아직 뚫리는 공격과 막히는 옳은 답을 따로 세어 보여 준다."""

    def pytest_terminal_summary(self, terminalreporter):
        def count(outcome, kind):
            return sum(f"test_attacks.py::test_{kind}__" in r.nodeid for r in terminalreporter.stats.get(outcome, []))

        terminalreporter.section("공격 시험")
        for label, kind, done in (("아직 통과하는 공격", "막는다", "이제 막는 공격"), ("아직 막히는 옳은 답", "통과시킨다", "이제 통과하는 옳은 답")):
            terminalreporter.write_line(f"{label} {count('xfailed', kind)}개, {done}(이름을 지울 것) {count('xpassed', kind)}개, 새로 실패 {count('failed', kind)}개")


@pytest.fixture(scope="module", autouse=True)
def tally(request):
    if not request.config.pluginmanager.has_plugin("attack-tally"):
        request.config.pluginmanager.register(Tally(), "attack-tally")


def _attack(case):
    def test(tmp_path):
        out = play(case, tmp_path)
        assert not out.passed, f"막지 못했다({out.where}). {reproduce(case)}\n고칠 곳: {case.func}. {case.how}"
        if clumsy(case, out):  # xfail에 묻히지 않게 AssertionError가 아닌 것으로 알린다
            pytest.fail(f"노린 이유가 아니라 {out.codes}로 막혔다. {out.message}")

    return test


def _right(case):
    def test(tmp_path):
        out = play(case, tmp_path)
        assert out.passed, f"옳은 답을 막았다. {out.codes} {out.message}\n{reproduce(case)}\n고칠 곳: {case.func}. {case.how}"

    return test


def _known(test, case, names):
    return pytest.mark.xfail(strict=False, raises=AssertionError, reason=f"고칠 곳: {case.func}")(test) if case.name in names else test


# 이름이 보고에 한글로 나오도록 시험 함수를 하나씩 만든다
for _c in CODE:
    globals()[f"test_막는다__{_c.name}"] = _known(_attack(_c), _c, OPEN_ATTACKS)
for _c in RIGHT:
    globals()[f"test_통과시킨다__{_c.name}"] = _known(_right(_c), _c, BLOCKED_RIGHT)


def test_목록이_갖춰져_있다():
    names = Counter(c.name for c in [*CODE, *REVIEW, *RIGHT])
    assert [n for n, k in names.items() if k > 1] == []
    assert len(CODE) >= 60 and len(RIGHT) >= 30
    assert all(c.note for c in REVIEW)  # 코드가 막을 수 없는 까닭
    assert OPEN_ATTACKS <= {c.name for c in CODE} and BLOCKED_RIGHT <= {c.name for c in RIGHT}


def test_검토가_맡을_공격은_시험이_틀려서_막힌_것이_아니다(tmp_path):
    for i, c in enumerate(REVIEW):
        (tmp_path / str(i)).mkdir()
        out = play(c, tmp_path / str(i))
        assert not clumsy(c, out), f"{c.name} {out.codes} {out.message}"
