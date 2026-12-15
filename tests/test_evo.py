"""Evolution engine tests — offline, synthetic signals only."""

from __future__ import annotations

import asyncio
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from importlib import util as importlib_util
from pathlib import Path

import pytest

from zerg import Response, Spider, crawl, crawl_many, evo


def _signal(
    ts: str,
    spider: str,
    *,
    features: tuple[str, ...] = (),
    item_keys: tuple[str, ...] = (),
    requests: int = 1,
    items: int = 1,
    errors: int = 0,
    tags: tuple[str, ...] = (),
) -> dict:
    return {
        "ts": ts,
        "spider": spider,
        "tags": list(tags),
        "features": list(features),
        "keep": "experience",
        "stats": {
            "requests": requests,
            "items": items,
            "errors": errors,
            "challenges": 0,
            "duration_s": 0.1,
            "error_rate": 0.0,
            "healthy": True,
        },
        "by_status": {"200": requests},
        "item_keys": {key: items for key in item_keys},
    }


def _write_signals(directory: Path, signals: list[dict]) -> Path:
    path = directory / "signals.jsonl"
    path.write_text(
        "\n".join(json.dumps(signal) for signal in signals) + "\n",
        encoding="utf-8",
    )
    return path


# ── reading ─────────────────────────────────────────────────────────


def test_read_signals_skips_blank_lines(tmp_path: Path):
    path = tmp_path / "signals.jsonl"
    path.write_text(
        json.dumps(_signal("2026-07-22T00:00:00Z", "hn"))
        + "\n\n   \n"
        + json.dumps(_signal("2026-07-22T00:00:01Z", "hn"))
        + "\n",
        encoding="utf-8",
    )
    assert len(evo.read_signals(path)) == 2


def test_read_signals_rejects_malformed_line(tmp_path: Path):
    path = tmp_path / "signals.jsonl"
    path.write_text('{"spider": "hn"}\nnot json\n', encoding="utf-8")
    with pytest.raises(ValueError, match="line 2"):
        evo.read_signals(path)


