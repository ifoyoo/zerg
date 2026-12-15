"""Offline evolution engine: signals -> memory / proposals / report.

This is the aggregation half of the loop described in ``notes/README.md``::

    data/evo/signals.jsonl --evolve--> memory.json / proposals.json / REPORT.md

Crawl-time signal collection (``crawl(evo=...)``) and the AST feature scan are
not part of this module yet; they are expected to append to ``signals.jsonl``.

``evolve()`` carries over the status of proposals it already knows about, so a
shipped entry is not proposed again; ``force=True`` rebuilds from signals only.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import orjson

from zerg.util import as_float, as_int, now_iso

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None

SIGNALS_NAME = "signals.jsonl"
MEMORY_NAME = "memory.json"
PROPOSALS_NAME = "proposals.json"
REPORT_NAME = "REPORT.md"

#: Distinct sites a signal needs before it is worth a proposal.
MIN_SITES_FOR_PROPOSAL = 2
#: Sites that score full confidence; more sites do not raise the score.
_SCORE_SITES = 3.0
#: Rule weights: a concrete helper outranks the generic feature histogram.
RULE_WEIGHTS = {"item-schema": 1.0, "feature-reuse": 0.6}
#: Error rate at which a spider earns a health pit.
ERROR_RATE_PIT = 0.25


class UnknownSpiderClass(ValueError):
    """The requested class is absent from the scanned module."""


def read_signals(path: str | Path) -> list[dict[str, Any]]:
    """Read ``signals.jsonl``. Blank lines are skipped; bad lines raise.

    POSIX takes a shared ``flock`` while reading; other platforms read unlocked.
    """
    path = Path(path)
    if not path.exists():
        return []
    with path.open("rb") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
        try:
            text = fh.read().decode("utf-8")
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    signals: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}: line {lineno}: invalid JSON: {exc.msg}") from exc
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("spider"), str)
            or not row["spider"]
        ):
            raise ValueError(f"{path}: line {lineno}: signal needs a spider name")
        signals.append(row)
    return signals


def append_signal(path: str | Path, signal: dict[str, Any]) -> None:
    """Append one signal line, serializing writers where the platform allows.

    POSIX takes an exclusive ``flock`` around the append. Without ``fcntl``
    (e.g. Windows) the line is still written in one ``O_APPEND`` call, but
    cross-process atomicity is not guaranteed.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(signal, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    with path.open("a+b") as fh:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.seek(0, os.SEEK_END)
            prefix = b""
            if fh.tell():
                fh.seek(-1, os.SEEK_END)
                if fh.read(1) != b"\n":
                    prefix = b"\n"
            fh.write(prefix + line + b"\n")
            fh.flush()
        finally:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


_CALL_FEATURES = {
    "extract_all": "parse.extract_all",
    "extract": "parse.extract",
    "css": "parse.css",
    "css_all": "parse.css_all",
    "css_first": "parse.css",
    "css_attr": "parse.css",
    "json": "parse.json",
    "follow": "parse.follow",
    "feed_items": "extract.feed",
    "strip_jsonp": "extract.jsonp",
    "embedded_json": "extract.embedded_json",
    "json_ld": "extract.json_ld",
    "process_jsl_html": "jsl.process",
    "solve_go_clearance": "jsl.process",
    "detect_waf": "util.detect_waf",
    "detect_waf_response": "util.detect_waf",
    "form_body": "util.form_body",
    "rate_limit_headers": "util.rate_limit",
    "jsonl": "pipe.jsonl",
    "require_keys": "pipe.require_keys",
    "paginate": "util.paginate",
    "media": "media",
}

_ATTR_FEATURES = {
    "use_impersonate": "http.impersonate",
    "delay": "http.delay",
    "requests_per_second": "http.delay",
    "allowed_domains": "sched.allowed_domains",
    "max_depth": "sched.max_depth",
    "challenge_statuses": "spider.challenge_statuses",
}


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


_MAX_BASE_DEPTH = 4
_FRAMEWORK_ROOT = Path(__file__).resolve().parent


def _parse_module(path: Path) -> ast.AST:
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"))
    except SyntaxError as exc:
        raise ValueError(f"{path}: invalid Python: {exc.msg}") from exc


def _tree_features(root: ast.AST) -> set[str]:
    features: set[str] = set()
    for node in ast.walk(root):
        if isinstance(node, ast.Call):
            feature = _CALL_FEATURES.get(_call_name(node))
            if feature:
                features.add(feature)
            continue
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                feature = _ATTR_FEATURES.get(target.id)
                if feature:
                    features.add(feature)
    return features


ImportSpec = tuple[str, int, str | None, int]


def _module_imports(tree: ast.AST) -> dict[str, list[ImportSpec]]:
    mapping: dict[str, list[ImportSpec]] = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if alias.name == "*":
                    continue
                mapping.setdefault(alias.asname or alias.name, []).append(
                    (module, node.level, alias.name, node.lineno)
                )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    mapping.setdefault(alias.asname, []).append(
                        (alias.name, 0, None, node.lineno)
                    )
                else:
                    mapping.setdefault(alias.name.split(".")[0], []).append(
                        (alias.name, 0, None, node.lineno)
                    )
    return mapping


def _class_defs(tree: ast.AST) -> dict[str, list[ast.ClassDef]]:
    mapping: dict[str, list[ast.ClassDef]] = {}
    for node in getattr(tree, "body", []):
        if isinstance(node, ast.ClassDef):
            mapping.setdefault(node.name, []).append(node)
    return mapping


def _package_root(path: Path) -> Path:
    root = path.resolve().parent
    while True:
        marker = root / "__init__.py"
        if not marker.is_file():
            break
        if marker.resolve().parent != root.resolve():
            break
        root = root.parent
    return root


def _under(path: Path, root: Path) -> bool:
    path = path.resolve()
    root = root.resolve()
    return path == root or root in path.parents


def _is_framework(path: Path) -> bool:
    resolved = path.resolve()
    return resolved == _FRAMEWORK_ROOT or _FRAMEWORK_ROOT in resolved.parents


def _module_file(base: Path, dotted: str) -> Path | None:
    parts = [part for part in dotted.split(".") if part]
    if not parts:
        return None
    base = base.resolve()
    target = base.joinpath(*parts)
    for candidate in (target.with_suffix(".py"), target / "__init__.py"):
        if not candidate.is_file():
            continue
        resolved = candidate.resolve()
        if _is_framework(resolved) or not _under(resolved, base):
            return None
        return resolved
    return None


def _resolve_relative(path: Path, root: Path, module: str, level: int) -> Path | None:
    package = path.resolve().parent
    for _ in range(max(0, level - 1)):
        if not (package / "__init__.py").is_file():
            return None
        package = package.parent
    if not (package / "__init__.py").is_file():
        return None
    if not _under(package, root):
        return None
    if module:
        return _module_file(package, module)
    init = package / "__init__.py"
    resolved = init.resolve()
    if _is_framework(resolved) or not _under(resolved, root):
        return None
    return resolved


def _resolve_module(path: Path, root: Path, module: str, level: int) -> Path | None:
    if level:
        return _resolve_relative(path, root, module, level)
    return _module_file(root, module)


def _resolve_symbol(
    path: Path, root: Path, spec: ImportSpec, attr: str | None
) -> tuple[Path, str] | None:
    module, level, original, _line = spec
    if attr is not None:
        if module:
            dotted = module if original is None else f"{module}.{original}"
            target = _resolve_module(path, root, dotted, level)
            return (target, attr) if target is not None else None
        target = _resolve_relative(path, root, original or "", level)
        return (target, attr) if target is not None else None
    if module:
        target = _resolve_module(path, root, module, level)
        return (target, original or "") if target is not None else None
    init = _resolve_relative(path, root, "", level)
    if init is None or original is None:
        return None
    return init, original


def _binding_for(
    name: str,
    node: ast.ClassDef,
    defs: dict[str, list[ast.ClassDef]],
    imports: dict[str, list[ImportSpec]],
) -> tuple[str, object] | None:
    candidates: list[tuple[int, str, object]] = []
    for cls in defs.get(name, []):
        if cls.lineno < node.lineno:
            candidates.append((cls.lineno, "local", cls))
    for spec in imports.get(name, []):
        if spec[3] < node.lineno:
            candidates.append((spec[3], "import", spec))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1] == "import"))
    _, kind, value = candidates[-1]
    return kind, value


