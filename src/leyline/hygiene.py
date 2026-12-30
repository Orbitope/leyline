"""Deterministic hygiene and anti-theater checks on changed and added code.

Runs statically against the map graph and source AST (Python) — never executes user code.
Each finding is a lead for a reviewer or developer, returned as:
    {"kind", "severity", "node_id", "name", "path", "line", "detail"}
"""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Optional

from . import store

_IDENT_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{2,}$")
_TEST_FILE = re.compile(r"(^|/)(tests?|spec|specs|__tests__)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$|Tests?\.cs$")
_DYNAMIC_ATTR = re.compile(r"\b(?:getattr|__dict__|vars|asdict)\s*\(")
_ASSERT_CALL = re.compile(r"^(?:assert|expect|check|verify)", re.I)
_SKIP_TYPES = {"BaseModel", "NamedTuple", "TypedDict", "Enum", "IntEnum", "StrEnum", "Protocol", "ABC"}


def _is_const_expr(node: Optional[ast.AST]) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_const_expr(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(_is_const_expr(k) and _is_const_expr(v) for k, v in zip(node.keys, node.values))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub, ast.Not)):
        return _is_const_expr(node.operand)
    return False


def _decorator_names(node: ast.AST) -> set[str]:
    names = set()
    for d in getattr(node, "decorator_list", ()):
        if isinstance(d, ast.Call):
            d = d.func
        if isinstance(d, ast.Name):
            names.add(d.id)
        elif isinstance(d, ast.Attribute):
            names.add(d.attr)
    return names


def _base_names(cls: ast.ClassDef) -> set[str]:
    out = set()
    for b in cls.bases:
        if isinstance(b, ast.Name):
            out.add(b.id)
        elif isinstance(b, ast.Attribute):
            out.add(b.attr)
        elif isinstance(b, ast.Subscript):
            v = b.value
            if isinstance(v, ast.Name):
                out.add(v.id)
            elif isinstance(v, ast.Attribute):
                out.add(v.attr)
    return out


def _strip_doc(body: list[ast.stmt]) -> list[ast.stmt]:
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
        return body[1:]
    return body


def _levenshtein_le2(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 2:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > 2:
            return False
        prev = cur
    return prev[-1] <= 2


def _read_source(roots: dict, repo_id: Optional[str], rel: Optional[str], cache: dict) -> Optional[str]:
    if not repo_id or not rel:
        return None
    key = (repo_id, rel)
    if key in cache:
        return cache[key]
    root = roots.get(repo_id)
    if root is None:
        cache[key] = None
        return None
    full = Path(root) / rel
    if not full.is_file() or not store.inside(full, root):
        cache[key] = None
        return None
    try:
        text = full.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        text = None
    cache[key] = text
    return text


def _parse_ast(text: str, cache: dict, key: tuple) -> Optional[ast.Module]:
    if key in cache:
        return cache[key]
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        tree = None
    cache[key] = tree
    return tree


def _param_read_before_del(fn: ast.FunctionDef | ast.AsyncFunctionDef, name: str) -> bool:
    """True if `name` is loaded inside `fn` (excluding nested defs that shadow it, and ignoring `del name`)."""
    def walk_block(stmts: list[ast.stmt], deleted: bool) -> tuple[bool, bool]:
        for stmt in stmts:
            if isinstance(stmt, ast.Delete):
                for t in stmt.targets:
                    if isinstance(t, ast.Name) and t.id == name:
                        deleted = True
                    else:
                        if _expr_loads(t, name) and not deleted:
                            return True, deleted
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                # Check defaults/decorators on nested definitions
                if not deleted and _def_header_loads(stmt, name):
                    return True, deleted
                if not _shadows(stmt, name):
                    if isinstance(stmt, ast.ClassDef):
                        hit, _ = walk_block(stmt.body, deleted)
                    else:
                        hit, _ = walk_block(stmt.body, deleted)
                    if hit:
                        return True, deleted
                continue
            if isinstance(stmt, ast.If):
                if not deleted and _expr_loads(stmt.test, name):
                    return True, deleted
                hb, db = walk_block(stmt.body, deleted)
                he, de = walk_block(stmt.orelse, deleted)
                if hb or he:
                    return True, deleted
                deleted = db and de
                continue
            for child in ast.iter_child_nodes(stmt):
                if isinstance(child, ast.stmt):
                    hit, deleted = walk_block([child], deleted)
                    if hit:
                        return True, deleted
                elif not deleted and _expr_loads(child, name):
                    return True, deleted
        return False, deleted

    hit, _ = walk_block(fn.body, False)
    return hit


def _shadows(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef, name: str) -> bool:
    if isinstance(node, ast.ClassDef):
        return False
    args = node.args
    all_a = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
    if args.vararg:
        all_a.append(args.vararg)
    if args.kwarg:
        all_a.append(args.kwarg)
    return any(a.arg == name for a in all_a)


def _def_header_loads(node: ast.AST, name: str) -> bool:
    for d in getattr(node, "decorator_list", ()):
        if _expr_loads(d, name):
            return True
    if isinstance(node, ast.ClassDef):
        return any(_expr_loads(b, name) for b in node.bases)
    args = node.args
    return any(_expr_loads(x, name) for x in list(args.defaults) + [d for d in args.kw_defaults if d is not None])


def _expr_loads(node: ast.AST, name: str) -> bool:
    if isinstance(node, ast.Lambda):
        params = {a.arg for a in list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs)}
        if node.args.vararg:
            params.add(node.args.vararg.arg)
        if node.args.kwarg:
            params.add(node.args.kwarg.arg)
        if any(_expr_loads(d, name) for d in list(node.args.defaults) + [x for x in node.args.kw_defaults if x is not None]):
            return True
        if name in params:
            return False
        return _expr_loads(node.body, name)
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load):
            return True
    return False