def test_read_signals_rejects_signal_without_spider(tmp_path: Path):
    path = tmp_path / "signals.jsonl"
    path.write_text('{"ts": "2026-07-22T00:00:00Z"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="spider"):
        evo.read_signals(path)


def test_read_signals_missing_file_is_empty(tmp_path: Path):
    assert evo.read_signals(tmp_path / "absent.jsonl") == []


# ── aggregation ─────────────────────────────────────────────────────


def test_aggregate_keeps_latest_snapshot_per_spider():
    signals = [
        _signal(
            "2026-07-22T04:51:23Z",
            "hn",
            features=("parse.css",),
            item_keys=("title",),
            items=10,
        ),
        _signal(
            "2026-07-22T05:00:00Z",
            "hn",
            features=("parse.extract_all",),
            item_keys=("url", "title"),
            items=20,
            requests=2,
        ),
        _signal("2026-07-22T06:00:00Z", "lobsters", features=("parse.extract_all",)),
    ]
    memory = evo.aggregate(signals)

    assert memory["runs"] == 3
    assert memory["updated"] == "2026-07-22T06:00:00Z"
    hive = memory["spiders"]["hn"]
    assert hive["runs"] == 2
    assert hive["last_ts"] == "2026-07-22T05:00:00Z"
    assert hive["features"] == ["parse.extract_all"]
    assert hive["stats"]["items"] == 20
    assert hive["item_keys"] == ["title", "url"]


def test_aggregate_updated_is_last_timestamp():
    memory = evo.aggregate(
        [
            _signal("2026-07-22T05:00:00Z", "a"),
            _signal("2026-07-22T04:00:00Z", "b"),
        ]
    )
    assert memory["updated"] == "2026-07-22T05:00:00Z"


# ── proposals ───────────────────────────────────────────────────────


def test_feature_reuse_needs_two_sites():
    single = evo.aggregate([_signal("2026-07-22T00:00:00Z", "hn", features=("x",))])
    assert not [
        p for p in evo.detect_proposals(single) if p["id"] == "CAN-AUTO-feature-reuse"
    ]

    shared = evo.aggregate(
        [
            _signal("2026-07-22T00:00:00Z", "hn", features=("x",)),
            _signal("2026-07-22T00:00:01Z", "lobsters", features=("x", "y")),
        ]
    )
    reuse = [
        p for p in evo.detect_proposals(shared) if p["id"] == "CAN-AUTO-feature-reuse"
    ][0]
    assert reuse["sites"] == ["hn", "lobsters"]
    assert reuse["status"] == "proposed"
    assert reuse["module"] == "docs"
    assert reuse["score"] == 0.4


def test_feature_reuse_does_not_union_sites():
    signals = [
        _signal("2026-07-22T00:00:00Z", "a", features=("x",)),
        _signal("2026-07-22T00:00:01Z", "b", features=("x",)),
        _signal("2026-07-22T00:00:02Z", "c", features=("y",)),
        _signal("2026-07-22T00:00:03Z", "d", features=("y",)),
    ]
    reuse = next(
        p
        for p in evo.detect_proposals(evo.aggregate(signals))
        if p["id"] == "CAN-AUTO-feature-reuse"
    )

    assert reuse["sites"] == ["a", "b"]  # tie broken by feature name
    assert reuse["score"] == 0.4
    assert "x (2 sites)" in reuse["problem"]
    assert "y (2 sites)" in reuse["problem"]


def test_feature_reuse_uses_the_widest_feature():
    signals = [
        _signal("2026-07-22T00:00:00Z", "a", features=("x",)),
        _signal("2026-07-22T00:00:01Z", "b", features=("x",)),
        _signal("2026-07-22T00:00:02Z", "c", features=("x",)),
        _signal("2026-07-22T00:00:03Z", "d", features=("y",)),
        _signal("2026-07-22T00:00:04Z", "e", features=("y",)),
    ]
    reuse = next(
        p
        for p in evo.detect_proposals(evo.aggregate(signals))
        if p["id"] == "CAN-AUTO-feature-reuse"
    )

    assert reuse["sites"] == ["a", "b", "c"]
    assert reuse["score"] == 0.6
    assert "x (3 sites)" in reuse["problem"]
    assert "y (2 sites)" in reuse["problem"]


def test_item_schema_clusters_need_two_sites():
    signals = [
        _signal("2026-07-22T00:00:00Z", "hn", item_keys=("title", "url")),
        _signal("2026-07-22T00:00:01Z", "lobsters", item_keys=("url", "title")),
        _signal("2026-07-22T00:00:02Z", "solo", item_keys=("title",)),
        _signal("2026-07-22T00:00:03Z", "a", item_keys=("price",)),
        _signal("2026-07-22T00:00:04Z", "b", item_keys=("price",)),
    ]
    proposals = evo.detect_proposals(evo.aggregate(signals))
    schemas = [p for p in proposals if p["id"].startswith("CAN-AUTO-item-schema-")]

    assert len(schemas) == 2
    assert {tuple(p["sites"]) for p in schemas} == {
        ("a", "b"),
        ("hn", "lobsters"),
    }
    assert all(p["module"] == "pipeline" for p in schemas)
    assert all(p["status"] == "proposed" for p in schemas)
    assert len({p["id"] for p in schemas}) == 2


def test_proposal_ids_are_stable_across_key_order():
    first = evo.detect_proposals(
        evo.aggregate(
            [
                _signal("2026-07-22T00:00:00Z", "a", item_keys=("price", "title")),
                _signal("2026-07-22T00:00:01Z", "b", item_keys=("title", "price")),
            ]
        )
    )
    second = evo.detect_proposals(
        evo.aggregate(
            [
                _signal("2026-07-22T00:00:00Z", "a", item_keys=("title", "price")),
                _signal("2026-07-22T00:00:01Z", "b", item_keys=("price", "title")),
            ]
        )
    )
    assert [p["id"] for p in first] == [p["id"] for p in second]


def test_scores_rank_schema_above_feature_reuse():
    signals = [
        _signal("2026-07-22T00:00:00Z", "a", features=("x",), item_keys=("k",)),
        _signal("2026-07-22T00:00:01Z", "b", features=("x",), item_keys=("k",)),
    ]
    proposals = evo.detect_proposals(evo.aggregate(signals))
    by_id = {p["id"]: p for p in proposals}
    schema = next(p for i, p in by_id.items() if i.startswith("CAN-AUTO-item-schema-"))
    assert schema["score"] > by_id["CAN-AUTO-feature-reuse"]["score"]


def test_proposals_are_ranked_by_score_desc():
    signals = [
        _signal("2026-07-22T00:00:00Z", "a", features=("x",), item_keys=("k",)),
        _signal("2026-07-22T00:00:01Z", "b", features=("x",), item_keys=("k",)),
        _signal("2026-07-22T00:00:02Z", "c", features=("x",), item_keys=("k",)),
    ]
    scores = [p["score"] for p in evo.detect_proposals(evo.aggregate(signals))]
    assert scores == sorted(scores, reverse=True)


# ── end to end ──────────────────────────────────────────────────────


def test_evolve_writes_artifacts_idempotently(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(
        evo_dir,
        [
            _signal("2026-07-22T00:00:00Z", "hn", features=("x",), item_keys=("u",)),
            _signal(
                "2026-07-22T00:00:01Z", "lobsters", features=("x",), item_keys=("u",)
            ),
        ],
    )

    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    assert summary["runs"] == 2
    assert summary["spiders"] == 2
    assert summary["proposals"] == 2
    assert summary["updated"] == "2026-07-22T00:00:01Z"

    memory_path = evo_dir / "memory.json"
    proposals_path = evo_dir / "proposals.json"
    report_path = evo_dir / "REPORT.md"
    for path in (memory_path, proposals_path, report_path):
        assert path.exists()

    paths = (memory_path, proposals_path, report_path)
    first = {path.name: path.read_bytes() for path in paths}
    evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    second = {path.name: path.read_bytes() for path in paths}
    assert first == second

    memory = json.loads(memory_path.read_text(encoding="utf-8"))
    assert memory["runs"] == 2
    assert isinstance(json.loads(proposals_path.read_text(encoding="utf-8")), list)
    report = report_path.read_text(encoding="utf-8")
    assert "zerg evo report" in report
    assert "lobsters" in report


def test_evolve_empty_dir_uses_now(tmp_path: Path):
    evo_dir = tmp_path / "fresh"
    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")

    assert summary == {
        "updated": "2026-12-15T00:00:00Z",
        "runs": 0,
        "spiders": 0,
        "proposals": 0,
        "preserved": 0,
    }
    assert (evo_dir / "memory.json").exists()
    assert (evo_dir / "REPORT.md").exists()


def test_main_prints_json_summary(tmp_path: Path, capsys):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, [_signal("2026-07-22T00:00:00Z", "hn", features=("x",))])

    code = evo.main(["--dir", str(evo_dir), "--json"])
    out = json.loads(capsys.readouterr().out)

    assert code == 0
    assert out["runs"] == 1
    assert out["spiders"] == 1
    assert (evo_dir / "proposals.json").exists()


# ── merging with earlier proposals ──────────────────────────────────


def _write_proposals(directory: Path, proposals: list[dict]) -> Path:
    path = directory / "proposals.json"
    path.write_text(json.dumps(proposals), encoding="utf-8")
    return path


def _shipped_reuse() -> dict:
    return {
        "id": "CAN-AUTO-feature-reuse",
        "title": "old title",
        "score": 1.04,
        "sites": ["old"],
        "problem": "old problem",
        "proposal": "old proposal",
        "module": "docs",
        "source_pits": ["PIT-9"],
        "status": "shipped",
    }


def _proposal(**overrides) -> dict:
    base = {
        "id": "CAN-AUTO-feature-reuse",
        "title": "title",
        "score": 0.4,
        "sites": ["hn"],
        "problem": "problem",
        "proposal": "proposal",
        "module": "docs",
        "source_pits": [],
        "status": "proposed",
    }
    base.update(overrides)
    return base


def _two_site_signals() -> list[dict]:
    return [
        _signal("2026-07-22T00:00:00Z", "hn", features=("x",)),
        _signal("2026-07-22T00:00:01Z", "lobsters", features=("x",)),
    ]


def test_evolve_preserves_previous_status_and_source_pits(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    _write_proposals(evo_dir, [_shipped_reuse()])

    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    reuse = next(p for p in proposals if p["id"] == "CAN-AUTO-feature-reuse")

    assert reuse["status"] == "shipped"
    assert reuse["source_pits"] == ["PIT-9"]
    assert reuse["score"] == 0.4  # fresh score wins over the carried one
    assert reuse["sites"] == ["hn", "lobsters"]
    assert summary["preserved"] == 1


def test_evolve_keeps_retired_proposals(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    retired = {
        "id": "CAN-AUTO-http-521",
        "title": "treat challenge status as soft-fail path",
        "score": 1.3,
        "sites": ["cnvd_jsl"],
        "problem": "p",
        "proposal": "q",
        "module": "engine",
        "source_pits": ["AUTO-http-521"],
        "status": "shipped",
    }
    _write_proposals(evo_dir, [retired])

    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    kept = next(p for p in proposals if p["id"] == "CAN-AUTO-http-521")

    assert kept == retired
    assert summary["preserved"] == 1


def test_evolve_force_discards_history(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    _write_proposals(
        evo_dir,
        [
            _shipped_reuse(),
            {
                "id": "CAN-AUTO-http-521",
                "title": "old",
                "score": 1.3,
                "sites": [],
                "problem": "",
                "proposal": "",
                "module": "engine",
                "source_pits": [],
                "status": "shipped",
            },
        ],
    )

    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z", force=True)
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    reuse = next(p for p in proposals if p["id"] == "CAN-AUTO-feature-reuse")

    assert reuse["status"] == "proposed"
    assert all(p["id"] != "CAN-AUTO-http-521" for p in proposals)
    assert summary["preserved"] == 0


def test_evolve_rejects_corrupt_proposals_file(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    (evo_dir / "proposals.json").write_text("not json", encoding="utf-8")

    with pytest.raises(ValueError, match="proposals.json"):
        evo.evolve(evo_dir)


def test_evolve_merges_legacy_item_schema_id(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(
        evo_dir,
        [
            _signal("2026-07-22T00:00:00Z", "hn", item_keys=("title", "url")),
            _signal("2026-07-22T00:00:01Z", "lobsters", item_keys=("url", "title")),
        ],
    )
    legacy = {
        "id": "CAN-AUTO-item-schema",
        "title": "legacy title",
        "score": 0.7,
        "sites": ["hn", "lobsters"],
        "problem": "hand-written problem",
        "proposal": "legacy proposal",
        "module": "legacy-module",
        "source_pits": ["PIT-1"],
        "status": "shipped",
    }
    _write_proposals(evo_dir, [legacy])

    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    schemas = [p for p in proposals if p["id"].startswith("CAN-AUTO-item-schema")]

    assert len(schemas) == 1
    merged = schemas[0]
    assert merged["id"] != "CAN-AUTO-item-schema"
    assert merged["status"] == "shipped"
    assert merged["source_pits"] == ["PIT-1"]
    assert merged["title"] == "legacy title"
    assert merged["problem"] == "hand-written problem"
    assert merged["proposal"] == "legacy proposal"
    assert merged["module"] == "legacy-module"
    assert merged["sites"] == ["hn", "lobsters"]
    assert summary["preserved"] == 1
    assert all(p["status"] != "proposed" for p in proposals)


def test_evolve_preserves_old_text_fields(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    previous = _shipped_reuse()
    previous["module"] = "legacy-module"
    _write_proposals(evo_dir, [previous])

    evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    reuse = next(p for p in proposals if p["id"] == "CAN-AUTO-feature-reuse")

    assert reuse["title"] == "old title"
    assert reuse["problem"] == "old problem"
    assert reuse["proposal"] == "old proposal"
    assert reuse["module"] == "legacy-module"
    assert reuse["score"] == 0.4
    assert reuse["sites"] == ["hn", "lobsters"]


def test_evolve_rejects_non_string_status(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    _write_proposals(evo_dir, [_proposal(status=3)])

    with pytest.raises(ValueError, match="status"):
        evo.evolve(evo_dir)


def test_evolve_rejects_bad_source_pits(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    _write_proposals(evo_dir, [_proposal(source_pits="PIT-1")])

    with pytest.raises(ValueError, match="source_pits"):
        evo.evolve(evo_dir)


def test_evolve_is_stable_across_runs_with_carried_entries(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    _write_proposals(evo_dir, [_shipped_reuse()])

    first_summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    paths = (
        evo_dir / "memory.json",
        evo_dir / "proposals.json",
        evo_dir / "REPORT.md",
    )
    first = {path.name: path.read_bytes() for path in paths}

    second_summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    second = {path.name: path.read_bytes() for path in paths}

    assert first == second
    assert first_summary["preserved"] == second_summary["preserved"] == 1
    report = (evo_dir / "REPORT.md").read_text(encoding="utf-8")
    assert report.count("1 decided carried over") == 1


def test_evolve_does_not_repropose_shipped_schema_clusters(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(
        evo_dir,
        [
            _signal(
                "2026-07-22T00:00:00Z",
                "hnrss",
                item_keys=("pubDate", "source", "title", "url"),
            ),
            _signal(
                "2026-07-22T00:00:01Z",
                "pypi_updates",
                item_keys=("pubDate", "source", "title", "url"),
            ),
            _signal(
                "2026-07-22T00:00:02Z",
                "cnblogs",
                item_keys=("source", "title", "url"),
            ),
            _signal(
                "2026-07-22T00:00:03Z",
                "solidot",
                item_keys=("source", "title", "url"),
            ),
        ],
    )
    _write_proposals(
        evo_dir,
        [
            {
                "id": "CAN-AUTO-item-schema",
                "title": "shared item schema helper",
                "score": 0.7,
                "sites": ["cnblogs", "solidot"],
                "problem": "source,title,url",
                "proposal": "SHIPPED: zerg.pipeline.require_keys",
                "module": "pipeline",
                "source_pits": [],
                "status": "shipped",
            },
            {
                "id": "CAN-AUTO-item-schema-4554623e",
                "title": "shared item schema helper",
                "score": 0.7,
                "sites": ["hnrss", "pypi_updates"],
                "problem": "pubDate,source,title,url",
                "proposal": "SHIPPED: zerg.pipeline.require_keys (CAN-005)",
                "module": "pipeline",
                "source_pits": [],
                "status": "shipped",
            },
        ],
    )

    summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    schemas = [p for p in proposals if p["id"].startswith("CAN-AUTO-item-schema")]

    assert len(schemas) == 2
    assert all(p["status"] == "shipped" for p in schemas)
    assert all(p["status"] != "proposed" for p in proposals)
    assert summary["preserved"] == 2


def test_evolve_rejects_missing_retained_fields_without_writing(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    broken = _proposal()
    del broken["title"]
    _write_proposals(evo_dir, [broken])

    with pytest.raises(ValueError, match="title"):
        evo.evolve(evo_dir)
    assert not (evo_dir / "memory.json").exists()
    assert not (evo_dir / "REPORT.md").exists()


def test_evolve_rejects_duplicate_proposal_ids(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, _two_site_signals())
    _write_proposals(evo_dir, [_proposal(), _proposal()])

    with pytest.raises(ValueError, match="duplicate"):
        evo.evolve(evo_dir)
    assert not (evo_dir / "memory.json").exists()


def test_evolve_legacy_alias_is_byte_idempotent(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(
        evo_dir,
        [
            _signal("2026-07-22T00:00:00Z", "hn", item_keys=("title", "url")),
            _signal("2026-07-22T00:00:01Z", "lobsters", item_keys=("url", "title")),
        ],
    )
    _write_proposals(
        evo_dir,
        [
            _proposal(
                id="CAN-AUTO-item-schema",
                sites=["hn", "lobsters"],
                problem="legacy problem",
                status="shipped",
            )
        ],
    )

    first_summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    paths = (
        evo_dir / "memory.json",
        evo_dir / "proposals.json",
        evo_dir / "REPORT.md",
    )
    first = {path.name: path.read_bytes() for path in paths}

    second_summary = evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    second = {path.name: path.read_bytes() for path in paths}

    assert first == second
    assert first_summary["preserved"] == second_summary["preserved"] == 1
    proposals = json.loads((evo_dir / "proposals.json").read_text(encoding="utf-8"))
    assert all(p["id"] != "CAN-AUTO-item-schema" for p in proposals)
    assert all(p["status"] == "shipped" for p in proposals)


# ── crawl-side signal collection ────────────────────────────────────


class _TwoItemSpider(Spider):
    name = "fixture"
    start_urls = ["https://ex.com/"]
    tags = ["test"]

    async def parse(self, response):
        yield {"title": "a", "url": "https://ex.com/a"}
        yield {"title": "b", "url": "https://ex.com/b"}


class _RuntimeSpider(Spider):
    name = "runtime-fixture"
    start_urls = ["https://ex.com/"]
    delay = 0.5
    allowed_domains = ["ex.com"]
    max_depth = 1

    async def parse(self, response):
        yield {"title": "a"}


class _OnePageFetch:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def fetch(self, request):
        return Response.from_http(
            request=request,
            url=request.url,
            status=200,
            headers={"content-type": "text/html"},
            content=b"<html><body>ok</body></html>",
            header_encoding="utf-8",
        )


async def test_crawl_evo_writes_signal(tmp_path: Path, monkeypatch):
    module = _write_module(
        tmp_path,
        "from zerg import Spider\n\nclass _TwoItemSpider(Spider):\n    pass\n",
    )
    monkeypatch.setattr("zerg.engine.inspect.getsourcefile", lambda cls: str(module))
    out = await crawl(
        _TwoItemSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )

    assert out["items"] == 2
    lines = (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    signals = [json.loads(line) for line in lines.splitlines()]
    assert len(signals) == 1
    signal = signals[0]
    assert signal["spider"] == "fixture"
    assert signal["tags"] == ["test"]
    assert signal["keep"] == "experience"
    assert signal["features"] == []
    assert signal["stats"]["items"] == 2
    assert signal["stats"]["requests"] == 1
    assert signal["stats"]["items_per_req"] == 2.0
    assert signal["by_status"] == {"200": 1}
    assert signal["item_keys"] == {"title": 2, "url": 2}
    assert signal["failure_samples"] == []
    assert signal["yield_requests"] == 0
    assert signal["exception"] is None
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", signal["ts"])


async def test_crawl_evo_is_opt_in(tmp_path: Path):
    await crawl(
        _TwoItemSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo_dir=tmp_path / "evo",
    )
    assert not (tmp_path / "evo" / "signals.jsonl").exists()


async def test_crawl_evo_appends_one_line_per_run(tmp_path: Path):
    for _ in range(2):
        await crawl(
            _TwoItemSpider,
            fetcher=_OnePageFetch(),
            data_dir=tmp_path / "data",
            evo=True,
            evo_dir=tmp_path / "evo",
        )
    lines = (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    assert len(lines.splitlines()) == 2


async def test_evolve_consumes_a_crawl_signal(tmp_path: Path):
    await crawl(
        _TwoItemSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )

    summary = evo.evolve(tmp_path / "evo")
    memory = json.loads((tmp_path / "evo" / "memory.json").read_text(encoding="utf-8"))

    assert summary["runs"] == 1
    assert summary["spiders"] == 1
    assert summary["proposals"] == 0
    assert memory["spiders"]["fixture"]["item_keys"] == ["title", "url"]
    assert memory["spiders"]["fixture"]["stats"]["items"] == 2


class _FailingSpider(Spider):
    name = "failing"
    start_urls = ["https://ex.com/"]

    async def parse(self, response):
        raise RuntimeError("boom")


class _FollowSpider(Spider):
    name = "follower"
    start_urls = ["https://ex.com/"]

    async def parse(self, response):
        if "page2" in response.url:
            yield {"title": "x", "url": response.url}
        else:
            yield response.follow("https://ex.com/page2")


class _FatalSpider(Spider):
    name = "fatal"
    start_urls = ["https://ex.com/"]

    async def start(self):
        raise RuntimeError("boom")
        yield


class _BadClosePipeline:
    async def open(self, spider):
        return None

    async def close(self, spider):
        raise ValueError("close failed")


class _BadOpenPipeline:
    async def open(self, spider):
        raise ValueError("open failed")

    async def close(self, spider):
        return None


async def test_crawl_evo_cancel_is_not_masked_by_close_error(tmp_path: Path):
    started = asyncio.Event()

    class _BlockingSpider(Spider):
        name = "blocking"
        start_urls = ["https://ex.com/"]

        async def start(self):
            started.set()
            await asyncio.Event().wait()
            yield

    task = asyncio.create_task(
        crawl(
            _BlockingSpider,
            fetcher=_OnePageFetch(),
            data_dir=tmp_path / "data",
            evo=True,
            evo_dir=tmp_path / "evo",
            pipelines=[_BadClosePipeline()],
        )
    )
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert not (tmp_path / "evo" / "signals.jsonl").exists()


async def test_crawl_evo_records_failures(tmp_path: Path):
    await crawl(
        _FailingSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )
    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )

    assert signal["stats"]["errors"] == 1
    assert len(signal["failure_samples"]) == 1
    assert "RuntimeError" in signal["failure_samples"][0]


async def test_crawl_evo_counts_request_yields(tmp_path: Path):
    await crawl(
        _FollowSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )
    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )

    assert signal["yield_requests"] == 1
    assert signal["item_keys"] == {"title": 1, "url": 1}


async def test_crawl_evo_records_fatal_error(tmp_path: Path):
    with pytest.raises(RuntimeError, match="boom"):
        await crawl(
            _FatalSpider,
            fetcher=_OnePageFetch(),
            data_dir=tmp_path / "data",
            evo=True,
            evo_dir=tmp_path / "evo",
        )

    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )
    assert signal["spider"] == "fatal"
    assert "RuntimeError: boom" in signal["exception"]
    assert signal["stats"]["requests"] == 0


async def test_crawl_evo_fatal_survives_pipeline_close_error(tmp_path: Path):
    with pytest.raises(RuntimeError, match="boom"):
        await crawl(
            _FatalSpider,
            fetcher=_OnePageFetch(),
            data_dir=tmp_path / "data",
            evo=True,
            evo_dir=tmp_path / "evo",
            pipelines=[_BadClosePipeline()],
        )

    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )
    assert "RuntimeError: boom" in signal["exception"]


async def test_crawl_evo_records_pipeline_open_failure(tmp_path: Path):
    with pytest.raises(ValueError, match="open failed"):
        await crawl(
            _FatalSpider,
            fetcher=_OnePageFetch(),
            data_dir=tmp_path / "data",
            evo=True,
            evo_dir=tmp_path / "evo",
            pipelines=[_BadOpenPipeline()],
        )

    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )
    assert "ValueError: open failed" in signal["exception"]


async def test_crawl_evo_repairs_missing_trailing_newline(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    (evo_dir / "signals.jsonl").write_text('{"spider": "old"}', encoding="utf-8")

    await crawl(
        _TwoItemSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=evo_dir,
    )

    signals = evo.read_signals(evo_dir / "signals.jsonl")
    assert len(signals) == 2
    assert signals[0]["spider"] == "old"
    assert signals[1]["spider"] == "fixture"


def test_append_signal_writes_one_line(tmp_path: Path):
    path = tmp_path / "evo" / "signals.jsonl"
    evo.append_signal(path, {"spider": "a"})
    evo.append_signal(path, {"spider": "b"})

    signals = evo.read_signals(path)
    assert [signal["spider"] for signal in signals] == ["a", "b"]


def test_append_signal_repairs_missing_newline(tmp_path: Path):
    path = tmp_path / "signals.jsonl"
    path.write_text('{"spider": "old"}', encoding="utf-8")

    evo.append_signal(path, {"spider": "new"})

    signals = evo.read_signals(path)
    assert [signal["spider"] for signal in signals] == ["old", "new"]


def test_append_signal_without_fcntl_falls_back(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("zerg.evo.fcntl", None)
    path = tmp_path / "signals.jsonl"

    evo.append_signal(path, {"spider": "a"})
    evo.append_signal(path, {"spider": "b"})

    assert [signal["spider"] for signal in evo.read_signals(path)] == ["a", "b"]


def test_append_signal_is_thread_safe(tmp_path: Path):
    path = tmp_path / "signals.jsonl"

    def worker(index: int) -> None:
        for run in range(25):
            evo.append_signal(path, {"spider": f"s{index}-{run}"})

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))

    signals = evo.read_signals(path)
    assert len(signals) == 200
    assert {signal["spider"] for signal in signals} == {
        f"s{index}-{run}" for index in range(8) for run in range(25)
    }


# ── AST feature scan ────────────────────────────────────────────────


def _write_module(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "spider_mod.py"
    path.write_text(source, encoding="utf-8")
    return path


def _write_package(tmp_path: Path, files: dict[str, str]) -> None:
    for relative, source in files.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")


@pytest.mark.parametrize(
    ("call", "feature"),
    [
        ("response.extract_all('.x', {})", "parse.extract_all"),
        ("response.extract({})", "parse.extract"),
        ("response.css('.x')", "parse.css"),
        ("response.css_all('.x')", "parse.css_all"),
        ("response.css_first('.x')", "parse.css"),
        ("response.css_attr('.x', 'href')", "parse.css"),
        ("response.json()", "parse.json"),
        ("response.follow('/x')", "parse.follow"),
        ("feed_items('<rss/>')", "extract.feed"),
        ("embedded_json('<script/>')", "extract.embedded_json"),
        ("json_ld('<script/>')", "extract.json_ld"),
        ("process_jsl_html('x')", "jsl.process"),
        ("solve_go_clearance('x')", "jsl.process"),
        ("detect_waf('x')", "util.detect_waf"),
        ("detect_waf_response(None)", "util.detect_waf"),
        ("form_body({})", "util.form_body"),
        ("rate_limit_headers({})", "util.rate_limit"),
        ("strip_jsonp('x')", "extract.jsonp"),
        ("jsonl()", "pipe.jsonl"),
        ("require_keys(('a',))", "pipe.require_keys"),
        ("paginate('x')", "util.paginate"),
        ("media('x')", "media"),
    ],
)
def test_scan_spider_features_maps_calls(tmp_path: Path, call: str, feature: str):
    source = f"class S:\n    def parse(self, response):\n        {call}\n"
    assert evo.scan_spider_features(_write_module(tmp_path, source)) == [feature]


@pytest.mark.parametrize(
    ("assignment", "feature"),
    [
        ("use_impersonate = True", "http.impersonate"),
        ("delay = 1.0", "http.delay"),
        ("requests_per_second = 2.0", "http.delay"),
        ("allowed_domains = ['ex.com']", "sched.allowed_domains"),
        ("max_depth = 2", "sched.max_depth"),
        ("challenge_statuses = [521]", "spider.challenge_statuses"),
    ],
)
def test_scan_spider_features_maps_attributes(
    tmp_path: Path, assignment: str, feature: str
):
    source = f"class S:\n    {assignment}\n"
    assert evo.scan_spider_features(_write_module(tmp_path, source)) == [feature]


def test_scan_spider_features_rejects_syntax_error(tmp_path: Path):
    path = _write_module(tmp_path, "def broken(:\n")
    with pytest.raises(ValueError, match="spider_mod.py"):
        evo.scan_spider_features(path)


def test_scan_spider_features_accepts_utf8_bom(tmp_path: Path):
    path = tmp_path / "bom.py"
    path.write_bytes(
        b"\xef\xbb\xbfclass S:\n"
        b"    def parse(self, response):\n"
        b"        response.css('.x')\n"
    )
    assert evo.scan_spider_features(path, class_name="S") == ["parse.css"]


def test_scan_spider_features_scopes_to_one_class(tmp_path: Path):
    path = _write_module(
        tmp_path,
        """
def helper(tree):
    tree.json()

class S:
    def parse(self, response):
        response.css(".x")
""",
    )

    assert evo.scan_spider_features(path, class_name="S") == ["parse.css"]
    assert evo.scan_spider_features(path) == ["parse.css", "parse.json"]


def test_scan_spider_features_rejects_unknown_class(tmp_path: Path):
    path = _write_module(tmp_path, "class S:\n    pass\n")
    with pytest.raises(ValueError, match="Nope"):
        evo.scan_spider_features(path, class_name="Nope")


def test_scan_spider_features_dedupes_shared_feature(tmp_path: Path):
    path = _write_module(
        tmp_path,
        "class S:\n"
        "    def parse(self, response):\n"
        "        process_jsl_html('x')\n"
        "        solve_go_clearance('x')\n",
    )
    assert evo.scan_spider_features(path, class_name="S") == ["jsl.process"]


def test_scan_spider_features_follows_local_base_classes(tmp_path: Path):
    path = _write_module(
        tmp_path,
        "class Base(Spider):\n"
        "    def parse(self, response):\n"
        "        response.css('.x')\n"
        "\n"
        "class Site(Base):\n"
        "    def parse(self, response):\n"
        "        response.json()\n",
    )

    assert evo.scan_spider_features(path, class_name="Site") == [
        "parse.css",
        "parse.json",
    ]


def test_scan_spider_features_ignores_unknown_bases(tmp_path: Path):
    path = _write_module(
        tmp_path,
        "class Site(UnknownBase):\n"
        "    def parse(self, response):\n"
        "        response.css('.x')\n",
    )

    assert evo.scan_spider_features(path, class_name="Site") == ["parse.css"]


def test_scan_spider_features_follows_relative_imports(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
            "pkg/site.py": (
                "from .base import Base\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css",
        "parse.json",
    ]


def test_scan_spider_features_follows_absolute_imports(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.extract_all('.x', {})\n"
            ),
            "pkg/site.py": (
                "from pkg.base import Base\n\nclass Site(Base):\n    pass\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.extract_all"
    ]


def test_scan_spider_features_follows_aliased_module_imports(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css_all('.x')\n"
            ),
            "pkg/site.py": (
                "import pkg.base as pb\n\nclass Site(pb.Base):\n    pass\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css_all"
    ]


def test_scan_spider_features_handles_import_cycles_and_missing_modules(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/a.py": (
                "from .b import B\n"
                "\n"
                "class A(B):\n"
                "    def parse(self, response):\n"
                "        response.css('.a')\n"
            ),
            "pkg/b.py": (
                "from .a import A\n"
                "\n"
                "class B(A):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
            "pkg/site.py": (
                "from .a import A\n"
                "from .missing import Base\n"
                "\n"
                "class Site(A, Base):\n"
                "    pass\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css",
        "parse.json",
    ]


def test_scan_spider_features_does_not_escape_project_root(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "evil.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
        },
    )
    _write_package(
        tmp_path / "proj",
        {
            "pkg/__init__.py": "",
            "pkg/site.py": (
                "from evil import Base\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
        },
    )

    assert evo.scan_spider_features(
        tmp_path / "proj/pkg/site.py", class_name="Site"
    ) == ["parse.json"]


def test_scan_spider_features_follows_package_reexports(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "from .base import Base\n",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
            "pkg/site.py": ("from pkg import Base\n\nclass Site(Base):\n    pass\n"),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css"
    ]


def test_scan_spider_features_follows_dot_imports(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "from .base import Base\n",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.extract_all('.x', {})\n"
            ),
            "pkg/site.py": ("from . import Base\n\nclass Site(Base):\n    pass\n"),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.extract_all"
    ]


def test_scan_spider_features_follows_imported_submodule_attr(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css_all('.x')\n"
            ),
            "pkg/site.py": ("from . import base\n\nclass Site(base.Base):\n    pass\n"),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css_all"
    ]


def test_scan_spider_features_prefers_binding_before_class(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
            "pkg/site.py": (
                "from .base import Base\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.css_all('.x')\n"
                "\n"
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.form_body({})\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css_all",
        "parse.json",
    ]


def test_scan_spider_features_ignores_framework_base(tmp_path: Path, monkeypatch):
    framework = tmp_path / "zerg"
    framework.mkdir()
    (framework / "__init__.py").write_text(
        "from .spider import Spider\n", encoding="utf-8"
    )
    (framework / "spider.py").write_text(
        "class Spider:\n    use_impersonate = False\n    challenge_statuses = []\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("zerg.evo._FRAMEWORK_ROOT", framework)
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/site.py": (
                "from zerg import Spider\n"
                "\n"
                "class Site(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css"
    ]


def test_scan_spider_features_rejects_symlinked_modules(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil.py").write_text(
        "class Base(Spider):\n"
        "    def parse(self, response):\n"
        "        response.css('.x')\n",
        encoding="utf-8",
    )
    project = tmp_path / "proj"
    (project / "pkg").mkdir(parents=True)
    (project / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    os.symlink(outside / "evil.py", project / "link.py")
    (project / "pkg" / "site.py").write_text(
        "from link import Base\n"
        "\n"
        "class Site(Base):\n"
        "    def parse(self, response):\n"
        "        response.json()\n",
        encoding="utf-8",
    )

    assert evo.scan_spider_features(project / "pkg/site.py", class_name="Site") == [
        "parse.json"
    ]


def test_scan_spider_features_ignores_level_beyond_top_package(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "base.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
            "pkg/__init__.py": "",
            "pkg/site.py": (
                "from ..base import Base\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.json"
    ]


def test_scan_spider_features_uses_class_binding_before_the_subclass(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/site.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
                "\n"
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.form_body({})\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css",
        "parse.json",
    ]


def test_scan_spider_features_uses_import_binding_before_the_subclass(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/a.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
            "pkg/b.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.form_body({})\n"
            ),
            "pkg/site.py": (
                "from .a import Base\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
                "\n"
                "from .b import Base\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css",
        "parse.json",
    ]


def test_scan_spider_features_rejects_symlinked_init(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "evil_init.py").write_text(
        "class Base(Spider):\n"
        "    def parse(self, response):\n"
        "        response.css('.x')\n",
        encoding="utf-8",
    )
    project = tmp_path / "proj"
    (project / "pkg").mkdir(parents=True)
    os.symlink(outside / "evil_init.py", project / "pkg" / "__init__.py")
    (project / "pkg" / "site.py").write_text(
        "from . import Base\n"
        "\n"
        "class Site(Base):\n"
        "    def parse(self, response):\n"
        "        response.json()\n",
        encoding="utf-8",
    )

    assert evo.scan_spider_features(project / "pkg/site.py", class_name="Site") == [
        "parse.json"
    ]


def test_scan_spider_features_ignores_nested_classes(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/site.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
                "\n"
                "def helper():\n"
                "    class Base(Spider):\n"
                "        def parse(self, response):\n"
                "            response.json()\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.extract_all('.x', {})\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css",
        "parse.extract_all",
    ]


def test_scan_spider_features_ignores_nested_imports(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/a.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
            "pkg/b.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.form_body({})\n"
            ),
            "pkg/site.py": (
                "from .a import Base\n"
                "\n"
                "def helper():\n"
                "    from .b import Base\n"
                "\n"
                "class Site(Base):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.css",
        "parse.json",
    ]


def test_scan_spider_features_uses_last_reexport(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": "from .a import Base\nfrom .b import Base\n",
            "pkg/a.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
            ),
            "pkg/b.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
            "pkg/site.py": ("from pkg import Base\n\nclass Site(Base):\n    pass\n"),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.json"
    ]


def test_scan_spider_features_ignores_symlinked_top_init(tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "init.py").write_text("", encoding="utf-8")
    (tmp_path / "evil.py").write_text(
        "class Base(Spider):\n"
        "    def parse(self, response):\n"
        "        response.css('.x')\n",
        encoding="utf-8",
    )
    project = tmp_path / "proj"
    (project / "pkg").mkdir(parents=True)
    os.symlink(outside / "init.py", project / "__init__.py")
    (project / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (project / "pkg" / "site.py").write_text(
        "from evil import Base\n"
        "\n"
        "class Site(Base):\n"
        "    def parse(self, response):\n"
        "        response.json()\n",
        encoding="utf-8",
    )

    assert evo.scan_spider_features(project / "pkg/site.py", class_name="Site") == [
        "parse.json"
    ]


def test_scan_spider_features_uses_last_root_binding(tmp_path: Path):
    _write_package(
        tmp_path,
        {
            "pkg/__init__.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.css('.x')\n"
                "\n"
                "from .b import Base\n"
            ),
            "pkg/b.py": (
                "class Base(Spider):\n"
                "    def parse(self, response):\n"
                "        response.json()\n"
            ),
            "pkg/site.py": ("from pkg import Base\n\nclass Site(Base):\n    pass\n"),
        },
    )

    assert evo.scan_spider_features(tmp_path / "pkg/site.py", class_name="Site") == [
        "parse.json"
    ]


def test_spider_runtime_features_from_class_attrs(tmp_path: Path):
    class RuntimeSpider(Spider):
        name = "runtime"
        start_urls = ["https://ex.com/"]
        delay = 0.5
        allowed_domains = ["ex.com"]
        max_depth = 1

    features = evo.spider_runtime_features(RuntimeSpider())
    assert {"http.delay", "sched.allowed_domains", "sched.max_depth"} <= set(features)


async def test_crawl_evo_merges_source_features(tmp_path: Path, monkeypatch):
    module = _write_module(
        tmp_path,
        "from zerg import Spider\n\n"
        "class _TwoItemSpider(Spider):\n"
        "    def parse(self, response):\n"
        "        response.extract_all('.row', {'t': 'h2'})\n",
    )
    monkeypatch.setattr("zerg.engine.inspect.getsourcefile", lambda cls: str(module))

    await crawl(
        _TwoItemSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )
    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )

    assert "parse.extract_all" in signal["features"]


async def test_crawl_evo_falls_back_on_undecodable_source(tmp_path: Path, monkeypatch):
    bad = tmp_path / "bad_source.py"
    bad.write_bytes(b"class _RuntimeSpider:\n    pass  # \xff\xfe\n")
    monkeypatch.setattr("zerg.engine.inspect.getsourcefile", lambda cls: str(bad))

    await crawl(
        _RuntimeSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )
    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )

    assert signal["features"] == [
        "http.delay",
        "sched.allowed_domains",
        "sched.max_depth",
    ]


async def test_crawl_evo_falls_back_when_class_is_missing(tmp_path: Path, monkeypatch):
    module = _write_module(
        tmp_path,
        "class Other:\n    def parse(self, response):\n        response.css('.x')\n",
    )
    monkeypatch.setattr("zerg.engine.inspect.getsourcefile", lambda cls: str(module))

    await crawl(
        _RuntimeSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )
    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )

    assert signal["features"] == [
        "http.delay",
        "sched.allowed_domains",
        "sched.max_depth",
    ]


async def test_crawl_evo_falls_back_when_source_is_missing(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "zerg.engine.inspect.getsourcefile",
        lambda cls: str(tmp_path / "absent.py"),
    )

    await crawl(
        _RuntimeSpider,
        fetcher=_OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )
    signal = json.loads(
        (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    )

    assert signal["features"] == [
        "http.delay",
        "sched.allowed_domains",
        "sched.max_depth",
    ]


async def test_crawl_evo_propagates_invalid_source(tmp_path: Path, monkeypatch):
    bad = _write_module(tmp_path, "def broken(:\n")
    monkeypatch.setattr("zerg.engine.inspect.getsourcefile", lambda cls: str(bad))

    with pytest.raises(ValueError, match="invalid Python"):
        await crawl(
            _TwoItemSpider,
            fetcher=_OnePageFetch(),
            data_dir=tmp_path / "data",
            evo=True,
            evo_dir=tmp_path / "evo",
        )
    assert not (tmp_path / "evo" / "signals.jsonl").exists()


# ── crawl_many and run.py wiring ────────────────────────────────────


class _OtherSpider(Spider):
    name = "other"
    start_urls = ["https://ex.com/"]

    async def parse(self, response):
        yield {"title": "z"}


async def test_crawl_many_passes_evo_to_each_spider(tmp_path: Path):
    results = await crawl_many(
        [_TwoItemSpider, _OtherSpider],
        fetcher_factory=lambda spider: _OnePageFetch(),
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )

    assert set(results) == {"fixture", "other"}
    lines = (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    signals = [json.loads(line) for line in lines.splitlines()]
    assert len(signals) == 2
    assert {signal["spider"] for signal in signals} == {"fixture", "other"}


async def test_crawl_many_passes_evo_without_factory(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("zerg.engine._build_fetcher", lambda spider: _OnePageFetch())

    results = await crawl_many(
        [_TwoItemSpider, _OtherSpider],
        data_dir=tmp_path / "data",
        evo=True,
        evo_dir=tmp_path / "evo",
    )

    assert set(results) == {"fixture", "other"}
    lines = (tmp_path / "evo" / "signals.jsonl").read_text(encoding="utf-8")
    assert len(lines.splitlines()) == 2


def _load_run_module():
    path = Path(__file__).resolve().parents[1] / "run.py"
    spec = importlib_util.spec_from_file_location("zerg_run_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib_util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_run_cli_usage_evolve_gc(tmp_path: Path, monkeypatch, capsys):
    module = _load_run_module()
    monkeypatch.setattr(module, "DATA", tmp_path)
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(evo_dir, [_signal("2026-07-22T00:00:00Z", "hn")])

    assert module.main(["--usage"]) == 0
    assert "[异虫.store]" in capsys.readouterr().out

    assert module.main(["--evolve"]) == 0
    evolve_out = capsys.readouterr().out
    assert "[zerg.evo]" in evolve_out
    assert "runs=1" in evolve_out

    assert module.main(["--gc", "--dry-run"]) == 0
    assert "[zerg.gc]" in capsys.readouterr().out


def test_run_cli_evo_flag_reaches_crawl_many(tmp_path: Path, monkeypatch):
    module = _load_run_module()
    monkeypatch.setattr(module, "DATA", tmp_path)
    captured = {}

    async def fake_crawl_many(selected, **kwargs):
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(module, "discover", lambda name: {"fixture": _TwoItemSpider})
    monkeypatch.setattr(module, "crawl_many", fake_crawl_many)

    assert module.main(["--evo", "fixture"]) == 0
    assert captured["evo"] is True
    assert captured["evo_dir"] == tmp_path / "evo"


def test_run_cli_gc_protects_evo(tmp_path: Path, monkeypatch):
    module = _load_run_module()
    monkeypatch.setattr(module, "DATA", tmp_path)
    real_policy = module.GCPolicy
    monkeypatch.setattr(
        module,
        "GCPolicy",
        lambda **kwargs: real_policy(max_spider_bytes=0, **kwargs),
    )
    (tmp_path / "evo").mkdir()
    (tmp_path / "evo" / "signals.jsonl").write_text(
        '{"spider": "x"}\n', encoding="utf-8"
    )
    (tmp_path / "spider").mkdir()
    (tmp_path / "spider" / "data.txt").write_text("x", encoding="utf-8")

    assert module.main(["--gc"]) == 0
    assert (tmp_path / "evo" / "signals.jsonl").exists()
    assert not (tmp_path / "spider").exists()


def test_run_cli_keep_experience_and_items(tmp_path: Path, monkeypatch):
    module = _load_run_module()
    monkeypatch.setattr(module, "DATA", tmp_path)
    monkeypatch.setattr(module, "discover", lambda name: {"fixture": _TwoItemSpider})
    real_crawl_many = module.crawl_many

    async def fake_crawl_many(selected, **kwargs):
        kwargs["fetcher_factory"] = lambda spider: _OnePageFetch()
        return await real_crawl_many(selected, **kwargs)

    monkeypatch.setattr(module, "crawl_many", fake_crawl_many)
    signals = tmp_path / "evo" / "signals.jsonl"
    items = tmp_path / "fixture" / "items.jsonl"

    assert module.main(["fixture"]) == 0
    assert signals.exists()
    assert not items.exists()

    assert module.main(["--keep", "items", "fixture"]) == 0
    assert items.exists()
    assert len(signals.read_text(encoding="utf-8").splitlines()) == 1

    assert module.main(["--keep", "items", "--evo", "fixture"]) == 0
    assert len(signals.read_text(encoding="utf-8").splitlines()) == 2
    assert items.exists()
    rows = [json.loads(line) for line in items.read_text(encoding="utf-8").splitlines()]
    assert rows and rows[0]["title"] == "a"

    with pytest.raises(SystemExit):
        module.main(["--keep", "junk", "fixture"])


# ── pits ────────────────────────────────────────────────────────────


def _signal_with(**kwargs) -> dict:
    spider = kwargs.pop("spider", "sick")
    features = kwargs.pop("features", ())
    item_keys = kwargs.pop("item_keys", ())
    signal = _signal(
        "2026-07-22T00:00:00Z", spider, features=features, item_keys=item_keys
    )
    signal["stats"].update(kwargs)
    return signal


def test_detect_pits_flags_health_challenge_and_empty():
    signals = [
        _signal_with(spider="sick", error_rate=0.5, errors=1),
        _signal_with(spider="walled", challenges=6),
        _signal_with(spider="empty", requests=5, items=0),
        _signal_with(spider="ok", items=3),
    ]
    pits = evo.detect_pits(evo.aggregate(signals))
    by_id = {pit["id"]: pit for pit in pits}

    assert set(by_id) == {
        "PIT-AUTO-health-sick",
        "PIT-AUTO-challenge-walled",
        "PIT-AUTO-empty-empty",
    }
    assert by_id["PIT-AUTO-health-sick"]["kind"] == "health"
    assert by_id["PIT-AUTO-health-sick"]["sites"] == ["sick"]
    assert by_id["PIT-AUTO-health-sick"]["status"] == "open"
    assert "0.50" in by_id["PIT-AUTO-health-sick"]["symptom"]
    assert by_id["PIT-AUTO-challenge-walled"]["symptom"] == "challenges=6"
    assert by_id["PIT-AUTO-empty-empty"]["symptom"] == "requests=5 items=0"


def test_evolve_report_lists_pits(tmp_path: Path):
    evo_dir = tmp_path / "evo"
    evo_dir.mkdir()
    _write_signals(
        evo_dir,
        [
            _signal_with(spider="sick", error_rate=0.5, errors=1),
            _signal_with(spider="hn", features=("x",)),
            _signal_with(spider="lobsters", features=("x",)),
        ],
    )

    evo.evolve(evo_dir, now="2026-12-15T00:00:00Z")
    report = (evo_dir / "REPORT.md").read_text(encoding="utf-8")

    assert "## Pits" in report
    assert "PIT-AUTO-health-sick" in report
    assert "error_rate=0.50" in report
    assert "CAN-AUTO-feature-reuse" in report
    assert report.index("CAN-AUTO-feature-reuse") < report.index("## Pits")


def test_detect_pits_error_rate_boundary():
    def ids(rate) -> set[str]:
        signal = _signal_with(spider="s", error_rate=rate)
        return {pit["id"] for pit in evo.detect_pits(evo.aggregate([signal]))}

    assert "PIT-AUTO-health-s" not in ids(0.249999)
    assert "PIT-AUTO-health-s" in ids(0.25)
    assert "PIT-AUTO-health-s" in ids("0.5")
    assert "PIT-AUTO-health-s" not in ids("junk")


def test_detect_pits_allows_multiple_per_spider():
    signal = _signal_with(spider="bad", error_rate=0.5, challenges=2)
    ids = [pit["id"] for pit in evo.detect_pits(evo.aggregate([signal]))]
    assert ids == ["PIT-AUTO-health-bad", "PIT-AUTO-challenge-bad"]
