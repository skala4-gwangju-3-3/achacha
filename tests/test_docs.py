from pathlib import Path


def test_e2e_docs_use_the_same_portable_command():
    root = Path(__file__).resolve().parents[1]
    command = "python -m pytest tests/e2e -m e2e -q"
    main = (root / "README.md").read_text("utf-8")
    guide = (root / "tests/e2e/README.md").read_text("utf-8")
    assert f"`{command}`" in main and command in guide.splitlines()
    assert "/opt/anaconda3/" not in main + guide
    lines = main[main.index("브라우저 E2E는"):].split("\n\n", 1)[0].splitlines()
    assert len(lines) <= 3
