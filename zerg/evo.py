"""Offline evolution engine: signals -> memory / proposals / report.

This is the aggregation half of the loop described in ``notes/README.md``::

    data/evo/signals.jsonl --evolve--> memory.json / proposals.json / REPORT.md

Crawl-time signal collection (``crawl(evo=...)``) and the AST feature scan are
not part of this module yet; they are expected to append to ``signals.jsonl``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import orjson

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


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_signals(path: str | Path) -> list[dict[str, Any]]:
    """Read ``signals.jsonl``. Blank lines are skipped; bad lines raise."""
    path = Path(path)
    if not path.exists():
        return []
    signals: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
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
    shared = sorted(
        feature
        for feature, sites in sites_for.items()
        if len(sites) >= MIN_SITES_FOR_PROPOSAL
    )
    if not shared:
        return None
    sites = sorted({name for feature in shared for name in sites_for[feature]})
    return {
        "id": "CAN-AUTO-feature-reuse",
        "title": "promote stable extract/nav snippets",
        "score": _score("feature-reuse", len(sites)),
        "sites": sites,
        "problem": (
            f"Same helpers used on {len(sites)} spiders; feature histogram: "
            + ", ".join(shared)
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


def _report_spider_row(name: str, row: dict[str, Any]) -> str:
    stats = row.get("stats") or {}
    return (
        f"| {name} | {row.get('runs', 0)} | {row.get('last_ts', '')} | "
        f"{stats.get('items', 0)} | {stats.get('errors', 0)} | "
        f"{stats.get('healthy', '')} |"
    )


def render_report(memory: dict[str, Any], proposals: list[dict[str, Any]]) -> str:
    """Render the human-readable ``REPORT.md``."""
    spiders = memory.get("spiders") or {}
    open_count = sum(1 for p in proposals if p["status"] == "proposed")
    lines = [
        "# zerg evo report",
        "",
        f"_auto-generated {memory.get('updated') or _now_iso()} — do not edit_",
        "",
        f"- runs recorded: **{memory.get('runs', 0)}**",
        f"- spiders: **{len(spiders)}**",
        f"- proposals: **{len(proposals)}** ({open_count} open)",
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
    lines += [
        "## Spiders",
        "",
        "| spider | runs | last_ts | items | errors | healthy |",
        "|---|---|---|---|---|---|",
    ]
    lines += [_report_spider_row(name, row) for name, row in spiders.items()]
    lines.append("")
    return "\n".join(lines)


def _write_json(path: Path, payload: Any) -> None:
    path.write_bytes(
        orjson.dumps(payload, option=orjson.OPT_INDENT_2 | orjson.OPT_SORT_KEYS) + b"\n"
    )


def evolve(
    evo_dir: str | Path = "data/evo", *, now: str | None = None
) -> dict[str, Any]:
    """Read signals, then write memory, proposals, and the report."""
    evo_dir = Path(evo_dir)
    evo_dir.mkdir(parents=True, exist_ok=True)
    signals = read_signals(evo_dir / SIGNALS_NAME)
    memory = aggregate(signals)
    memory["updated"] = memory["updated"] or now or _now_iso()
    proposals = detect_proposals(memory)
    _write_json(evo_dir / MEMORY_NAME, memory)
    _write_json(evo_dir / PROPOSALS_NAME, proposals)
    (evo_dir / REPORT_NAME).write_text(
        render_report(memory, proposals), encoding="utf-8"
    )
    return {
        "updated": memory["updated"],
        "runs": memory["runs"],
        "spiders": len(memory["spiders"]),
        "proposals": len(proposals),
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
    args = parser.parse_args(argv)
    summary = evolve(args.dir)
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