def _has_assertion(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for n in ast.walk(fn):
        if isinstance(n, ast.Assert):
            return True
        if isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name) and _ASSERT_CALL.match(f.id):
                return True
            if isinstance(f, ast.Attribute):
                if _ASSERT_CALL.match(f.attr):
                    return True
                if f.attr in ("raises", "warns", "fail") and isinstance(f.value, ast.Name) and f.value.id == "pytest":
                    return True
    return False


def _enclosing_class(tree: ast.Module, target: ast.AST) -> Optional[ast.ClassDef]:
    for n in ast.walk(tree):
        if isinstance(n, ast.ClassDef) and target in n.body:
            return n
    return None


def _all_string_keys_in_repo(con, roots: dict, src_cache: dict) -> tuple[dict[str, int], dict[str, set[str]]]:
    """Count occurrences of identifier-like quoted keys across mapped files, and collect per-file key sets."""
    total: dict[str, int] = defaultdict(int)
    by_file: dict[str, set[str]] = defaultdict(set)
    pat = re.compile(r"""['"]([A-Za-z_][A-Za-z0-9_]{2,})['"]""")
    for r in con.execute("SELECT repo_id, path FROM nodes WHERE layer = 'fact' AND kind = 'file' AND path IS NOT NULL"):
        text = _read_source(roots, r["repo_id"], r["path"], src_cache)
        if not text:
            continue
        seen_here = pat.findall(text)
        for k in seen_here:
            total[k] += 1
        by_file[r["path"]].update(seen_here)
    return total, by_file


def _write_only_fields(con, ids: set[str], roots: dict, src_cache: dict, ast_cache: dict) -> list[dict]:
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    # Fields directly in ids, plus fields owned by types in ids.
    fields = con.execute(
        f"SELECT id, name, parent_id, repo_id, path, span_start FROM nodes WHERE layer = 'fact' AND kind = 'field'"
        f" AND (id IN ({marks}) OR parent_id IN ({marks})"
        f" OR id IN (SELECT dst_id FROM edges WHERE kind = 'writes' AND src_id IN ({marks})))",
        sorted(ids) * 3,
    ).fetchall()
    out = []
    for f in fields:
        fid = f["id"]
        writes = con.execute(
            "SELECT COUNT(*) FROM edges WHERE kind = 'writes' AND dst_id = ?", (fid,)
        ).fetchone()[0]
        if writes < 1:
            continue
        reads = con.execute(
            "SELECT COUNT(*) FROM edges WHERE kind = 'reads' AND dst_id = ?", (fid,)
        ).fetchone()[0]
        if reads > 0:
            continue
        parent = con.execute("SELECT name, attrs, span_start, span_end FROM nodes WHERE id = ?", (f["parent_id"],)).fetchone()
        text = _read_source(roots, f["repo_id"], f["path"], src_cache)
        if text and f["path"] and f["path"].endswith(".py"):
            tree = _parse_ast(text, ast_cache, (f["repo_id"], f["path"]))
            if tree and parent:
                cls = next((n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == parent["name"]), None)
                if cls is not None:
                    decs = _decorator_names(cls)
                    bases = _base_names(cls)
                    if "dataclass" in decs or (bases & _SKIP_TYPES):
                        continue
            if _DYNAMIC_ATTR.search(text):
                continue
            # Double check raw text doesn't read `.name` more often than assignments to `.name`
            pat_assign = re.compile(rf"(?:\.|self\.|cls\.){re.escape(f['name'])}\s*(?::[^=\n]+)?=(?!=)")
            pat_any = re.compile(rf"\.{re.escape(f['name'])}\b")
            n_any = len(pat_any.findall(text))
            n_assign = len(pat_assign.findall(text))
            if n_any > n_assign:
                continue
        elif text and _DYNAMIC_ATTR.search(text):
            continue
        out.append({
            "kind": "write-only-field",
            "severity": "medium",
            "node_id": fid,
            "name": f"{parent['name']}.{f['name']}" if parent else f["name"],
            "path": f["path"] or "",
            "line": f["span_start"] or 1,
            "detail": f"written in {writes} place{'s' if writes != 1 else ''} with no recorded reads",
        })
    return out


