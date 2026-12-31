"""실행 기록의 판 번호와 실제 Word 파일만 사용한다. Flow나 모델은 다시 실행하지 않는다."""
from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from doejipi.pipeline import REVISED
from doejipi.review import Objection
from doejipi.schema import Edit, Issue, Opinion, Result, Source, Submission, Todo

from .grade import attempts_from, score
from .make import ROOT, dump
from .oracle import load
from .render import MISSING, cells, detail, opinion_cells

TAG = re.compile(r"([1-5])-([1-9]\d*)")


def recorded_progress(path):
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        events = raw["events"]
        if not isinstance(events, list):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return None, {}, None, None, None
    opinions, results, versions = None, {}, {}
    for e in events:
        if not isinstance(e, dict):
            continue
        if e.get("type") == "opinions":
            try:
                opinions = [Opinion(**{**o, "spans": [tuple(s) for s in o["spans"]]}) for o in e["opinions"]]
                if len({o.id for o in opinions}) != len(opinions) or any(
                    len(s) != 2 or not all(type(n) is int for n in s) for o in opinions for s in o.spans):
                    opinions = None
            except (KeyError, TypeError, ValueError):
                opinions = None
        elif e.get("type") == "result" and isinstance(i := e.get("opinion"), str):
            try:
                s = e["submission"]
                edits = [Edit(**{**d, "sources": [Source(**src) for src in d["sources"]]}) for d in s["edits"]]
                sub = Submission(s["decision"], s["reason"], edits=edits, todos=[Todo(**t) for t in s["todos"]])
                results[i] = Result(i, sub, e["status"], [Issue(**x) for x in e["issues"]], reviewed=e["reviewed"],
                                    doubts=[Objection(**d) for d in e["doubts"]], tied=e.get("tied", []))
                versions[i] = e["version"]
            except (KeyError, TypeError, ValueError):
                results.pop(i, None)
                versions.pop(i, None)
    approved = raw.get("approved")
    if not isinstance(approved, dict) or any(type(v) is not int or versions.get(i) != v for i, v in approved.items()):
        approved = None
    errors = raw.get("errors")
    calls = raw.get("calls")
    return opinions, results, approved, errors if isinstance(errors, list) else None, calls if type(calls) is int else None


def recorded_attempts(path, calls, *, ran):
    try:
        with path.open(encoding="utf-8") as log:
            def records():
                k = 0
                for k, line in enumerate(log, 1):
                    r = json.loads(line)
                    if r["call"] != k or not line.endswith("\n"):
                        raise ValueError("대화 행 또는 호출 번호 누락")
                    yield r
                if (calls is not None and k != calls) or (ran and k == 0):
                    raise ValueError("대화 호출 누락")
            return list(attempts_from(records()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def regrade_case(case, folder, *, read_word=None):
    progress, chat = folder / "진행.json", folder / "대화.jsonl"
    opinions, results, approved, errors, calls = recorded_progress(progress)
    revised = folder / REVISED if (folder / REVISED).is_file() else None
    with TemporaryDirectory(prefix="realcases-regrade-") as tmp:
        work = Path(tmp)
        word = read_word(case, revised, results, approved, work) if read_word and revised and approved is not None else None
        row = score(case, opinions, results, approved, revised, folder,
                    recorded_attempts(chat, calls, ran=bool(opinions or results)), derived=work, errors=errors or (), word_evidence=word)
    if errors is None:
        row["missing"]["실행 상태"] = "기록 없음: 진행.json의 중단 기록"
    return row | dict(tag=folder.name, case=case.gold["case"], title=case.gold["title"], output=str(folder),
                      execution_errors=errors, approval=approved)


def regrade(folder):
    """원래 결과와 실행 디렉터리는 불변. 결과 폴더에 재채점 파일 두 개만 만든다."""
    run_dir = folder / "실행"
    runs = sorted((p for p in run_dir.iterdir() if p.is_dir() and TAG.fullmatch(p.name)),
                  key=lambda p: tuple(map(int, p.name.split("-")))) if run_dir.is_dir() else []
    rows = [regrade_case(load(ROOT / run.name.split("-")[0]), run) for run in runs]
    missing = None if rows else f"{MISSING}: 실행/<원고>-<회차>"
    dump(folder / "결과_다시채점.json", {"model_calls": 0, "runs": rows, "missing": missing})
    lines = ["# 여러 원고 다시채점", "모델 호출: 0", "", "## 의견 기준", "",
             cells("원고·회차", "판단", "고칠 곳", "변형 표기", "함정", "요구 밖", "지어낸 숫자/인용", "계산",
                   "각주 안내", "연결", "미해결", "워드"), cells(*["---"] * 12)]
    for r in rows:
        lines.append(cells(r["tag"], *opinion_cells(r["stats"], r["file"], r["unsolved"])))
    if missing:
        lines += ["", missing]
    for r in rows:
        lines += ["", f"### {r['tag']} {r['title']}", "", *detail(r)]
    target = folder / "결과_다시채점.md"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target
