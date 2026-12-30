"""Single-call budgeted audit packet for adversarial and anti-theater code reviews.

Packs high-signal static leads, hygiene checks, auto-discovered fresh mutant results,
applicable past decisions (learnings), source bodies with caller sites (>=50% of the
token budget), and a compact semantic/anti-theater checklist into one Markdown packet.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Optional

from . import context as ctx_mod, diff, hygiene, learnings, mutants as mutants_mod, pr, query, quick, spec, store

CHARS_PER_TOKEN = 4
MIN_BUDGET = 1000
MAX_BUDGET = 12000

CHECKLIST = (
    "Does every changed or added function compute real results from its inputs (no constant stubs, placeholders, or ignored args)?",
    "Do silent `except` handlers, fallback defaults, or missing dict keys hide real failures instead of raising or propagating them?",
    "Do newly written fields and helpers actually get read/called along the real execution path (not dead or test-only wiring)?",
    "Are edge cases covered: empty/null inputs, boundary values, error paths, ordering, and concurrent or repeated calls?",
    "Do tests assert observable outputs and invariants rather than just executing lines without checking results?",
    "Do callers, other ends of crossed channels, and stale past decisions (learnings) still agree with the new behavior?",
)


def _nodes_in_files(con, paths: list[str]) -> list[str]:
    if not paths:
        return []
    norm = [p.strip().lstrip("./") for p in paths if p and p.strip()]
    if not norm:
        return []
    rows = con.execute(
        "SELECT id, path FROM nodes WHERE layer = 'fact' AND kind IN ('callable', 'type', 'field', 'test')"
        " AND path IS NOT NULL"
    ).fetchall()
    out = []
    for r in rows:
        rp = r["path"].lstrip("./")
        if any(rp == w or rp.endswith("/" + w) for w in norm):
            out.append(r["id"])
    return out


def _git_changed_files(root: Path, base: Optional[str] = None) -> list[str]:
    files: set[str] = set()
    try:
        if base:
            out = subprocess.run(
                ["git", "-C", str(root), "diff", "--name-only", base],
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15,
            )
            if out.returncode == 0:
                files.update(ln.strip() for ln in out.stdout.splitlines() if ln.strip())
        st = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "-z", "--untracked-files=all"],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=15,
        )
        if st.returncode == 0 and st.stdout:
            parts = st.stdout.decode("utf-8", errors="replace").split("\0")
            i = 0
            while i < len(parts):
                entry = parts[i]
                i += 1
                if len(entry) > 3:
                    code, rel = entry[:2], entry[3:]
                    if "R" in code or "C" in code:
                        i += 1
                    if rel and not rel.startswith(".leyline/"):
                        files.add(rel)
    except (OSError, subprocess.SubprocessError):
        pass
    return sorted(files)


def _leads_from_facts(facts: dict, reviewer: Optional[str]) -> list[str]:
    """Extract concise non-empty static leads from spec/pr/quick review_facts."""
    out: list[str] = []
    sections = ("logic", "performance") if reviewer is None else (reviewer,)
    for sec_name in sections:
        sec = facts.get(sec_name)
        if not isinstance(sec, dict):
            continue
        for key, val in sec.items():
            if key in ("ask", "speed_tests_note"):
                continue
            if isinstance(val, list) and val:
                labels = []
                for item in val[:6]:
                    if isinstance(item, dict):
                        lbl = (item.get("name") or item.get("field") or item.get("changed")
                               or item.get("removed") or item.get("new") or item.get("pattern") or "")
                        if lbl:
                            labels.append(f"`{lbl}`")
                    elif isinstance(item, str):
                        labels.append(item[:80])
                more = f" (+{len(val) - 6} more)" if len(val) > 6 else ""
                if labels:
                    out.append(f"[{sec_name}] {key.replace('_', ' ')}: {', '.join(labels)}{more}")
                else:
                    out.append(f"[{sec_name}] {key.replace('_', ' ')}: {len(val)} item(s)")
            elif isinstance(val, dict):
                for dk, dv in val.items():
                    if isinstance(dv, list) and dv:
                        out.append(f"[{sec_name}] {key.replace('_', ' ')} ({dk}): {len(dv)} item(s)")
    return out


def _fresh_mutants(con, store_name: Optional[str]) -> Optional[dict]:
    if not store_name:
        return None
    res_path = mutants_mod.plan_dir(con, store_name) / "results.jsonl"
    if not res_path.is_file():
        return None
    res = mutants_mod.read_results(con, store_name, res_path)
    if "error" in res:
        return None
    return mutants_mod.page_data(res)


def _format_mutants(md: Optional[dict]) -> list[str]:
    if not md:
        return []
    rate = f"{md['kill_rate']:.1%} ({md['killed']}/{md['effective']})" if md.get("kill_rate") is not None else "n/a"
    L = [f"## Mutants (plan {md['plan']}, kill rate {rate})", ""]
    if md.get("zero_kill_functions"):
        L.append("- Zero-kill functions: " + ", ".join(f"`{fn}`" for fn in md["zero_kill_functions"][:8]))
    for x in (md.get("survived") or [])[:6]:
        L.append(f"- Survived: `{x['at']}` in `{x['function']}`: `{x['before']}` -> `{x['after']}` ({x['operator']})")
    if len(md.get("survived") or []) > 6:
        L.append(f"- and {len(md['survived']) - 6} more survivors")
    if not md.get("survived"):
        L.append("- No surviving mutants recorded.")
    return L


def _format_learnings(items: list[dict]) -> list[str]:
    if not items:
        return []
    L = ["## Past decisions (learnings)", ""]
    for x in items[:8]:
        tag = " [STALE: code changed]" if x.get("stale") else ""
        reason = x.get("reason") or x.get("claim") or ""
        L.append(f"- `{x.get('id', '')}`{tag}: {reason[:160]}")
    if len(items) > 8:
        L.append(f"- and {len(items) - 8} more")
    return L


def _snapshot_changed_ids(con, cid: str) -> tuple[set[str], set[str]]:
    snap = diff.snapshot_path(con, cid)
    if not snap.exists():
        return set(), set()
    before = diff._open(snap)
    try:
        nodes = diff.compare(before, con)["nodes"]
    finally:
        before.close()
    changed = {n["id"] for k in ("edited", "resigned", "types_edited") for n in nodes.get(k, ())}
    added = {n["id"] for n in nodes.get("added", ())}
    return changed, added


def build(db: str | Path, target: Optional[str] = None, budget_tokens: int = 4000,
          reviewer: Optional[str] = None, files: Optional[list[str]] = None,
          base: Optional[str] = None) -> dict:
    """Build a budgeted single-call audit packet for a change, PR, quick fix, file list, symbol, or dirty tree."""
    from . import loop
    budget_tokens = max(MIN_BUDGET, min(MAX_BUDGET, int(budget_tokens or 4000)))
    if reviewer is not None and reviewer not in ("logic", "performance"):
        return {"error": f"reviewer must be 'logic' or 'performance', got {reviewer!r}"}
    db_path = Path(db)
    if not db_path.is_file():
        return {"error": f"no store at {db_path}. Run `leyline map` first."}
    loop.refresh(db_path)
    con = store.connect(db_path)
    try:
        kind = "target"
        label = target or ""
        cid: Optional[str] = None
        store_name: Optional[str] = None
        changed_ids: set[str] = set()
        added_ids: set[str] = set()
        focus_ids: list[str] = []
        leads: list[str] = []

        if files:
            kind = "files"
            label = ", ".join(files[:4]) + (f" (+{len(files) - 4} more)" if len(files) > 4 else "")
            changed_ids = set(_nodes_in_files(con, files))
            focus_ids = sorted(changed_ids)
        elif target and target.startswith("quick-") and quick.stored(con, target) is not None:
            kind = "quick"
            cid = store_name = target
            rf = quick.review_facts(con, cid, reviewer=None)
            if "error" in rf:
                return rf
            leads = _leads_from_facts(rf, reviewer)
            changed_ids, added_ids = _snapshot_changed_ids(con, cid)
            focus_ids = sorted(changed_ids | added_ids)
        elif target and target.startswith("pr-") and pr.stored(con, target) is not None:
            kind = "pr"
            cid = store_name = target
            rf = pr.review_facts(con, cid, reviewer=None)
            if "error" in rf:
                return rf
            leads = _leads_from_facts(rf, reviewer)
            changed_ids, added_ids = _snapshot_changed_ids(con, cid)
            focus_ids = sorted(changed_ids | added_ids)
        elif target:
            folder = loop.find_change(target, db_path)
            if folder is None and target.startswith("spec-"):
                folder = loop.find_change(target[5:], db_path)
            if folder is not None and ((folder / "tasks.md").is_file() or (folder / "proposal.md").is_file()):
                kind = "spec"
                cid = "spec-" + folder.name
                store_name = folder.name
                label = folder.name
                rf = spec.review_facts(con, folder, reviewer=None)
                if "error" not in rf:
                    leads = _leads_from_facts(rf, reviewer)
                ch, ad = _snapshot_changed_ids(con, cid)
                if ch or ad:
                    changed_ids, added_ids = ch, ad
                else:
                    for row in con.execute("SELECT nodes FROM spec_items WHERE change_id = ? AND kind = 'task'", (cid,)):
                        changed_ids.update(json.loads(row[0] or "[]"))
                focus_ids = sorted(changed_ids | added_ids)
            else:
                found = query.find(con, target)
                if "error" in found:
                    hits = _nodes_in_files(con, [target])
                    if not hits:
                        return {"error": found["error"]}
                    kind = "file"
                    changed_ids = set(hits)
                    focus_ids = sorted(changed_ids)
                else:
                    nid = found["id"]
                    node_row = query._node(con, nid)
                    nkind = node_row["kind"] if node_row else ""
                    kind = nkind or "node"
                    if nkind in ("file", "module"):
                        col = "file_id" if nkind == "file" else "module_id"
                        inner = [r[0] for r in con.execute(
                            f"SELECT a.node_id FROM ancestry a JOIN nodes n ON n.id = a.node_id"
                            f" WHERE a.{col} = ? AND n.kind IN ('callable', 'type', 'field', 'test')", (nid,)
                        )]
                        changed_ids = set(inner or [nid])
                        focus_ids = sorted(changed_ids)
                    else:
                        changed_ids = {nid}
                        focus_ids = [nid]
        else:
            roots = list(store.roots(con).values())
            dirty = _git_changed_files(roots[0], base) if roots else []
            if not dirty:
                return {"error": "no target given and no uncommitted changes found; pass a change id, symbol, file, or --files"}
            kind = "diff" if base else "dirty"
            label = f"diff vs {base}" if base else "working tree"
            changed_ids = set(_nodes_in_files(con, dirty))
            focus_ids = sorted(changed_ids)

        hygiene_items = hygiene.check(con, changed_ids, added_ids)
        mutants_data = _fresh_mutants(con, store_name)
        learning_items = learnings.applying(con, cid or "", sorted(changed_ids | added_ids))

        # Reserve >=50% of the token budget for actual source bodies and caller sites.
        body_budget = max(600, min(8000, int(budget_tokens * 0.55)))
        ctx = ctx_mod.build(con, focus_ids[:20], body_budget, bodies=True) if focus_ids else None
        code_text = ctx["text"].rstrip() if ctx and "error" not in ctx else ""

        max_chars = budget_tokens * CHARS_PER_TOKEN
        header = [f"# Audit packet: {label or target or kind}",
                  f"Kind: {kind} | Reviewer: {reviewer or 'all'} | Focus nodes: {len(focus_ids)} | Budget: ~{budget_tokens} tokens"]
        leads_sec = (["## Static leads", ""] + [f"- {ln}" for ln in leads[:15]]) if leads else []
        hygiene_sec = hygiene.summary_lines(hygiene_items, limit=12)
        if hygiene_sec and hygiene_sec[0] == "":
            hygiene_sec = hygiene_sec[1:]
        mutants_sec = _format_mutants(mutants_data)
        learnings_sec = _format_learnings(learning_items)
        checklist_sec = ["## Semantic & anti-theater checklist", ""] + [f"- [ ] {q}" for q in CHECKLIST]
        code_sec = ["## Code bodies & callers", "", code_text] if code_text else []

        def join_sections(secs: list[list[str]]) -> str:
            return "\n\n".join("\n".join(s) for s in secs if s) + "\n"

        ordered = [header, leads_sec, hygiene_sec, mutants_sec, learnings_sec, code_sec, checklist_sec]
        text = join_sections(ordered)
        # If over budget, trim metadata sections first while preserving code bodies.
        if len(text) > max_chars:
            for idx, cap in ((1, 6), (2, 6), (3, 5), (4, 4)):
                if len(text) <= max_chars:
                    break
                if len(ordered[idx]) > cap:
                    ordered[idx] = ordered[idx][:cap] + ["- ... (trimmed for budget)"]
                    text = join_sections(ordered)
        if len(text) > max_chars and code_sec:
            other_len = len(join_sections([s for i, s in enumerate(ordered) if i != 5]))
            allow_code = max(int(max_chars * 0.5), max_chars - other_len - 80)
            if len(code_text) > allow_code:
                ordered[5] = ["## Code bodies & callers", "", code_text[:allow_code].rstrip() + "\n... (trimmed)"]
                text = join_sections(ordered)
        return {
            "target": label or target or kind,
            "kind": kind,
            "tokens": max(1, len(text) // CHARS_PER_TOKEN),
            "budget_tokens": budget_tokens,
            "hygiene": hygiene_items,
            "mutants": mutants_data,
            "learnings": learning_items,
            "leads": leads,
            "text": text,
        }
    finally:
        con.close()
