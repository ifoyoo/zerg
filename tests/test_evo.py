"""Evolution engine tests — offline, synthetic signals only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from zerg import evo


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
