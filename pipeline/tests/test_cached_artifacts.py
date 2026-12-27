"""Cached metadata and previews stay bound to the bytes that were produced."""

from __future__ import annotations

import json

import pytest

from pipeline.ingest import IngestOptions, ingest_title

from .clips import make_calm_clip
from .conftest import needs_ffmpeg


@pytest.fixture
def cached_title(tmp_path, analyzer, keypair):
    private, public = keypair
    source = make_calm_clip(tmp_path / "cached.mp4", seconds=6)
    analyzer.flag("cached.mp4", segments={"wcag": [[2000, 2500, "general"]]})
    options = IngestOptions(
        presets=["wcag"], key=str(private), pub=str(public),
        x264_preset="ultrafast", poster_count=1, bif_interval_ms=3000,
    )
    result = ingest_title(source, tmp_path / "out", options)
    assert result.verify_passed, result.verify_report
    return source, options, result


def _artifact(layout, name):
    return {
        "probe": (layout.probe_path, "probe"),
        "still": (layout.still_path, "still"),
        "still_manifest": (layout.still_manifest_path, "still"),
        "bif": (layout.bif_path("wcag"), "bif:wcag"),
        "bif_manifest": (layout.bif_manifest("wcag"), "bif:wcag"),
        "poster": (next(layout.posters_dir("wcag").glob("*.jpg")), "posters:wcag"),
        "posters_manifest": (layout.posters_manifest("wcag"), "posters:wcag"),
    }[name]


@needs_ffmpeg
@pytest.mark.parametrize("name", [
    "probe", "still", "still_manifest", "bif", "bif_manifest", "poster", "posters_manifest",
])
def test_same_path_changed_cached_artifact_is_regenerated_before_publication(cached_title, name):
    source, options, first = cached_title
    path, step = _artifact(first.layout, name)
    original = path.read_bytes()
    # Invalid harmless bytes also exercise regeneration before JSON or image
    # decoding. No damaged preview is ever displayed or played.
    path.write_bytes(b"changed cached output, not a picture or a manifest")
    second = ingest_title(source, first.layout.workdir, options)
    assert step in second.steps_run
    assert path.read_bytes() == original
    assert second.publishable, second.verify_report


@needs_ffmpeg
def test_missing_poster_is_a_recorded_output_and_is_regenerated(cached_title):
    source, options, first = cached_title
    poster, step = _artifact(first.layout, "poster")
    original = poster.read_bytes()
    poster.unlink()
    second = ingest_title(source, first.layout.workdir, options)
    assert step in second.steps_run
    assert poster.read_bytes() == original
    assert second.publishable, second.verify_report


@needs_ffmpeg
def test_unchanged_checked_outputs_preserve_a_work_free_restart(cached_title, ffmpeg_calls):
    source, options, first = cached_title
    state = json.loads((first.layout.root / "state.json").read_text())
    # Every committed step, not only these four, records the hash of each output.
    for step in ("probe", "still", "bif:wcag", "posters:wcag"):
        assert state["steps"][step]["output_sha256"]
    for step, record in state["steps"].items():
        assert set(record["output_sha256"]) == set(record["outputs"]) != set(), step
    poster, _ = _artifact(first.layout, "poster")
    assert first.layout.relative(poster) in state["steps"]["posters:wcag"]["outputs"]
    ffmpeg_calls.clear()
    second = ingest_title(source, first.layout.workdir, options)
    assert second.steps_run == []
    assert "verify" in second.steps_skipped
    assert not ffmpeg_calls
    assert second.publishable


