"""Tests for baseline test reuse, JUnit XML parsing, and `affected-tests --about`."""

from __future__ import annotations

import json
from pathlib import Path

from leyline import cli, diff, loop, quick, store


def _make_repo(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "calc.py").write_text("LIMIT = 10\n\n\ndef add(a, b):\n    return a + b\n")
    (root / "tests" / "test_calc.py").write_text(
        "from pkg.calc import add\n\n\ndef test_add_works():\n    assert add(1, 2) == 3\n"
    )
    ch = root / "openspec" / "changes" / "tune-add"
    (ch / "specs" / "calc").mkdir(parents=True)
    (ch / "proposal.md").write_text("# Change: Tune add\n\n## Why\nSmall change.\n\n## What Changes\n- Adjust `add`.\n")
    (ch / "tasks.md").write_text("- [ ] 1.1 Change `add` to clamp at `LIMIT`\n- [ ] 2.1 Add the test \"Add works\"\n")
    (ch / "specs" / "calc" / "spec.md").write_text(
        "## ADDED Requirements\n### Requirement: Add\n#### Scenario: Add works\n- **WHEN** called\n- **THEN** returns sum\n"
    )
    db = root / ".leyline" / "leyline.db"
    loop.map_repos([str(root)], db, exact="off", page=False)
    return root, db


def test_junit_xml_parsing_testsuite_and_testsuites_with_namespaces():
    xml_single = """<?xml version="1.0" encoding="utf-8"?>
<testsuite name="pytest" tests="4" failures="1" errors="1" skipped="1">
  <testcase classname="tests.test_a" name="test_pass" time="0.01" />
  <testcase classname="tests.test_a" name="test_fail" time="0.02">
    <failure message="boom">AssertionError: 1 != 2</failure>
  </testcase>
  <testcase classname="tests.test_a" name="test_err" time="0.03">
    <error message="bad">RuntimeError</error>
  </testcase>
  <testcase classname="tests.test_a" name="test_skip" time="0.00">
    <skipped message="later" />
  </testcase>
</testsuite>"""
    rows = diff.parse_test_output(xml_single)
    by_name = {r["name"]: r for r in rows}
    assert by_name["tests.test_a::test_pass"]["status"] == "pass"
    assert any(r["name"].endswith("test_fail") and r["status"] == "fail" for r in rows)
    assert any(r["name"].endswith("test_err") and r["status"] == "fail" for r in rows)
    assert any(r["name"].endswith("test_skip") and r["status"] == "skip" for r in rows)
    assert len(rows) == 4

    xml_ns = """<?xml version="1.0" encoding="utf-8"?>
<testsuites xmlns="urn:junit">
  <testsuite name="s1">
    <testcase classname="pkg.tests.test_b" name="test_ok" />
  </testsuite>
  <testsuite name="s2">
    <testcase classname="" name="test_bare" />
  </testsuite>
</testsuites>"""
    rows2 = diff.parse_test_output(xml_ns)
    assert len(rows2) == 2
    assert all(r["status"] == "pass" for r in rows2)
    assert any("test_ok" in r["name"] and "pkg" in r["name"] for r in rows2)
    assert any(r["name"] == "test_bare" for r in rows2)


def test_baseline_test_reuse_in_plan_and_quick_and_invalidates_after_edit(tmp_path):
    root, db = _make_repo(tmp_path)
    ch = root / "openspec" / "changes" / "tune-add"
    results = [{"name": "tests/test_calc.py::test_add_works", "status": "pass"}]

    # First plan records baseline tests with the current code fingerprint.
    p1 = loop.plan(db, ch, results, page=False)
    assert "error" not in p1 and p1["tests_recorded"]["pass"] == 1

    # Second plan without test output reuses the matching baseline run.
    ch2 = root / "openspec" / "changes" / "second-change"
    (ch2 / "specs" / "calc").mkdir(parents=True)
    (ch2 / "proposal.md").write_text("# Change: Second\n\n## Why\nReuse.\n\n## What Changes\n- Adjust `add`.\n")
    (ch2 / "tasks.md").write_text("- [ ] 1.1 Change `add` to return int\n- [ ] 2.1 Add the test \"Add works\"\n")
    (ch2 / "specs" / "calc" / "spec.md").write_text(
        "## ADDED Requirements\n### Requirement: Add2\n#### Scenario: Add works\n- **WHEN** called\n- **THEN** returns int\n"
    )
    p2 = loop.plan(db, ch2, None, page=False)
    assert p2.get("tests_reused"), p2
    assert p2["tests_reused"]["reused_from"] == "before:spec-tune-add"

    # Quick start on the same unchanged code also reuses baseline tests.
    q1 = quick.start(db, "tweak LIMIT", ["LIMIT"], None, str(root), "reuse-q")
    assert "error" not in q1 and q1.get("tests_reused")

    # Editing source invalidates reuse for a fresh change.
    (root / "pkg" / "calc.py").write_text("LIMIT = 20\n\n\ndef add(a, b):\n    return a + b + 0\n")
    q2 = quick.start(db, "tweak LIMIT again", ["LIMIT"], None, str(root), "no-reuse-q")
    assert "error" not in q2 and not q2.get("tests_reused")


def test_cli_plan_accepts_junit_xml_and_affected_tests_about(tmp_path, monkeypatch, capsys):
    root, db = _make_repo(tmp_path)
    junit = tmp_path / "junit.xml"
    junit.write_text(
        '<?xml version="1.0"?><testsuite name="pytest" tests="1">'
        '<testcase classname="tests.test_calc" name="test_add_works"/></testsuite>'
    )
    monkeypatch.chdir(root)
    assert cli.main(["--db", str(db), "plan", "tune-add", "--tests", str(junit)]) == 0
    out = capsys.readouterr().out
    assert "tune-add" in out or "Before" in out or "ready" in out

    assert cli.main(["--db", str(db), "affected-tests", "--about", "add", "--json"]) == 0
    aff = json.loads(capsys.readouterr().out)
    assert aff["tests"] and any("test_add_works" in t["name"] for t in aff["tests"])
    assert any((cmd["command"] or "").startswith("pytest -rA ") for cmd in aff["commands"])

    con = store.connect(db)
    try:
        cnt = con.execute("SELECT COUNT(*) FROM test_results WHERE run = 'before:spec-tune-add'").fetchone()[0]
    finally:
        con.close()
    assert cnt == 1
