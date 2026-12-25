"""Zero-tolerance AST architecture boundary tests for hacknews2md_v3."""

from __future__ import annotations

import ast
import collections
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOTS = ("publisher_core", "hn_publisher", "ph_publisher", "scripts")
HN_ONLY_OPTIONAL_DEPS = frozenset(
    {
        "selenium",
        "playwright",
        "google",
        "crawl4ai",
        "scrapling",
        "twscrape",
        "youtube_transcript_api",
        "pypdf",
        "PyPDF2",
    }
)


def _module_name(rel: Path) -> str:
    parts = rel.with_suffix("").parts
    return ".".join(parts[:-1]) if parts[-1] == "__init__" else ".".join(parts)


def _scan_graph() -> tuple[dict[str, set[str]], dict[tuple[str, str], set[str]], dict[str, set[str]]]:
    mod_files: dict[str, Path] = {}
    trees: dict[str, ast.AST] = {}
    for pkg in PACKAGE_ROOTS:
        p = REPO_ROOT / pkg
        if not p.exists():
            continue
        for f in sorted(p.rglob("*.py")):
            rel = f.relative_to(REPO_ROOT)
            mod = _module_name(rel)
            mod_files[mod] = rel
            trees[mod] = ast.parse(f.read_text(encoding="utf-8", errors="ignore"))

    adj: dict[str, set[str]] = collections.defaultdict(set)
    pkg_edges: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    external_roots: dict[str, set[str]] = collections.defaultdict(set)
    for mod, tree in trees.items():
        rel_str = mod_files[mod].as_posix()
        sp = mod.split(".")[0]
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                targets = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for t in targets:
                dp = t.split(".")[0]
                external_roots[sp].add(dp)
                if dp in PACKAGE_ROOTS:
                    if dp != sp:
                        pkg_edges[(sp, dp)].add(rel_str)
                    parts = t.split(".")
                    for k in range(len(parts), 0, -1):
                        cand = ".".join(parts[:k])
                        if cand in mod_files and cand != mod:
                            adj[mod].add(cand)
                            break
    return adj, pkg_edges, external_roots


def _tarjan_sccs(adj: dict[str, set[str]]) -> list[tuple[str, ...]]:
    nodes = set(adj.keys())
    for ts in adj.values():
        nodes.update(ts)
    idx = 0
    stack: list[str] = []
    on_s: set[str] = set()
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    sccs: list[tuple[str, ...]] = []

    def sc(v: str) -> None:
        nonlocal idx
        indices[v] = low[v] = idx
        idx += 1
        stack.append(v)
        on_s.add(v)
        for w in sorted(adj.get(v, ())):
            if w not in indices:
                sc(w)
                low[v] = min(low[v], low[w])
            elif w in on_s:
                low[v] = min(low[v], indices[w])
        if low[v] == indices[v]:
            comp = []
            while True:
                w = stack.pop()
                on_s.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                sccs.append(tuple(sorted(comp)))

    for n in sorted(nodes):
        if n not in indices:
            sc(n)
    return sorted(sccs)


def test_zero_module_level_cycles() -> None:
    adj, _, _ = _scan_graph()
    assert _tarjan_sccs(adj) == []


def test_strict_unidirectional_3_package_dag() -> None:
    _, pkg_edges, external_roots = _scan_graph()

    # publisher_core is strictly bottom layer
    for forbidden in ("hn_publisher", "ph_publisher", "scripts"):
        assert not pkg_edges.get(("publisher_core", forbidden)), pkg_edges.get(("publisher_core", forbidden))
    assert not (external_roots["publisher_core"] & HN_ONLY_OPTIONAL_DEPS)

    # ph_publisher is isolated from hn_publisher, scripts, and HN optional deps
    for forbidden in ("hn_publisher", "scripts"):
        assert not pkg_edges.get(("ph_publisher", forbidden)), pkg_edges.get(("ph_publisher", forbidden))
    assert not (external_roots["ph_publisher"] & HN_ONLY_OPTIONAL_DEPS)

    # hn_publisher never imports ph_publisher or scripts
    for forbidden in ("ph_publisher", "scripts"):
        assert not pkg_edges.get(("hn_publisher", forbidden)), pkg_edges.get(("hn_publisher", forbidden))

    # Zero bidirectional package pairs
    for a in PACKAGE_ROOTS:
        for b in PACKAGE_ROOTS:
            if a < b:
                assert not (pkg_edges.get((a, b)) and pkg_edges.get((b, a))), f"Cycle between {a} and {b}"


def test_zero_sys_path_hacks_across_all_packages() -> None:
    offenders: list[str] = []
    for pkg in ("publisher_core", "hn_publisher", "ph_publisher"):
        for f in sorted((REPO_ROOT / pkg).rglob("*.py")):
            txt = f.read_text(encoding="utf-8", errors="ignore")
            if "sys.path.insert" in txt or "load_project_function" in txt:
                offenders.append(f.relative_to(REPO_ROOT).as_posix())
    assert offenders == []