def _base_targets(
    node: ast.ClassDef,
    defs: dict[str, list[ast.ClassDef]],
    imports: dict[str, list[ImportSpec]],
) -> tuple[list[ast.ClassDef], list[tuple[ImportSpec, str | None]]]:
    local: list[ast.ClassDef] = []
    external: list[tuple[ImportSpec, str | None]] = []
    for base in node.bases:
        if isinstance(base, ast.Name):
            binding = _binding_for(base.id, node, defs, imports)
            if binding is None:
                continue
            kind, value = binding
            if kind == "local" and isinstance(value, ast.ClassDef):
                local.append(value)
            elif kind == "import" and isinstance(value, tuple):
                external.append((value, None))
        elif isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
            specs = imports.get(base.value.id, [])
            before = sorted(
                (spec for spec in specs if spec[3] < node.lineno),
                key=lambda spec: spec[3],
            )
            if before:
                external.append((before[-1], base.attr))
    return local, external


def scan_spider_features(
    path: str | Path, *, class_name: str | None = None
) -> list[str]:
    """AST-scan a spider module and the base classes it can locate.

    Only module-level classes and imports are considered; bindings inside
    functions or conditional blocks are ignored.
    """
    return sorted(_scan_features(Path(path), class_name, set(), 0))


def _scan_features(
    path: Path,
    class_name: str | None,
    seen: set[tuple[str, str]],
    depth: int,
) -> set[str]:
    key = (str(path.resolve()), class_name or "")
    if key in seen or depth > _MAX_BASE_DEPTH:
        return set()
    seen.add(key)
    tree = _parse_module(path)
    if class_name is None:
        return _tree_features(tree)
    defs = _class_defs(tree)
    imports = _module_imports(tree)
    root = _package_root(path)
    bindings: list[tuple[int, str, object]] = []
    for node in defs.get(class_name, []):
        bindings.append((node.lineno, "class", node))
    for spec in imports.get(class_name, []):
        bindings.append((spec[3], "import", spec))
    if not bindings:
        raise UnknownSpiderClass(f"{path}: class {class_name!r} not found")
    bindings.sort(key=lambda item: item[0])
    _, kind, value = bindings[-1]
    if kind == "import":
        resolved = _resolve_symbol(path, root, value, None)
        if resolved is None or not resolved[1]:
            raise UnknownSpiderClass(f"{path}: class {class_name!r} not found")
        try:
            return _scan_features(resolved[0], resolved[1], seen, depth + 1)
        except (OSError, ValueError):
            raise UnknownSpiderClass(
                f"{path}: class {class_name!r} not found"
            ) from None
    if not isinstance(value, ast.ClassDef):
        raise UnknownSpiderClass(f"{path}: class {class_name!r} not found")
    found = value
    features: set[str] = set()
    pending = [found]
    local_seen: set[tuple[str, int]] = set()
    while pending:
        node = pending.pop()
        ident = (node.name, node.lineno)
        if ident in local_seen:
            continue
        local_seen.add(ident)
        features |= _tree_features(node)
        local, external = _base_targets(node, defs, imports)
        pending.extend(local)
        for spec, attr in external:
            resolved = _resolve_symbol(path, root, spec, attr)
            if resolved is None or not resolved[1]:
                continue
            try:
                features |= _scan_features(resolved[0], resolved[1], seen, depth + 1)
            except (OSError, ValueError):
                continue
    return features