def check(con, changed_ids: set[str] | list[str], added_ids: set[str] | list[str]) -> list[dict]:
    """Run static hygiene and anti-theater checks on changed and added nodes."""
    ids = set(changed_ids or ()) | set(added_ids or ())
    if not ids:
        return []
    roots = store.roots(con)
    src_cache: dict = {}
    ast_cache: dict = {}
    findings: list[dict] = []
    seen_keys: set[tuple] = set()

    def add(item: dict) -> None:
        key = (item["kind"], item["path"], item["line"], item["name"])
        if key not in seen_keys:
            seen_keys.add(key)
            findings.append(item)

    # 1. Graph check: write-only-field
    for item in _write_only_fields(con, ids, roots, src_cache, ast_cache):
        add(item)

    # Load changed/added callable/test nodes for Python AST checks
    marks = ",".join("?" * len(ids))
    rows = con.execute(
        f"SELECT id, kind, name, parent_id, repo_id, path, span_start, span_end, attrs FROM nodes"
        f" WHERE layer = 'fact' AND kind IN ('callable', 'test') AND id IN ({marks})",
        sorted(ids),
    ).fetchall()
    if not rows:
        return findings

    # Lazily compute repo-wide quoted string key counts only if we see a `.get("key", ...)` call
    repo_keys: Optional[tuple[dict[str, int], dict[str, set[str]]]] = None
    override_cache: dict[str, bool] = {}

    def is_override_on_map(node_id: str) -> bool:
        if node_id not in override_cache:
            row = con.execute(
                "SELECT 1 FROM edges WHERE kind IN ('overrides', 'implements') AND src_id = ? LIMIT 1", (node_id,)
            ).fetchone()
            override_cache[node_id] = row is not None
        return override_cache[node_id]

    for r in rows:
        path = r["path"] or ""
        if not path.endswith(".py") or not r["span_start"]:
            continue
        text = _read_source(roots, r["repo_id"], path, src_cache)
        if not text:
            continue
        tree = _parse_ast(text, ast_cache, (r["repo_id"], path))
        if tree is None:
            continue
        start, end = r["span_start"], r["span_end"] or r["span_start"]
        # Match the AST FunctionDef/AsyncFunctionDef overlapping the node's span and name
        fn_node = None
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == r["name"]:
                if n.lineno <= start <= (n.end_lineno or n.lineno) or start <= n.lineno <= end:
                    fn_node = n
                    break
        if fn_node is None:
            continue
        decs = _decorator_names(fn_node)
        cls = _enclosing_class(tree, fn_node)
        cls_bases = _base_names(cls) if cls is not None else set()
        is_abstract = bool(decs & {"abstractmethod", "overload"}) or bool(cls_bases & {"Protocol", "ABC"})
        is_test_node = r["kind"] == "test" or r["name"].startswith("test_")
        is_fixture = "fixture" in decs
        is_test_file = bool(_TEST_FILE.search(path))
        display_name = f"{cls.name}.{r['name']}" if cls is not None else r["name"]
        body = _strip_doc(fn_node.body)

        # 7. no-assertions (test_* excluding @pytest.fixture)
        if r["name"].startswith("test_") and not is_fixture:
            if not _has_assertion(fn_node):
                add({
                    "kind": "no-assertions",
                    "severity": "high",
                    "node_id": r["id"],
                    "name": display_name,
                    "path": path,
                    "line": fn_node.lineno,
                    "detail": "test function has no assert, pytest.raises/warns/fail, or assert*/expect*/check*/verify* call",
                })

        # 4. placeholder-body
        if not is_abstract and not is_test_file:
            if body and all(
                (isinstance(s, ast.Pass)
                 or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis)
                 or (isinstance(s, ast.Raise) and (
                     (isinstance(s.exc, ast.Name) and s.exc.id == "NotImplementedError")
                     or (isinstance(s.exc, ast.Call) and isinstance(s.exc.func, ast.Name) and s.exc.func.id == "NotImplementedError")
                 )))
                for s in body
            ):
                add({
                    "kind": "placeholder-body",
                    "severity": "high",
                    "node_id": r["id"],
                    "name": display_name,
                    "path": path,
                    "line": fn_node.lineno,
                    "detail": "body is only pass, ..., or raise NotImplementedError",
                })

        # Collect non-self/cls positional & kwonly parameters
        params = [a.arg for a in list(fn_node.args.posonlyargs) + list(fn_node.args.args) + list(fn_node.args.kwonlyargs)]
        non_self = [p for p in params if p not in ("self", "cls")]

        # 2. unused-param
        if not is_abstract and not is_test_node and not is_test_file and "override" not in decs and not is_override_on_map(r["id"]):
            for p in non_self:
                if p.startswith("_"):
                    continue
                if not _param_read_before_del(fn_node, p):
                    add({
                        "kind": "unused-param",
                        "severity": "medium",
                        "node_id": r["id"],
                        "name": display_name,
                        "path": path,
                        "line": fn_node.lineno,
                        "detail": f"parameter `{p}` is never read before return or deletion",
                    })

        # 3. constant-stub (function and inline lambda)
        is_dunder = r["name"].startswith("__") and r["name"].endswith("__")
        if not is_abstract and not is_test_file and "property" not in decs and not is_dunder and non_self:
            if len(body) == 1 and isinstance(body[0], ast.Return) and _is_const_expr(body[0].value):
                add({
                    "kind": "constant-stub",
                    "severity": "high",
                    "node_id": r["id"],
                    "name": display_name,
                    "path": path,
                    "line": fn_node.lineno,
                    "detail": "takes parameters but only returns a constant literal/collection",
                })
        if not is_test_file:
            for sub in ast.walk(fn_node):
                if isinstance(sub, ast.Lambda):
                    lparams = [a.arg for a in list(sub.args.posonlyargs) + list(sub.args.args) + list(sub.args.kwonlyargs)]
                    if any(not p.startswith("_") for p in lparams) and _is_const_expr(sub.body):
                        add({
                            "kind": "constant-stub",
                            "severity": "medium",
                            "node_id": r["id"],
                            "name": display_name,
                            "path": path,
                            "line": sub.lineno,
                            "detail": "inline lambda takes parameters but returns a constant literal",
                        })

        # 5. silent-except
        for sub in ast.walk(fn_node):
            if isinstance(sub, ast.ExceptHandler):
                broad = sub.type is None or (
                    isinstance(sub.type, ast.Name) and sub.type.id in ("Exception", "BaseException")
                ) or (
                    isinstance(sub.type, ast.Tuple)
                    and any(isinstance(e, ast.Name) and e.id in ("Exception", "BaseException") for e in sub.type.elts)
                )
                if not broad:
                    continue
                ebody = sub.body
                if ebody and all(
                    isinstance(s, ast.Pass)
                    or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis)
                    or (isinstance(s, ast.Return) and _is_const_expr(s.value))
                    for s in ebody
                ):
                    add({
                        "kind": "silent-except",
                        "severity": "medium",
                        "node_id": r["id"],
                        "name": display_name,
                        "path": path,
                        "line": sub.lineno,
                        "detail": "broad except handler silently passes or returns a constant",
                    })

        # 6. orphan-dict-key
        if not is_test_file:
            for sub in ast.walk(fn_node):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "get"
                    and sub.args
                    and isinstance(sub.args[0], ast.Constant)
                    and isinstance(sub.args[0].value, str)
                ):
                    key = sub.args[0].value
                    if not _IDENT_KEY.match(key):
                        continue
                    if repo_keys is None:
                        repo_keys = _all_string_keys_in_repo(con, roots, src_cache)
                    total_keys, by_file = repo_keys
                    if total_keys.get(key, 0) <= 1:
                        near = sorted(k for k in by_file.get(path, ()) if _levenshtein_le2(key, k))[:3]
                        detail = f"`.get(\"{key}\", ...)` key does not appear elsewhere in mapped files"
                        if near:
                            detail += f" (similar in {path}: {', '.join(repr(k) for k in near)})"
                        add({
                            "kind": "orphan-dict-key",
                            "severity": "medium",
                            "node_id": r["id"],
                            "name": display_name,
                            "path": path,
                            "line": sub.lineno,
                            "detail": detail,
                        })

    findings.sort(key=lambda x: ({"high": 0, "medium": 1, "low": 2}.get(x["severity"], 3), x["path"], x["line"], x["kind"]))
    return findings


def summary_lines(items: Optional[list[dict]], limit: int = 8) -> list[str]:
    if not items:
        return []
    L = ["", f"**Hygiene leads** ({len(items)} static check{'s' if len(items) != 1 else ''}):"]
    for h in items[:limit]:
        L.append(f"- [{h['severity']}] `{h['kind']}` {h['name']} ({h['path']}:{h['line']}): {h['detail']}")
    if len(items) > limit:
        L.append(f"- and {len(items) - limit} more")
    return L
