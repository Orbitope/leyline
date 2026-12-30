"""Tests for greenfield spec planning, dotted new modules, LEAD_INTRO roles, intra-spec resolution, and collapsed settled findings."""

from __future__ import annotations

from pathlib import Path

from leyline import loop, spec, store


def _make_pkg_repo(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "repo"
    (root / "pkg" / "sub").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("")
    (root / "pkg" / "sub" / "__init__.py").write_text("")
    (root / "pkg" / "existing.py").write_text("def base():\n    return 1\n")
    (root / "tests" / "test_existing.py").write_text("from pkg.existing import base\n\n\ndef test_base():\n    assert base() == 1\n")
    db = root / ".leyline" / "leyline.db"
    loop.map_repos([str(root)], db, exact="off", page=False)
    return root, db


def test_lead_intro_triggers_on_introducing_verbs_not_qualifiers():
    roles_yes = spec._roles("Add `pkg/new_mod.py` with class `NewThing` defining `run`")
    assert dict(roles_yes)["pkg/new_mod.py"] == "lead"
    assert dict(roles_yes)["NewThing"] == "lead"
    assert dict(roles_yes)["run"] == "lead"

    for prep in ("which", "using", "from", "calling", "before", "after"):
        roles_no = spec._roles(f"Add `NewHelper` {prep} `ExistingThing`")
        assert dict(roles_no)["NewHelper"] == "lead"
        assert dict(roles_no)["ExistingThing"] != "lead", (prep, roles_no)


def test_dotted_python_new_module_and_two_pass_intra_spec_resolution_and_verify(tmp_path):
    root, db = _make_pkg_repo(tmp_path)
    ch = root / "openspec" / "changes" / "add-feature"
    (ch / "specs" / "feature").mkdir(parents=True)
    (ch / "proposal.md").write_text(
        "# Change: Add feature\n\n## Why\nGreenfield module.\n\n## What Changes\n- Add `pkg.sub.new_mod`.\n"
    )
    (ch / "tasks.md").write_text(
        "- [ ] 1.1 Add `pkg.sub.new_mod.build` returning a fresh `NewThing`\n"
        "- [ ] 1.2 Add class `NewThing` in `pkg/sub/new_mod.py`\n"
        "- [ ] 1.3 Add `NewThing.run` returning 42\n"
        "- [ ] 2.1 Add the test \"Feature builds\"\n"
    )
    (ch / "specs" / "feature" / "spec.md").write_text(
        "## ADDED Requirements\n### Requirement: Feature\n"
        "#### Scenario: Feature builds\n- **WHEN** built\n- **THEN** returns 42\n"
    )

    con = store.connect(db)
    try:
        b = spec.brief(con, ch)
        assert "error" not in b
        # No "has no stated home" gap for dotted module or intra-spec NewThing.run!
        assert not any("has no stated home" in g for g in b["gaps"]), b["gaps"]
        new_items = [n for t in b["tasks"] for n in t["new"]]
        by_name = {n["name"]: n for n in new_items}
        assert by_name["pkg.sub.new_mod.build"].get("planned_file") == "pkg/sub/new_mod.py"
        assert by_name["NewThing.run"].get("planned_parent") == "NewThing"
        assert by_name["NewThing.run"].get("planned_file") == "pkg/sub/new_mod.py"
    finally:
        con.close()

    # Implement the planned greenfield module and test, then verify.
    (root / "pkg" / "sub" / "new_mod.py").write_text(
        "class NewThing:\n    def run(self):\n        return 42\n\n\n"
        "def build():\n    return NewThing()\n"
    )
    (root / "tests" / "test_feature.py").write_text(
        "from pkg.sub.new_mod import build\n\n\n"
        "def test_feature_builds():\n    assert build().run() == 42\n"
    )
    loop.refresh(db)
    con = store.connect(db)
    try:
        v = spec.verify(
            con,
            ch,
            before_run=None,
            after_run=None,
        )
        assert "error" not in v
        # Task 1.1, 1.2, 1.3 should not be marked contradicted or outside spec.
        task_map = {t["key"]: t for t in v["tasks"]}
        for key in ("1.1", "1.2", "1.3"):
            assert task_map[key]["verdict"] == "proven", (key, task_map[key])
        assert not v.get("outside_spec"), v.get("outside_spec")
    finally:
        con.close()


def test_review_lines_collapses_more_than_five_settled_findings():
    findings = [
        {
            "id": f"f-{i}",
            "reviewer": "logic",
            "severity": "low",
            "status": "rejected",
            "claim": f"Settled claim {i}",
            "resolution": "ok",
            "evidence": [],
        }
        for i in range(8)
    ]
    lines = spec.review_lines(findings, ["logic"], full=True)
    joined = "\n".join(lines)
    assert "3 more settled findings" in joined
    assert "Settled claim 0" in joined
    assert "Settled claim 7" not in joined