def spider_runtime_features(spider: Any) -> list[str]:
    """Feature names visible from a spider's class attributes."""
    features: set[str] = set()
    if getattr(spider, "delay", 0) or getattr(spider, "requests_per_second", None):
        features.add("http.delay")
    if getattr(spider, "use_impersonate", False):
        features.add("http.impersonate")
    if getattr(spider, "allowed_domains", None):
        features.add("sched.allowed_domains")
    if getattr(spider, "max_depth", None) is not None:
        features.add("sched.max_depth")
    if getattr(spider, "challenge_statuses", None):
        features.add("spider.challenge_statuses")
    return sorted(features)


def _snapshot(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "last_ts": str(row.get("ts") or ""),
        "tags": list(row.get("tags") or []),
        "features": sorted({str(feature) for feature in row.get("features") or []}),
        "stats": dict(row.get("stats") or {}),
        "item_keys": sorted((row.get("item_keys") or {}).keys()),
    }


def aggregate(signals: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Fold signal rows into the latest snapshot per spider."""
    spiders: dict[str, dict[str, Any]] = {}
    timestamps: list[str] = []
    runs = 0
    for row in signals:
        runs += 1
        name = str(row["spider"])
        ts = str(row.get("ts") or "")
        if ts:
            timestamps.append(ts)
        snapshot = _snapshot(row)
        current = spiders.get(name)
        if current is None:
            spiders[name] = {**snapshot, "runs": 1}
            continue
        current["runs"] = int(current.get("runs", 0)) + 1
        if snapshot["last_ts"] >= current["last_ts"]:
            current.update(snapshot)
    return {
        "updated": max(timestamps, default=""),
        "runs": runs,
        "spiders": dict(sorted(spiders.items())),
    }


def _score(rule: str, votes: int) -> float:
    weight = RULE_WEIGHTS[rule]
    return round(weight * min(1.0, votes / _SCORE_SITES), 2)


def _feature_reuse(spiders: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    sites_for: dict[str, set[str]] = {}
    for name, row in spiders.items():
        for feature in row.get("features") or []:
            sites_for.setdefault(str(feature), set()).add(name)
    shared = {
        feature: sorted(sites)
        for feature, sites in sites_for.items()
        if len(sites) >= MIN_SITES_FOR_PROPOSAL
    }
    if not shared:
        return None
    top_feature, top_sites = min(
        shared.items(), key=lambda item: (-len(item[1]), item[0])
    )
    histogram = ", ".join(
        f"{feature} ({len(sites)} sites)"
        for feature, sites in sorted(
            shared.items(), key=lambda item: (-len(item[1]), item[0])
        )
    )
    return {
        "id": "CAN-AUTO-feature-reuse",
        "title": "promote stable extract/nav snippets",
        "score": _score("feature-reuse", len(top_sites)),
        "sites": list(top_sites),
        "problem": (
            f"Most widespread shared helper ({top_feature}) covers "
            f"{len(top_sites)} spiders; feature histogram: {histogram}"
        ),
        "proposal": (
            "Track the histogram each evolve() and promote the next helper "
            "that is missing from zerg."
        ),
        "module": "docs",
        "source_pits": [],
        "status": "proposed",
    }


def _item_schema(spiders: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    clusters: dict[tuple[str, ...], list[str]] = {}
    for name, row in spiders.items():
        keys = tuple(str(key) for key in row.get("item_keys") or [])
        if keys:
            clusters.setdefault(keys, []).append(name)
    proposals: list[dict[str, Any]] = []
    for keys, names in sorted(clusters.items()):
        if len(names) < MIN_SITES_FOR_PROPOSAL:
            continue
        sites = sorted(names)
        digest = hashlib.sha1("\n".join(keys).encode("utf-8")).hexdigest()[:8]
        proposals.append(
            {
                "id": f"CAN-AUTO-item-schema-{digest}",
                "title": "shared item schema helper",
                "score": _score("item-schema", len(sites)),
                "sites": sites,
                "problem": "Spiders share item fields: " + ", ".join(keys),
                "proposal": (
                    "Confirm a shared schema covers these fields; promote a "
                    "helper if `zerg.pipeline.require_keys` is not enough."
                ),
                "module": "pipeline",
                "source_pits": [],
                "status": "proposed",
            }
        )
    return proposals


def detect_proposals(memory: dict[str, Any]) -> list[dict[str, Any]]:
    """Build ranked proposals from an aggregated memory snapshot."""
    spiders = memory.get("spiders") or {}
    proposals: list[dict[str, Any]] = []
    reuse = _feature_reuse(spiders)
    if reuse is not None:
        proposals.append(reuse)
    proposals.extend(_item_schema(spiders))
    proposals.sort(key=lambda p: (-float(p["score"]), str(p["id"])))
    return proposals


def _read_proposals(path: Path) -> list[dict[str, Any]]:
    """Read the previous proposals file; malformed content raises."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path}: invalid proposals JSON: {exc.msg}") from exc
    if not isinstance(data, list):
        raise ValueError(f"{path}: proposals must be a JSON list")
    previous: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, row in enumerate(data):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ValueError(f"{path}: entry {index} has no proposal id")
        if row["id"] in seen:
            raise ValueError(f"{path}: duplicate proposal id {row['id']!r}")
        seen.add(row["id"])
        pits = row.get("source_pits")
        if pits is not None and (
            not isinstance(pits, list)
            or not all(isinstance(item, str) for item in pits)
        ):
            raise ValueError(
                f"{path}: entry {index} source_pits must be a list of strings"
            )
        status = row.get("status")
        if not isinstance(status, str) or not status:
            raise ValueError(f"{path}: entry {index} status must be a non-empty string")
        sites = row.get("sites")
        if not isinstance(sites, list) or not all(
            isinstance(site, str) for site in sites
        ):
            raise ValueError(f"{path}: entry {index} sites must be a list of strings")
        score = row.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise ValueError(f"{path}: entry {index} score must be a number")
        for field in ("title", "problem", "proposal", "module"):
            if not isinstance(row.get(field), str):
                raise ValueError(f"{path}: entry {index} {field} must be a string")
        previous.append(row)
    return previous


