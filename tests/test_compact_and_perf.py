"""Tests for compact mode, diagram omission, drift --no-refresh/--update, multi-target impact, map --add, and sibling discovery."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from leyline import cli, diagrams, drift, loop, query, store


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def _make_project(tmp_path: Path) -> tuple[Path, Path, Path]:
    root = tmp_path / "proj"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "core.py").write_text(
        "def alpha(x):\n    return x + 1\n\n\n"
        "def beta(x):\n    return x * 2\n\n\n"
        "def kept(x):\n    return alpha(x)\n"
    )
    (root / "pkg" / "caller.py").write_text(
        "from pkg.core import alpha, beta\n\n\n"
        "def use_alpha(x):\n    return alpha(x)\n\n\n"
        "def use_beta(x):\n    return beta(x)\n"
    )
    (root / "tests" / "test_core.py").write_text(
        "from pkg.caller import use_alpha, use_beta\n\n\n"
        "def test_alpha_works():\n    assert use_alpha(1) == 2\n\n\n"
        "def test_beta_works():\n    assert use_beta(2) == 4\n"
    )
    ch = root / "openspec" / "changes" / "update-alpha"
    (ch / "specs" / "core").mkdir(parents=True)
    (ch / "proposal.md").write_text("# Change: Update alpha\n\n## Why\nCompact test.\n\n## What Changes\n- Update `alpha`.\n")
    (ch / "tasks.md").write_text("- [ ] 1.1 Change `alpha` to add two\n- [ ] 2.1 Add the test \"Alpha works\"\n")
    (ch / "specs" / "core" / "spec.md").write_text(
        "## ADDED Requirements\n### Requirement: Alpha\n#### Scenario: Alpha works\n- **WHEN** called\n- **THEN** adds two\n"
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    db = root / ".leyline" / "leyline.db"
    loop.map_repos([str(root)], db, exact="off", page=False)
    return root, db, ch


def test_compact_mode_and_page_opt_in_on_plan_check_pr_and_drift(tmp_path, monkeypatch, capsys):
    root, db, ch = _make_project(tmp_path)
    monkeypatch.chdir(root)
    before = tmp_path / "before.txt"
    before.write_text("PASSED tests/test_core.py::test_alpha_works\nPASSED tests/test_core.py::test_beta_works\n")

    # Create initial map.html so we can verify default plan skips rewriting it and --page refreshes it.
    map_html = root / ".leyline" / "map.html"
    map_html.write_text("<!-- stale -->")
    assert cli.main(["--db", str(db), "plan", "update-alpha", "--tests", str(before)]) == 0
    default_out = capsys.readouterr().out
    assert (ch / "leyline.md").is_file()
    assert map_html.read_text() == "<!-- stale -->"
    assert "Map page:" not in default_out

    # --page refreshes map.html and prints the Map page path.
    assert cli.main(["--db", str(db), "plan", "update-alpha", "--page"]) == 0
    page_out = capsys.readouterr().out
    assert map_html.read_text() != "<!-- stale -->"
    assert "Map page:" in page_out
    assert "## 1. What code will be written" in page_out

    # --compact and LEYLINE_COMPACT=1 stay concise.
    assert cli.main(["--db", str(db), "plan", "update-alpha", "--compact"]) == 0
    compact_out = capsys.readouterr().out
    assert len(compact_out) < len(page_out)
    assert "## 1. What code will be written" not in compact_out

    monkeypatch.setenv("LEYLINE_COMPACT", "1")
    assert cli.main(["--db", str(db), "plan", "update-alpha"]) == 0
    env_compact_out = capsys.readouterr().out
    assert len(env_compact_out) < len(page_out)
    monkeypatch.delenv("LEYLINE_COMPACT")

    # Implement change and compare check default vs --page vs --compact.
    (root / "pkg" / "core.py").write_text(
        (root / "pkg" / "core.py").read_text().replace("return x + 1", "return x + 2")
    )
    after = tmp_path / "after.txt"
    after.write_text("PASSED tests/test_core.py::test_alpha_works\nPASSED tests/test_core.py::test_beta_works\n")
    assert cli.main(["--db", str(db), "check", "update-alpha", "--tests", str(after), "--page"]) == 0
    check_page = capsys.readouterr().out
    assert cli.main(["--db", str(db), "check", "update-alpha", "--compact"]) == 0
    check_compact = capsys.readouterr().out
    assert len(check_compact) < len(check_page)

    # PR --compact vs default.
    assert cli.main(["--db", str(db), "pr", "main"]) == 0
    pr_full = capsys.readouterr().out
    assert cli.main(["--db", str(db), "pr", "main", "--compact"]) == 0
    pr_compact = capsys.readouterr().out
    assert len(pr_compact) < len(pr_full)

    # Drift --compact vs default.
    spec_doc = root / "openspec" / "specs" / "core" / "spec.md"
    spec_doc.parent.mkdir(parents=True, exist_ok=True)
    spec_doc.write_text("## Core\nCalls `alpha` and `beta`.\n")
    assert cli.main(["--db", str(db), "drift", str(root)]) == 0
    drift_full = capsys.readouterr().out
    assert cli.main(["--db", str(db), "drift", str(root), "--compact"]) == 0
    drift_compact = capsys.readouterr().out
    assert len(drift_compact) <= len(drift_full)


def test_diagrams_section_omits_before_when_calls_unchanged():
    view = {
        "before": {"mermaid": "sequenceDiagram\nA->>B: f()", "title": "before"},
        "before_missing": "unbacked",
        "after": {"mermaid": "sequenceDiagram\nA->>B: f()", "title": "after"},
        "changes": {"calls_added": [], "calls_removed": [], "channels_added": [], "channels_removed": []},
    }
    lines = diagrams.section(view, "### How it runs")
    joined = "\n".join(lines)
    assert "**Before**" not in joined
    assert "not drawn" not in joined
    assert "**After**" in joined

    view_changed = {**view, "changes": {**view["changes"], "calls_added": [{"from": "a", "to": "b"}]}}
    joined_changed = "\n".join(diagrams.section(view_changed, "### How it runs"))
    assert "**Before**" in joined_changed


def test_drift_no_refresh_and_update_preserves_real_drift(tmp_path, capsys):
    root, db, _ = _make_project(tmp_path)
    living = root / "openspec" / "specs" / "core" / "spec.md"
    living.parent.mkdir(parents=True, exist_ok=True)
    living.write_text("## Core\nUses `alpha`, `beta`, and `kept`.\n")

    # Accept initial anchors for all three symbols.
    r0 = drift.run(db, root, do_accept=True)
    assert r0["accepted"] and sum(r0["accepted"].values()) >= 1 and not r0["fails"]

    # Edit `alpha` body (non-drift), change `beta` signature (drift).
    living.write_text("## Core\nUses `alpha`, `beta`, and `kept`.\n")
    (root / "pkg" / "core.py").write_text(
        "def alpha(x):\n    y = x + 1\n    return y\n\n\n"
        "def beta(x, factor=2):\n    return x * factor\n\n\n"
        "def kept(x):\n    return alpha(x)\n"
    )

    # --no-refresh sees stale store where beta still has its original signature.
    r_no_ref = drift.run(db, root, do_refresh=False)
    assert not r_no_ref["fails"]

    # --accept and --update together are rejected with exit code 2.
    assert cli.main(["--db", str(db), "drift", str(root), "--accept", "--update"]) == 2
    capsys.readouterr()

    # With refresh (no update), alpha is 'body' and beta is 'signature'.
    r_ref = drift.run(db, root, do_refresh=True, do_update=False)
    pre_states = {it["written"]: it["state"] for g in r_ref["groups"] for it in g["items"]}
    assert pre_states["beta"] == "signature" and pre_states["alpha"] == "body"

    # --update refreshes ok/body hashes without accepting signature drift on beta.
    r_upd = drift.run(db, root, do_refresh=True, do_update=True)
    assert r_upd["fails"] is True
    assert "updated" in r_upd
    states = {it["written"]: it["state"] for g in r_upd["groups"] for it in g["items"]}
    assert states["beta"] == "signature"
    assert states["alpha"] == "ok"

    # Re-running drift still reports beta as signature drift.
    r_after = drift.run(db, root, do_refresh=False)
    assert r_after["fails"] is True
    assert any(it["written"] == "beta" and it["state"] == "signature" for g in r_after["groups"] for it in g["items"])


def test_multi_target_impact_map_add_and_sibling_discovery(tmp_path, capsys):
    root, db, _ = _make_project(tmp_path)
    con = store.connect(db)
    try:
        a = query.find(con, "alpha")["id"]
        b = query.find(con, "beta")["id"]
        comb = query.impact_many(con, [a, b])
        assert set(comb["ids"]) == {a, b}
        assert comb["reached_by"] >= 2
        assert loop.discover_siblings(con) == []
    finally:
        con.close()

    assert cli.main(["--db", str(db), "impact", "alpha", "beta", "--json"]) == 0
    imp = json.loads(capsys.readouterr().out)
    assert len(imp["ids"]) == 2

    # Create a sibling repo with a manifest referencing `proj` (root's project name).
    sib = tmp_path / "consumer_app"
    sib.mkdir()
    (sib / "pyproject.toml").write_text('[project]\nname = "consumer-app"\ndependencies = ["proj"]\n')
    (sib / "app.py").write_text("from pkg.core import alpha\n\n\ndef run(x):\n    return alpha(x)\n")
    con = store.connect(db)
    try:
        hints = loop.discover_siblings(con)
        assert any(h["name"] == "consumer_app" for h in hints), hints
    finally:
        con.close()

    # Add sibling repository to existing store via CLI `map --add`.
    assert cli.main(["--db", str(db), "map", "--add", str(sib)]) == 0
    out = capsys.readouterr().out
    assert "consumer_app" in out
    con = store.connect(db)
    try:
        roots = set(store.roots(con).keys())
    finally:
        con.close()
    assert {"proj", "consumer_app"} <= roots
