"""Tests for hygiene checks, audit packets, quick --plan/--mutants/all-new, PR HEAD/opt-in gates, and spec facts Markdown."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from leyline import audit, cli, hygiene, loop, mutants, pr, quick, spec, store


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


def test_hygiene_all_seven_checks_and_exemptions(tmp_path):
    root = tmp_path / "hyg"
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "bad.py").write_text(
        "class Holder:\n"
        "    def __init__(self, v):\n"
        "        self.only_written = v\n"
        "        self.used = v\n"
        "    def read_used(self):\n"
        "        return self.used\n\n\n"
        "def bad_unused(a, b):\n"
        "    return a + 1\n\n\n"
        "def bad_const(x):\n"
        "    return 42\n\n\n"
        "def bad_lambda():\n"
        "    return lambda item: 1\n\n\n"
        "def bad_placeholder(x):\n"
        "    pass\n\n\n"
        "def bad_silent(x):\n"
        "    try:\n"
        "        return int(x)\n"
        "    except Exception:\n"
        "        return 0\n\n\n"
        "def bad_orphan_key(cfg):\n"
        "    known = {'timeout': 5}\n"
        "    _ = known.get('timeout')\n"
        "    return cfg.get('timout', 1)\n"
    )
    (root / "app" / "good.py").write_text(
        "from abc import ABC, abstractmethod\n"
        "from dataclasses import dataclass\n\n\n"
        "@dataclass\n"
        "class Record:\n"
        "    label: str\n\n\n"
        "class BaseModel:\n"
        "    pass\n\n\n"
        "class Payload(BaseModel):\n"
        "    def set_data(self, v):\n"
        "        self.data = v\n\n\n"
        "class Dyn:\n"
        "    def set_dyn(self, v):\n"
        "        self.dyn = v\n"
        "    def dump(self):\n"
        "        return getattr(self, 'dyn')\n\n\n"
        "class Iface(ABC):\n"
        "    @abstractmethod\n"
        "    def run(self, x):\n"
        "        pass\n\n\n"
        "def good_underscore(x, _unused):\n"
        "    return x\n\n\n"
        "def good_callback():\n"
        "    return lambda _: None\n"
    )
    (root / "tests" / "test_bad.py").write_text(
        "import pytest\n\n\n"
        "@pytest.fixture\n"
        "def sample():\n"
        "    return 1\n\n\n"
        "def test_no_assert(sample):\n"
        "    _ = sample + 1\n\n\n"
        "def test_raises():\n"
        "    with pytest.raises(ValueError):\n"
        "        int('x')\n\n\n"
        "def assert_custom(x):\n"
        "    if not x:\n"
        "        raise AssertionError\n\n\n"
        "def test_custom_helper():\n"
        "    assert_custom(True)\n"
    )

    db = root / ".leyline" / "leyline.db"
    loop.map_repos([str(root)], db, exact="off", page=False)
    con = store.connect(db)
    try:
        all_ids = {
            r[0]
            for r in con.execute(
                "SELECT id FROM nodes WHERE layer = 'fact' AND kind IN ('callable', 'type', 'field', 'test')"
            )
        }
        items = hygiene.check(con, all_ids, set())
    finally:
        con.close()

    by_kind = {}
    for it in items:
        by_kind.setdefault(it["kind"], []).append(it)
    assert any(x["name"] == "Holder.only_written" for x in by_kind.get("write-only-field", []))
    assert any(x["name"] == "bad_unused" for x in by_kind.get("unused-param", []))
    assert any(x["name"] == "bad_const" for x in by_kind.get("constant-stub", []))
    assert any(x["name"] == "bad_lambda" for x in by_kind.get("constant-stub", []))
    assert any(x["name"] == "bad_placeholder" for x in by_kind.get("placeholder-body", []))
    assert any(x["name"] == "bad_silent" for x in by_kind.get("silent-except", []))
    assert any(x["name"] == "bad_orphan_key" and "timeout" in x["detail"] for x in by_kind.get("orphan-dict-key", []))
    assert any(x["name"] == "test_no_assert" for x in by_kind.get("no-assertions", []))

    # Exemptions must NOT trigger false positives.
    names = {(it["kind"], it["name"]) for it in items}
    assert ("write-only-field", "Record.label") not in names
    assert ("write-only-field", "Payload.data") not in names
    assert ("write-only-field", "Dyn.dyn") not in names
    assert ("placeholder-body", "Iface.run") not in names
    assert ("unused-param", "Iface.run") not in names
    assert ("unused-param", "good_underscore") not in names
    assert ("constant-stub", "good_callback") not in names
    assert ("no-assertions", "sample") not in names
    assert ("no-assertions", "test_raises") not in names
    assert ("no-assertions", "test_custom_helper") not in names


def test_audit_packet_cli_fresh_mutants_stale_learning_and_facts_md(tmp_path, monkeypatch, capsys):
    root = tmp_path / "aud"
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "calc.py").write_text("def discount(total):\n    if total > 100:\n        return total - 10\n    return total\n")
    (root / "tests" / "test_calc.py").write_text(
        "from app.calc import discount\n\n\ndef test_discount():\n    discount(150)\n"
    )
    ch = root / "openspec" / "changes" / "tune-discount"
    (ch / "specs" / "calc").mkdir(parents=True)
    (ch / "proposal.md").write_text("# Change: Tune discount\n\n## Why\nAudit test.\n\n## What Changes\n- Adjust `discount`.\n")
    (ch / "tasks.md").write_text("- [ ] 1.1 Change `discount` threshold\n- [ ] 2.1 Add the test \"Discount\"\n")
    (ch / "specs" / "calc" / "spec.md").write_text(
        "## ADDED Requirements\n### Requirement: Discount\n#### Scenario: Discount\n- **WHEN** over 200\n- **THEN** minus 20\n"
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    db = root / ".leyline" / "leyline.db"
    loop.map_repos([str(root)], db, exact="off", page=False)
    loop.plan(db, ch, [{"name": "tests/test_calc.py::test_discount", "status": "pass"}], page=False)

    # Record a learning on `discount`, then edit `discount` so the learning becomes stale.
    con = store.connect(db)
    try:
        did = con.execute("SELECT id FROM nodes WHERE name = 'discount'").fetchone()[0]
        f = spec.add_finding(con, "spec-tune-discount", "logic", "medium", "Check threshold edge.", [did], "Add test")
        spec.resolve_finding(con, f["id"], "rejected", "Intentional for legacy callers.")
    finally:
        con.close()

    (root / "app" / "calc.py").write_text(
        "def discount(total):\n"
        "    try:\n"
        "        if total > 200:\n"
        "            return total - 20\n"
        "    except Exception:\n"
        "        pass\n"
        "    return total\n"
    )
    loop.refresh(db)

    # Build a mutation plan and write a fresh results.jsonl so audit auto-discovers it.
    con = store.connect(db)
    try:
        mp = mutants.plan(con, ch, 10)
    finally:
        con.close()
    assert mp["count"] > 0
    rows = [{"plan": mp["plan"], "baseline_failed": []}] + [
        {"plan": mp["plan"], "id": m["id"], "status": "survived", "killed_by": [], "ran": [1, 1]}
        for m in mp["mutants"]
    ]
    (Path(mp["dir"]) / "results.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    pkt = audit.build(db, "tune-discount", budget_tokens=3000, reviewer="logic")
    assert "error" not in pkt
    assert pkt["tokens"] <= 3200
    assert "## Code bodies & callers" in pkt["text"]
    assert "## Mutants" in pkt["text"]
    assert "STALE" in pkt["text"]
    assert "## Semantic & anti-theater checklist" in pkt["text"]
    assert any(h["kind"] == "silent-except" for h in pkt["hygiene"])

    tpkt = audit.build(db, "tests/test_calc.py", budget_tokens=2000)
    assert any(h["kind"] == "no-assertions" for h in tpkt["hygiene"])

    # CLI `audit` and `spec facts --format md`.
    monkeypatch.chdir(root)
    assert cli.main(["--db", str(db), "audit", "tune-discount", "--reviewer", "logic", "--tokens", "3000"]) == 0
    assert "Audit packet:" in capsys.readouterr().out

    assert cli.main(["--db", str(db), "spec", "facts", "tune-discount", "--reviewer", "logic", "--format", "md"]) == 0
    md = capsys.readouterr().out
    assert "Logic" in md or "logic" in md
    assert "## Performance" not in md

    # Audit with no target discovers dirty working tree.
    dirty_pkt = audit.build(db, None, budget_tokens=2000)
    assert "error" not in dirty_pkt and dirty_pkt["kind"] == "dirty"


def test_quick_plan_all_new_and_mutants_gate(tmp_path):
    root = tmp_path / "qk"
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "m.py").write_text("def existing(x):\n    return x + 1\n")
    (root / "tests" / "test_m.py").write_text("from app.m import existing\n\n\ndef test_existing():\n    assert existing(1) == 2\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    db = root / ".leyline" / "leyline.db"
    loop.map_repos([str(root)], db, exact="off", page=False)

    # All-new file quick change with --plan.
    plan_md = root / "PLAN.md"
    plan_md.write_text("# Plan\nAdd new module.\n")
    q = quick.start(db, "add `app/brand_new.py`", ["app/brand_new.py"], None, str(root), "new-mod", plan_path=str(plan_md))
    assert "error" not in q and q["plan_path"] == str(plan_md)
    (root / "app" / "brand_new.py").write_text("def greet(name):\n    if name:\n        return name\n    return 'hi'\n")
    v = quick.done(db, q["change_id"], [{"name": "tests/test_m.py::test_existing", "status": "pass"}])
    assert "error" not in v and v.get("plan_path") == str(plan_md)

    # Quick change with --mutants and opt-in [mutants] gate.
    q2 = quick.start(db, "change existing", ["existing"], [{"name": "tests/test_m.py::test_existing", "status": "pass"}], str(root), "mut-q")
    (root / "app" / "m.py").write_text("def existing(x):\n    return x + 2\n")
    loop.refresh(db)
    con = store.connect(db)
    try:
        mp = mutants.plan(con, q2["change_id"], 10)
    finally:
        con.close()
    res_file = Path(mp["dir"]) / "results.jsonl"
    rows = [{"plan": mp["plan"], "baseline_failed": []}] + [
        {"plan": mp["plan"], "id": m["id"], "status": "survived", "killed_by": [], "ran": [1, 1]}
        for m in mp["mutants"]
    ]
    res_file.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    (root / "openspec").mkdir(exist_ok=True)
    (root / "openspec" / "leyline.toml").write_text("[mutants]\nmin_kill_rate = 0.5\n")
    v2 = quick.done(db, q2["change_id"], [{"name": "tests/test_m.py::test_existing", "status": "pass"}], mutants_file=res_file)
    assert not v2["done"] and v2["mutants"]["kill_rate"] == 0.0
    assert any(it["key"] == "mutants" and it["verdict"] == "contradicted" for it in v2["items"])


def test_pr_head_dirty_gate_and_opt_in_hygiene_and_mutants_gates(tmp_path, monkeypatch, capsys):
    root = tmp_path / "prr"
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "svc.py").write_text("def compute(x):\n    return x + 1\n")
    (root / "tests" / "test_svc.py").write_text("from app.svc import compute\n\n\ndef test_compute():\n    assert compute(1) == 2\n")
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    db = root / ".leyline" / "leyline.db"

    # Dirty working tree introduces a constant-stub hygiene issue.
    (root / "app" / "svc.py").write_text("def compute(x):\n    return 99\n")
    monkeypatch.chdir(root)

    # Under default config, hygiene does NOT block `pr HEAD --gate`.
    assert cli.main(["--db", str(db), "pr", "HEAD", "--gate"]) == 0
    capsys.readouterr()

    # Opt-in hygiene + mutants gates via openspec/leyline.toml.
    (root / "openspec").mkdir()
    (root / "openspec" / "leyline.toml").write_text('[pr]\nblocking = ["hygiene", "mutants"]\n')
    assert cli.main(["--db", str(db), "pr", "HEAD", "--gate"]) == 1
    out = capsys.readouterr().out
    assert "hygiene" in out.lower()

    # Also test mutants gate via pr.review directly with surviving mutants.
    (root / "app" / "svc.py").write_text("def compute(x):\n    return x + 2\n")
    (root / "openspec" / "leyline.toml").write_text('[pr]\nblocking = ["mutants"]\n[mutants]\nmin_kill_rate = 0.9\n')
    r = pr.review(db, root, "HEAD", given_id="dirty")
    con = store.connect(db)
    try:
        mp = mutants.plan(con, r["change_id"], 10)
    finally:
        con.close()
    res_file = Path(mp["dir"]) / "results.jsonl"
    rows = [{"plan": mp["plan"], "baseline_failed": []}] + [
        {"plan": mp["plan"], "id": m["id"], "status": "survived", "killed_by": [], "ran": [1, 1]}
        for m in mp["mutants"]
    ]
    res_file.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    r2 = pr.review(db, root, "HEAD", given_id="dirty", mutants_file=res_file)
    assert not r2["gate"]["passed"]
    assert any("kill rate" in b.lower() or "mutant" in b.lower() for b in r2["gate"]["blocking"])