@needs_ffmpeg
@pytest.mark.parametrize("old_key", ["report_representation", "analysis_profiles", "app_profile_field"])
def test_historical_report_cache_regenerates_only_verification(
    tmp_path, analyzer, keypair, monkeypatch, old_key
):
    from pipeline import ingest
    from pipeline.hashing import sha256_file

    private, public = keypair
    source = make_calm_clip(tmp_path / "calm.mp4", seconds=2)
    options = IngestOptions(presets=["wcag"], key=str(private), pub=str(public),
                            playback_compatible=old_key == "app_profile_field",
                            x264_preset="ultrafast", poster_count=1, bif_interval_ms=3000)
    fingerprint, verify = ingest.fingerprint, ingest.verify_title
    def historical_fingerprint(value):
        if isinstance(value, dict) and value.get("step") == "verify":
            value = {**value, "in": {k: v for k, v in value["in"].items() if k != old_key}}
        return fingerprint(value)
    def historical_verify(*args, **kwargs):
        report = verify(*args, **kwargs)
        report.source_path = str(kwargs["source"])
        return report
    with monkeypatch.context() as patch:
        patch.setattr(ingest, "fingerprint", historical_fingerprint)
        patch.setattr(ingest, "verify_title", historical_verify)
        old = ingest_title(source, tmp_path / "work", options)
    assert old.publishable
    paths = [old.layout.map_path("wcag"), old.layout.safe_master("wcag")]
    before = [sha256_file(path) for path in paths]
    fresh = ingest_title(source, old.layout.workdir, options)
    assert fresh.publishable and fresh.steps_run == ["verify"]
    assert fresh.verify_report["source_path"] == f"sha256:{fresh.sha256}"
    assert [sha256_file(path) for path in paths] == before


@needs_ffmpeg
def test_previously_flat_only_card_is_checked_again_once(tmp_path, analyzer, keypair, monkeypatch):
    from pipeline import ingest

    private, public = keypair
    source = make_calm_clip(tmp_path / "card.mp4", seconds=4)
    analyzer.flag("card.mp4", segments_all=[[0, 4000, "general"]])
    options = IngestOptions(presets=["wcag"], key=str(private), pub=str(public),
                            x264_preset="ultrafast", poster_count=1, bif_interval_ms=2000)
    fingerprint = ingest.fingerprint

    def earlier_policy(value):
        if isinstance(value, dict) and value.get("step") == "verify":
            inputs = dict(value["in"])
            inputs.pop("neutral_card_rgb", None)
            value = {**value, "in": inputs}
        return fingerprint(value)

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "fingerprint", earlier_policy)
        old = ingest_title(source, tmp_path / "work", options)
    assert old.publishable
    assert json.loads(old.layout.still_manifest_path.read_text())["from"] == "neutral-card"
    fresh = ingest_title(source, old.layout.workdir, options)
    assert fresh.publishable and fresh.steps_run == ["verify"]
    again = ingest_title(source, old.layout.workdir, options)
    assert again.publishable and again.steps_run == []


@needs_ffmpeg
def test_changing_the_configured_card_rebuilds_the_cover_and_rendition(
    tmp_path, analyzer, keypair, monkeypatch
):
    from pipeline import ingest, verify

    private, public = keypair
    source = make_calm_clip(tmp_path / "card.mp4", seconds=4)
    analyzer.flag("card.mp4", segments_all=[[0, 4000, "general"]])
    options = IngestOptions(presets=["wcag"], key=str(private), pub=str(public),
                            x264_preset="ultrafast", poster_count=1, bif_interval_ms=2000)
    original = ingest_title(source, tmp_path / "work", options)
    assert original.publishable
    previous = original.layout.still_path.read_bytes()
    new_grey = (48, 48, 48)
    monkeypatch.setattr(ingest, "NEUTRAL_STILL_RGB", new_grey)
    monkeypatch.setattr(verify, "NEUTRAL_STILL_RGB", new_grey)
    updated = ingest_title(source, original.layout.workdir, options)
    assert "still" in updated.steps_run and "rendition:wcag" in updated.steps_run
    assert "analyze:wcag" in updated.steps_skipped
    assert updated.publishable and updated.layout.still_path.read_bytes() != previous
    manifest = json.loads(updated.layout.still_manifest_path.read_text())
    assert manifest["neutral_rgb"] == list(new_grey)
    again = ingest_title(source, original.layout.workdir, options)
    assert again.publishable and again.steps_run == []