def _proposal_kind(proposal_id: str) -> str:
    """Rule family of a proposal id, ignoring an item-schema digest suffix."""
    if proposal_id.startswith("CAN-AUTO-item-schema"):
        return "item-schema"
    return proposal_id


def _site_key(proposal: dict[str, Any]) -> tuple[str, ...]:
    return tuple(sorted(str(site) for site in proposal.get("sites") or []))


_OLD_TEXT_FIELDS = ("title", "problem", "proposal", "module")


def _merge_proposals(
    fresh: list[dict[str, Any]], previous: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep the status of known proposals and retain retired ones."""
    unused = list(previous)
    merged: list[dict[str, Any]] = []
    for proposal in fresh:
        proposal_id = str(proposal["id"])
        old = next((row for row in unused if str(row["id"]) == proposal_id), None)
        if old is None:
            # Legacy ids had no digest; match the same rule against the same sites.
            old = next(
                (
                    row
                    for row in unused
                    if _proposal_kind(str(row["id"])) == _proposal_kind(proposal_id)
                    and _site_key(row) == _site_key(proposal)
                ),
                None,
            )
        if old is not None:
            unused.remove(old)
            proposal["status"] = str(old.get("status") or proposal["status"])
            proposal["source_pits"] = list(old.get("source_pits") or [])
            for field in _OLD_TEXT_FIELDS:
                value = old.get(field)
                if isinstance(value, str) and value:
                    proposal[field] = value
        merged.append(proposal)
    for old in unused:
        merged.append(dict(old))
    merged.sort(key=lambda p: (-float(p.get("score", 0.0)), str(p["id"])))
    return merged


def _report_spider_row(name: str, row: dict[str, Any]) -> str:
    stats = row.get("stats") or {}
    return (
        f"| {name} | {row.get('runs', 0)} | {row.get('last_ts', '')} | "
        f"{stats.get('items', 0)} | {stats.get('errors', 0)} | "
        f"{stats.get('healthy', '')} |"
    )


def render_report(
    memory: dict[str, Any],
    proposals: list[dict[str, Any]],
    *,
    preserved: int = 0,
    pits: list[dict[str, Any]] | None = None,
) -> str:
    """Render the human-readable ``REPORT.md``."""
    spiders = memory.get("spiders") or {}
    open_count = sum(1 for p in proposals if p["status"] == "proposed")
    lines = [
        "# zerg evo report",
        "",
        f"_auto-generated {memory.get('updated') or now_iso()} — do not edit_",
        "",
        f"- runs recorded: **{memory.get('runs', 0)}**",
        f"- spiders: **{len(spiders)}**",
        (
            f"- proposals: **{len(proposals)}** "
            f"({open_count} open, {preserved} decided carried over)"
        ),
        "",
        "## Proposals (ranked)",
        "",
    ]
    if not proposals:
        lines += ["_none yet — run a few spiders first_", ""]
    for proposal in proposals:
        lines += [
            f"### {proposal['id']} — {proposal['title']}",
            f"- status: `{proposal['status']}` score={proposal['score']}",
            f"- sites: {', '.join(proposal['sites'])}",
            f"- module: `{proposal['module']}`",
            f"- problem: {proposal['problem']}",
            f"- proposal: {proposal['proposal']}",
            "",
        ]
    if pits:
        lines += ["## Pits", ""]
        for pit in pits:
            lines += [
                f"- `{pit['id']}` — {pit['symptom']} — "
                f"sites: {', '.join(pit['sites'])}",
            ]
        lines.append("")
    lines += [
        "## Spiders",
        "",
        "| spider | runs | last_ts | items | errors | healthy |",
        "|---|---|---|---|---|---|",
    ]
    lines += [_report_spider_row(name, row) for name, row in spiders.items()]
    lines.append("")
    return "\n".join(lines)


def _pit(kind: str, spider: str, symptom: str) -> dict[str, Any]:
    return {
        "id": f"PIT-AUTO-{kind}-{spider}",
        "kind": kind,
        "sites": [spider],
        "symptom": symptom,
        "status": "open",
    }


def detect_pits(memory: dict[str, Any]) -> list[dict[str, Any]]:
    """Flag per-spider health, challenge, and empty-result pits."""
    pits: list[dict[str, Any]] = []
    for name, row in (memory.get("spiders") or {}).items():
        stats = row.get("stats") or {}
        error_rate = as_float(stats.get("error_rate"), 0.0)
        challenges = as_int(stats.get("challenges"))
        requests = as_int(stats.get("requests"))
        items = as_int(stats.get("items"))
        if error_rate >= ERROR_RATE_PIT:
            pits.append(_pit("health", name, f"error_rate={error_rate:.2f}"))
        if challenges > 0:
            pits.append(_pit("challenge", name, f"challenges={challenges}"))
        if requests > 0 and items == 0 and challenges == 0:
            pits.append(_pit("empty", name, f"requests={requests} items=0"))
    return pits


def _write_json(path: Path, payload: Any) -> None:
    path.write_bytes(
        orjson.dumps(payload, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS) + b"\n"
    )


def evolve(
    evo_dir: str | Path = "data/evo",
    *,
    now: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Read signals, then write memory, proposals, and the report."""
    evo_dir = Path(evo_dir)
    evo_dir.mkdir(parents=True, exist_ok=True)
    signals = read_signals(evo_dir / SIGNALS_NAME)
    memory = aggregate(signals)
    memory["updated"] = memory["updated"] or now or now_iso()
    previous = [] if force else _read_proposals(evo_dir / PROPOSALS_NAME)
    proposals = _merge_proposals(detect_proposals(memory), previous)
    pits = detect_pits(memory)
    decided = sum(
        1 for row in previous if (row.get("status") or "proposed") != "proposed"
    )
    report = render_report(memory, proposals, preserved=decided, pits=pits)
    _write_json(evo_dir / MEMORY_NAME, memory)
    _write_json(evo_dir / PROPOSALS_NAME, proposals)
    (evo_dir / REPORT_NAME).write_text(report, encoding="utf-8")
    return {
        "updated": memory["updated"],
        "runs": memory["runs"],
        "spiders": len(memory["spiders"]),
        "proposals": len(proposals),
        "preserved": decided,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m zerg.evo",
        description="Aggregate evo signals into memory, proposals, and a report.",
    )
    parser.add_argument(
        "--dir", type=Path, default=Path("data/evo"), help="evolution directory"
    )
    parser.add_argument("--json", action="store_true", help="print the summary as JSON")
    parser.add_argument(
        "--force",
        action="store_true",
        help="rebuild proposals.json without carrying earlier entries",
    )
    args = parser.parse_args(argv)
    summary = evolve(args.dir, force=args.force)
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        print(
            f"[zerg.evo] runs={summary['runs']} spiders={summary['spiders']} "
            f"proposals={summary['proposals']} → {args.dir}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
