"""Verify has to say no.

Each test here builds a real title, breaks one thing about it, and checks that
verify catches that one thing and refuses to let the title publish. The first
test proves the unbroken title passes, so a failure in the others means the
break was caught rather than that nothing ever passes.
"""

from __future__ import annotations

import json
import shutil
from types import SimpleNamespace

import pytest

from pipeline import verify
from pipeline.catalog import STATUS_FAILED, kid_mode_titles, read_entry
from pipeline.flashmap_adapter import FlashmapAdapter, parse_map
from pipeline.hideplan import CoverInterval
from pipeline.ingest import IngestOptions, ingest_title
from pipeline.render import make_neutral_still, still_is_flat
from pipeline.verify import (
    OUTCOME_COVER_PROVEN_DRAWN,
    OUTCOME_FAILED,
    OUTCOME_NO_FLAGGED_SEGMENTS,
    apply_to_catalog,
    compare_rendition_to_source,
    verify_title,
)
from pipeline.verify import main as verify_main

from .clips import make_calm_clip
from .conftest import needs_ffmpeg

pytestmark = needs_ffmpeg

FLAGGED = [[3000, 4000, "general"]]


@pytest.fixture
def built(tmp_path, analyzer, keypair):
    """A title with every artifact built, but not yet verified."""
    private, public = keypair
    source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
    analyzer.flag("clip.mp4", segments={"wcag": FLAGGED})
    options = IngestOptions(
        presets=["wcag"],
        key=str(private),
        pub=str(public),
        poster_count=2,
        bif_interval_ms=2000,
        x264_preset="ultrafast",
        skip_verify=True,
        # These regression guards concern the legacy single-still sampling
        # path. test_sceneholds.py covers the new per-interval default.
        scene_holds=False,
    )
    result = ingest_title(source, tmp_path / "out", options)
    return {
        "result": result,
        "layout": result.layout,
        "source": source,
        "analyzer": analyzer,
        "public": public,
        "workdir": tmp_path / "out",
    }


@pytest.fixture
def calm_built(tmp_path, analyzer, keypair):
    """A title the analyzer found nothing in, built but not yet verified.

    The fourteen real titles in this state are gentle cloud, sunset and wave
    footage: the analyzer looked and nothing was over the thresholds.
    """
    private, public = keypair
    source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
    options = IngestOptions(
        presets=["wcag"],
        key=str(private),
        pub=str(public),
        poster_count=2,
        bif_interval_ms=2000,
        x264_preset="ultrafast",
        skip_verify=True,
        # Keep the legacy zero-interval proof path explicit as well.
        scene_holds=False,
    )
    result = ingest_title(source, tmp_path / "out", options)
    return {
        "result": result,
        "layout": result.layout,
        "source": source,
        "analyzer": analyzer,
        "public": public,
        "workdir": tmp_path / "out",
    }


def run_verify(built, **overrides):
    kwargs = dict(
        source=built["source"],
        presets=["wcag"],
        adapter=FlashmapAdapter(),
        pub_key=built["public"],
        rerender_cover_model=False,
    )
    kwargs.update(overrides)
    return verify_title(built["layout"], **kwargs)


def failed_names(report):
    return [check.name for check in report.failures]


def check_named(report, name):
    """The one check with this name, or None when it never ran."""
    return next((check for check in report.checks if check.name == name), None)


class TestAGoodTitlePasses:
    def test_legacy_recipe_still_reads_a_signed_profile_string(self, built, keypair):
        from pipeline.registry import load_private_key, sign_document, write_registry

        private, _ = keypair
        path = built["layout"].map_path("wcag")
        document = json.loads(path.read_text())
        document["profile"] = "wcag"
        write_registry(sign_document(document, load_private_key(private)), path)
        report = run_verify(built, playback_compatible=False)
        assert report.passed, failed_names(report)

    def test_nothing_broken_means_it_passes(self, built, monkeypatch):
        from pipeline.packaged_library import _check_report_privacy

        # Real successful CLI output may echo both absolute input paths.
        original = FlashmapAdapter.verify
        def verbose_success(self, *args, **kwargs):
            result = original(self, *args, **kwargs)
            assert result.ok
            return SimpleNamespace(ok=True, returncode=0, stderr="",
                                   stdout=f"OK {args[0]} verifies against {args[1]}")
        monkeypatch.setattr(FlashmapAdapter, "verify", verbose_success)
        report = run_verify(built)
        assert report.passed, failed_names(report)
        assert len(report.checks) > 10
        assert report.source_path == f"sha256:{built['layout'].sha256}"
        _check_report_privacy(report.to_dict())
        assert str(built["source"].parent) not in json.dumps(report.to_dict())


class TestARenditionWithAViolation:
    def test_a_violation_left_in_the_safe_rendition_blocks_publishing(self, built):
        # The analyzer now reports a flash inside the kid safe rendition.
        built["analyzer"].flag("safe.mp4", segments={"wcag": [[1000, 1200, "general"]]})
        report = run_verify(built)
        assert not report.passed
        assert "safe_rendition_clean:wcag" in failed_names(report)

    def test_a_violation_left_under_the_on_device_cover_blocks_publishing(self, built):
        built["analyzer"].flag(
            "cover_model_wcag.mp4", segments={"wcag": [[3100, 3300, "general"]]}
        )
        report = run_verify(built)
        assert not report.passed
        assert "cover_model_clean:wcag" in failed_names(report)

    def test_an_analyzer_that_cannot_read_the_rendition_blocks_publishing(self, built):
        built["analyzer"].fail_on("safe.mp4", "could not decode")
        report = run_verify(built)
        assert not report.passed
        assert "safe_rendition_clean:wcag" in failed_names(report)

    def test_a_rendition_that_covered_nothing_is_caught_without_the_analyzer(self, built):
        # The analyzer still says the rendition is clean, because the source
        # clip has no flash in it. Only the check against the cover still can
        # tell that the covering step did nothing.
        layout = built["layout"]
        shutil.copyfile(built["source"], layout.safe_master("wcag"))
        report = run_verify(built)
        assert not report.passed
        assert "cover_actually_drawn:wcag" in failed_names(report)

    def test_a_missing_rendition_blocks_publishing(self, built):
        built["layout"].safe_master("wcag").unlink()
        report = run_verify(built)
        assert not report.passed
        assert "safe_rendition_present:wcag" in failed_names(report)


class TestATamperedMap:
    @pytest.mark.parametrize("profile", ["broadcast", None])
    def test_even_a_valid_signature_cannot_replace_the_requested_profile(self, built, keypair, profile):
        from pipeline.registry import load_private_key, sign_document, write_registry

        private, _ = keypair
        path = built["layout"].map_path("wcag")
        data = json.loads(path.read_text())
        data["profile"]["name"] = profile
        write_registry(sign_document(data, load_private_key(private)), path)
        report = run_verify(built)
        assert check_named(report, "map_signature:wcag").passed
        assert check_named(report, "map_hash:wcag").passed
        assert "map_profile:wcag" in failed_names(report)
        assert not report.passed

    def test_removing_a_flagged_span_from_a_signed_map_is_caught(self, built):
        layout = built["layout"]
        data = json.loads(layout.map_path("wcag").read_text())
        # A careful tamper: the segment goes, and the summary is edited to
        # match, so the map still reads as a consistent clean map. Only the
        # signature can tell.
        data["segments"] = []
        data["summary"] = {**data["summary"], "pass": True, "segment_count": 0}
        layout.map_path("wcag").write_text(json.dumps(data))

        report = run_verify(built)
        assert not report.passed
        assert "map_signature:wcag" in failed_names(report)

    def test_a_careless_tamper_is_caught_before_the_signature_check(self, built):
        layout = built["layout"]
        data = json.loads(layout.map_path("wcag").read_text())
        data["segments"] = []
        layout.map_path("wcag").write_text(json.dumps(data))

        report = run_verify(built)
        assert not report.passed
        assert "map_readable:wcag" in failed_names(report)

    def test_a_map_that_cannot_be_parsed_is_caught(self, built):
        built["layout"].map_path("wcag").write_text("{ not json")
        report = run_verify(built)
        assert not report.passed
        assert "map_readable:wcag" in failed_names(report)

    def test_a_map_with_no_segment_list_is_not_read_as_clean(self, built):
        layout = built["layout"]
        data = json.loads(layout.map_path("wcag").read_text())
        data.pop("segments")
        layout.map_path("wcag").write_text(json.dumps(data))
        report = run_verify(built)
        assert not report.passed
        assert "map_readable:wcag" in failed_names(report)

    def test_no_public_key_means_no_publishing(self, built):
        report = run_verify(built, pub_key=None)
        assert not report.passed
        assert "map_signature:wcag" in failed_names(report)

    def test_a_plan_that_does_not_match_its_map_is_caught(self, built):
        layout = built["layout"]
        plan = json.loads(layout.plan_path("wcag").read_text())
        plan["intervals"] = []
        layout.plan_path("wcag").write_text(json.dumps(plan))
        report = run_verify(built)
        assert not report.passed
        assert "plan_matches_map:wcag" in failed_names(report)

    def test_a_plan_whose_reasons_do_not_match_its_map_is_caught(self, built):
        layout = built["layout"]
        plan = json.loads(layout.plan_path("wcag").read_text())
        plan["intervals"][0]["reason"] = "red"
        layout.plan_path("wcag").write_text(json.dumps(plan))

        report = run_verify(built)
        assert not report.passed
        assert "plan_matches_map:wcag" in failed_names(report)

    def test_verify_catches_a_dim_rule_that_lets_red_through(self, built, monkeypatch):
        """Break the red rule in the code and watch verify notice.

        Red intervals are opaque by construction, so no plan file on disk can
        put one in the dim list. The only way this guard can fail is if the
        rule itself changes, which is what this test does on purpose.
        """
        from pipeline import hideplan

        layout = built["layout"]
        plan = json.loads(layout.plan_path("wcag").read_text())
        plan["intervals"][0]["reason"] = "red"
        layout.plan_path("wcag").write_text(json.dumps(plan))

        def dims_everything(interval, *, allow_dim: bool = True) -> str:
            return hideplan.DIM if allow_dim else hideplan.OPAQUE

        monkeypatch.setattr(hideplan, "cover_mode", dims_everything)

        report = run_verify(built)
        assert not report.passed
        assert "red_always_opaque:wcag" in failed_names(report)


class TestAWrongHash:
    def test_a_map_bound_to_another_file_is_caught(self, built):
        layout = built["layout"]
        data = json.loads(layout.map_path("wcag").read_text())
        data["source_sha256"] = "b" * 64
        layout.map_path("wcag").write_text(json.dumps(data))

        report = run_verify(built)
        assert not report.passed
        names = failed_names(report)
        assert "map_hash:wcag" in names
        assert "map_signature:wcag" in names

    def test_a_source_file_that_changed_since_ingest_is_caught(self, built, tmp_path):
        other = make_calm_clip(tmp_path / "other.mp4", seconds=6.0)
        report = run_verify(built, source=other)
        assert not report.passed
        assert "source_hash" in failed_names(report)

    def test_a_missing_source_file_is_caught(self, built, tmp_path):
        report = run_verify(built, source=tmp_path / "gone.mp4")
        assert not report.passed
        assert "source_present" in failed_names(report)


class TestFramesFromFlaggedMoments:
    def test_a_poster_taken_from_a_flagged_moment_is_caught(self, built):
        layout = built["layout"]
        manifest = json.loads(layout.posters_manifest("wcag").read_text())
        manifest["posters"][0]["time_ms"] = 3500  # inside the flagged span
        layout.posters_manifest("wcag").write_text(json.dumps(manifest))

        report = run_verify(built)
        assert not report.passed
        assert "posters_calm:wcag" in failed_names(report)

    def test_a_poster_taken_from_the_guard_band_is_caught(self, built):
        layout = built["layout"]
        manifest = json.loads(layout.posters_manifest("wcag").read_text())
        manifest["posters"][0]["time_ms"] = 2600  # guard band, before the span
        layout.posters_manifest("wcag").write_text(json.dumps(manifest))

        report = run_verify(built)
        assert not report.passed
        assert "posters_calm:wcag" in failed_names(report)

    def test_a_poster_file_that_is_not_there_is_caught(self, built):
        layout = built["layout"]
        manifest = json.loads(layout.posters_manifest("wcag").read_text())
        from pathlib import Path

        Path(manifest["posters"][0]["path"]).unlink()
        report = run_verify(built)
        assert not report.passed
        assert "posters_calm:wcag" in failed_names(report)

    def test_a_trickplay_frame_from_a_flagged_moment_is_caught(self, built):
        layout = built["layout"]
        manifest = json.loads(layout.bif_manifest("wcag").read_text())
        manifest["frames"][0]["source_ms"] = 3500
        layout.bif_manifest("wcag").write_text(json.dumps(manifest))

        report = run_verify(built)
        assert not report.passed
        assert "bif_calm:wcag" in failed_names(report)

    def test_trickplay_taken_from_the_original_is_caught(self, built):
        layout = built["layout"]
        manifest = json.loads(layout.bif_manifest("wcag").read_text())
        manifest["from"] = "source"
        layout.bif_manifest("wcag").write_text(json.dumps(manifest))

        report = run_verify(built)
        assert not report.passed
        assert "bif_from_safe_rendition:wcag" in failed_names(report)

    def test_a_title_built_with_a_weaker_calm_rule_is_caught(
        self, tmp_path, analyzer, keypair
    ):
        private, public = keypair
        source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
        analyzer.flag("clip.mp4", segments={"wcag": FLAGGED})
        result = ingest_title(
            source,
            tmp_path / "out",
            IngestOptions(
                presets=["wcag"],
                key=str(private),
                pub=str(public),
                poster_count=2,
                bif_interval_ms=2000,
                calm_margin_ms=200,
                x264_preset="ultrafast",
                skip_verify=True,
            ),
        )
        report = verify_title(
            result.layout,
            source=source,
            presets=["wcag"],
            adapter=FlashmapAdapter(),
            pub_key=public,
            rerender_cover_model=False,
        )
        assert not report.passed
        assert "calm_margin_policy:wcag" in failed_names(report)

    def test_a_cover_still_from_a_flagged_moment_is_caught(self, built):
        layout = built["layout"]
        layout.still_manifest_path.write_text(
            json.dumps({"time_ms": 3500, "from": "source"})
        )
        report = run_verify(built)
        assert not report.passed
        assert "cover_still_calm" in failed_names(report)


class TestTheCommandLineBlocksPublishing:
    def test_a_good_title_exits_zero_and_lands_in_kid_mode(self, built, capsys):
        code = verify_main(
            [
                "--workdir",
                str(built["workdir"]),
                "--sha",
                built["result"].sha256,
                "--source",
                str(built["source"]),
                "--pub",
                str(built["public"]),
                "--no-rerender",
            ]
        )
        assert code == 0
        assert "VERIFY PASSED" in capsys.readouterr().out
        entry = read_entry(built["layout"].entry_path)
        assert entry.kid_mode_visible
        assert kid_mode_titles(built["layout"].index_path)

    def test_a_broken_title_exits_non_zero_and_stays_out_of_kid_mode(
        self, built, capsys
    ):
        built["analyzer"].flag("safe.mp4", segments={"wcag": [[1000, 1200, "general"]]})
        code = verify_main(
            [
                "--workdir",
                str(built["workdir"]),
                "--sha",
                built["result"].sha256,
                "--source",
                str(built["source"]),
                "--pub",
                str(built["public"]),
                "--no-rerender",
            ]
        )
        assert code == 1
        captured = capsys.readouterr()
        assert "VERIFY FAILED" in captured.err
        assert "safe_rendition_clean:wcag" in captured.err

        entry = read_entry(built["layout"].entry_path)
        assert entry.verified is False
        assert not entry.kid_mode_visible
        assert entry.status == STATUS_FAILED
        assert kid_mode_titles(built["layout"].index_path) == []

    def test_an_unknown_title_exits_two(self, tmp_path, capsys):
        code = verify_main(["--workdir", str(tmp_path), "--sha", "a" * 64])
        assert code == 2

    def test_the_report_is_written_where_the_catalog_points(self, built):
        verify_main(
            [
                "--workdir",
                str(built["workdir"]),
                "--sha",
                built["result"].sha256,
                "--source",
                str(built["source"]),
                "--pub",
                str(built["public"]),
                "--no-rerender",
            ]
        )
        report = json.loads(built["layout"].verify_report_path.read_text())
        assert report["passed"] is True
        assert report["sha256"] == built["result"].sha256


class TestIngestStopsAtVerify:
    def test_a_failing_verify_keeps_the_title_out_of_kid_mode(
        self, tmp_path, analyzer, keypair
    ):
        private, public = keypair
        source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
        analyzer.flag("safe.mp4", segments={"wcag": [[1000, 1200, "general"]]})
        analyzer.flag("clip.mp4", segments={"wcag": FLAGGED})
        result = ingest_title(
            source,
            tmp_path / "out",
            IngestOptions(
                presets=["wcag"],
                key=str(private),
                pub=str(public),
                poster_count=2,
                bif_interval_ms=2000,
                        x264_preset="ultrafast",
            ),
        )
        assert not result.verify_passed
        assert not result.publishable
        assert result.entry.verified is False
        assert kid_mode_titles(result.layout.index_path) == []

    def test_a_failing_verify_is_never_cached(self, tmp_path, analyzer, keypair):
        private, public = keypair
        source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
        analyzer.flag("safe.mp4", segments={"wcag": [[1000, 1200, "general"]]})
        analyzer.flag("clip.mp4", segments={"wcag": FLAGGED})
        options = IngestOptions(
            presets=["wcag"],
            key=str(private),
            pub=str(public),
            poster_count=2,
            bif_interval_ms=2000,
                x264_preset="ultrafast",
        )
        workdir = tmp_path / "out"
        first = ingest_title(source, workdir, options)
        assert not first.verify_passed

        second = ingest_title(source, workdir, options)
        assert "verify" in second.steps_run
        assert not second.verify_passed


class TestDimIsNotAlwaysEnough:
    def test_a_failing_cover_model_says_to_turn_dim_off(self, built):
        """A dim cover keeps a tenth of the light.

        A flash that ran the whole luminance range still changes by 0.1 after
        dimming, which is exactly the WCAG general flash threshold, so dim
        cannot save that content. When the cover model fails on a plan that
        allows dim, verify says which switch to reach for.
        """
        built["analyzer"].flag(
            "cover_model_wcag.mp4", segments={"wcag": [[3100, 3300, "general"]]}
        )
        report = run_verify(built)
        failed = [c for c in report.failures if c.name == "cover_model_clean:wcag"]
        assert failed
        assert "--no-dim" in failed[0].detail
        assert failed[0].data["dim_intervals"] >= 1

    def test_an_opaque_only_plan_gets_no_such_hint(self, tmp_path, analyzer, keypair):
        private, public = keypair
        source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
        analyzer.flag("clip.mp4", segments={"wcag": FLAGGED})
        analyzer.flag(
            "cover_model_wcag.mp4", segments={"wcag": [[3100, 3300, "general"]]}
        )
        result = ingest_title(
            source,
            tmp_path / "out",
            IngestOptions(
                presets=["wcag"],
                key=str(private),
                pub=str(public),
                poster_count=2,
                bif_interval_ms=2000,
                x264_preset="ultrafast",
                allow_dim=False,
                skip_verify=True,
            ),
        )
        report = verify_title(
            result.layout,
            source=source,
            presets=["wcag"],
            adapter=FlashmapAdapter(),
            pub_key=public,
            rerender_cover_model=False,
        )
        failed = [c for c in report.failures if c.name == "cover_model_clean:wcag"]
        assert failed
        assert "--no-dim" not in failed[0].detail
        assert failed[0].data["dim_intervals"] == 0


class TestTheRenditionMustMatchTheSource:
    """A title is analyzed from the source file and never from a re-encode.

    That only holds up while the rendition really is the same picture in the same place at
    the same times. Re-encoding can move all three: a detector run on the re-encode can find
    a bar a row taller than the source's, a filter can rescale, a mux can drop or add frames
    or slide the timeline. Any of those and the hide plan built from the source no longer
    lines up with the file that plays, so verify refuses the title.
    """

    def test_a_rescaled_rendition_blocks_publishing(self, built):
        built["analyzer"].set_geometry("safe.mp4", coded_width=640, coded_height=360)
        report = run_verify(built)
        assert not report.passed
        assert "rendition_matches_source:wcag" in failed_names(report)

    def test_a_shifted_picture_rectangle_blocks_publishing(self, built):
        # This is an analyzer that answered with a rectangle nobody asked it for. 720 down to
        # 706 is the size of the shift that blocked a real title: the re-encode crushed the
        # outermost row below the bar threshold and the detector read it as letterbox.
        built["analyzer"].set_geometry(
            "safe.mp4", picture_coded={"left": 0, "top": 0, "width": 1280, "height": 706}
        )
        report = run_verify(built)
        assert not report.passed
        failed = [c for c in report.failures if c.name == "rendition_matches_source:wcag"]
        assert failed
        assert "picture rectangle" in failed[0].detail

    def test_a_rendition_missing_frames_blocks_publishing(self, built):
        built["analyzer"].set_geometry("safe.mp4", frame_count=99)
        report = run_verify(built)
        assert not report.passed
        failed = [c for c in report.failures if c.name == "rendition_matches_source:wcag"]
        assert failed
        assert "frames" in failed[0].detail

    def test_a_start_that_slid_too_far_blocks_publishing(self, built):
        """The map's intervals are on the source timeline.

        A rendition whose timeline has slid draws every live cover that much late, out of a
        guard band that is already holding the scheduler's own lateness. Past the tolerance
        the title cannot publish.
        """
        built["analyzer"].set_geometry("safe.mp4", first_pts_ms=300.0, last_pts_ms=3600.0)
        report = run_verify(built)
        assert not report.passed
        failed = [c for c in report.failures if c.name == "rendition_matches_source:wcag"]
        assert failed
        assert "as far as that may go" in failed[0].detail

    def test_the_offset_is_not_allowed_to_eat_the_whole_guard_band(self, built):
        """400 ms is inside the 500 ms guard band and still far too far.

        The band is shared with scheduler jitter: a cover has been measured going on 86 ms
        after its marker, with the JavaScript thread away for about 335 ms. Spending the band
        on a media offset as well would leave nothing.
        """
        built["analyzer"].set_geometry("safe.mp4", first_pts_ms=400.0, last_pts_ms=3700.0)
        report = run_verify(built)
        assert not report.passed
        assert "rendition_matches_source:wcag" in failed_names(report)

    def test_a_start_renumbered_to_zero_is_allowed(self, built):
        """A re-encode routinely puts the first presentation timestamp at zero.

        The pictures and their spacing are the same, so nothing has moved relative to
        anything else. Refusing this would refuse most of the pool: its source files start
        anywhere from 3 to 67 ms in.
        """
        built["analyzer"].set_geometry(
            "safe.mp4", first_pts_ms=67.0, last_pts_ms=3367.0
        )
        report = run_verify(built)
        assert report.passed, failed_names(report)

    def test_the_offset_is_recorded_so_a_player_can_subtract_it(self, built):
        """Recorded rather than absorbed, so it costs the guard band nothing."""
        built["analyzer"].set_geometry(
            "safe.mp4", first_pts_ms=67.0, last_pts_ms=3367.0
        )
        report = run_verify(built)
        check = [c for c in report.checks if c.name == "rendition_matches_source:wcag"][0]
        assert check.data["start_offset_ms"] == pytest.approx(67.0)
        apply_to_catalog(built["layout"], report)
        entry = read_entry(built["layout"].entry_path)
        assert entry.notes["rendition_start_offset_ms"]["wcag"] == pytest.approx(67.0)

    def test_a_timeline_that_stretched_blocks_publishing(self, built):
        built["analyzer"].set_geometry("safe.mp4", last_pts_ms=3400.0)
        report = run_verify(built)
        assert not report.passed
        assert "rendition_matches_source:wcag" in failed_names(report)

    def test_a_shift_smaller_than_half_a_frame_is_allowed(self, built):
        # Container time bases round, so a rendition of a 24000/1001 source reports 41.708 ms
        # where the source reported 42. Nothing has moved by a frame, and refusing that would
        # refuse every title.
        built["analyzer"].set_geometry("safe.mp4", first_pts_ms=3.0, last_pts_ms=3303.0)
        report = run_verify(built)
        assert report.passed, failed_names(report)

    def test_the_source_rectangle_really_is_the_one_used(self, built):
        """The rendition's map has to say the rectangle was carried, not found here."""
        report = run_verify(built)
        check = [c for c in report.checks if c.name == "rendition_matches_source:wcag"][0]
        assert check.passed
        assert check.data["rendition"]["picture_source"] == "carried"


class TestComparingAMapToItsSource:
    """The comparison on its own, without building a title around it."""

    @staticmethod
    def _doc(**source_changes):
        picture = {
            "measured_on": "picture",
            "source": "carried",
            "coded": {"left": 0, "top": 0, "width": 1280, "height": 720},
        }
        source = {
            "sha256": "ab" * 32,
            "coded_width": 1280,
            "coded_height": 720,
            "frame_count": 100,
            "first_pts_ms": 0.0,
            "last_pts_ms": 3300.0,
            "frame_interval_ms": {"min": 33.333, "max": 33.333, "median": 33.333},
        }
        picture.update(source_changes.pop("picture", {}))
        source.update(source_changes)
        return parse_map(
            {"version": 1, "source": source, "picture": picture, "segments": []}
        )

    def test_two_maps_of_the_same_shape_match(self):
        matched, problems, _ = compare_rendition_to_source(self._doc(), self._doc())
        assert matched, problems

    def test_a_rendition_measured_on_its_own_rectangle_does_not_match(self):
        rendition = self._doc(picture={"source": "detected"})
        matched, problems, _ = compare_rendition_to_source(self._doc(), rendition)
        assert not matched
        assert any("not the one carried over" in problem for problem in problems)

    def test_a_narrow_guard_band_narrows_the_offset_tolerance(self):
        """A household may only ever make things stricter.

        A room that asked for a 100 ms guard band must not be handed the 150 ms of offset the
        default allows, because its band has that much less to absorb.
        """
        rendition = self._doc(first_pts_ms=120.0, last_pts_ms=3420.0)
        wide, _, _ = compare_rendition_to_source(self._doc(), rendition)
        narrow, problems, data = compare_rendition_to_source(
            self._doc(), rendition, guard_band_ms=100.0
        )
        assert wide
        assert not narrow
        assert data["start_offset_limit_ms"] == 100.0
        assert any("as far as that may go" in problem for problem in problems)

    def test_a_map_that_does_not_say_its_shape_does_not_match(self):
        """Fail closed: a rendition we cannot measure is a rendition we cannot publish."""
        bare = parse_map(
            {"version": 1, "source": {"sha256": "ab" * 32}, "picture": {}, "segments": []}
        )
        matched, problems, _ = compare_rendition_to_source(self._doc(), bare)
        assert not matched
        assert len(problems) >= 3


class TestATitleThatFlashesEndToEnd:
    """No frame of it may be shown, so the cover is a card rather than a refusal.

    Refusing the title was the old answer and it was the wrong one: the film still cannot be
    watched safely without the cover, and the cover does not have to come out of the film.
    What must not happen is a flagged frame being shown because nothing calm was found, so
    verify measures the card rather than believing the manifest.
    """

    @pytest.fixture
    def flagged_throughout(self, tmp_path, analyzer, keypair):
        private, public = keypair
        source = make_calm_clip(tmp_path / "clip.mp4", seconds=8.0)
        analyzer.flag("clip.mp4", segments_all=[[0, 8000, "general"]])
        result = ingest_title(
            source,
            tmp_path / "out",
            IngestOptions(
                presets=["wcag"],
                key=str(private),
                pub=str(public),
                poster_count=1,
                bif_interval_ms=2000,
                x264_preset="ultrafast",
                allow_dim=False,
                skip_verify=True,
            ),
        )
        return {"layout": result.layout, "source": source, "public": public}

    def test_the_title_is_ingested_instead_of_refused(self, flagged_throughout):
        layout = flagged_throughout["layout"]
        assert layout.still_path.exists()
        manifest = json.loads(layout.still_manifest_path.read_text())
        assert manifest["from"] == "neutral-card"
        assert manifest["time_ms"] is None
        assert "no frame of it that may be shown" in manifest["why"]

    def test_the_catalog_entry_says_the_cover_is_a_card(self, flagged_throughout):
        entry = read_entry(flagged_throughout["layout"].entry_path)
        assert entry.notes["cover_still_from"] == "neutral-card"

    def test_the_card_is_one_flat_colour(self, flagged_throughout):
        flat, detail = still_is_flat(flagged_throughout["layout"].still_path)
        assert flat, detail

    def test_verify_measures_the_card_rather_than_believing_the_manifest(
        self, flagged_throughout, tmp_path
    ):
        layout = flagged_throughout["layout"]
        # A frame of the film put in the card's place, with the manifest still claiming a
        # card. Verify has to catch that, because on a title like this every frame is flagged.
        from pipeline.render import extract_still

        extract_still(
            flagged_throughout["source"], time_s=1.0, out_path=layout.still_path,
            width=64, height=48,
        )
        report = verify_title(
            layout,
            source=flagged_throughout["source"],
            presets=["wcag"],
            adapter=FlashmapAdapter(),
            pub_key=flagged_throughout["public"],
            rerender_cover_model=False,
        )
        assert not report.passed
        assert "cover_still_calm" in failed_names(report)

    def test_a_real_card_passes_that_check(self, flagged_throughout):
        report = verify_title(
            flagged_throughout["layout"],
            source=flagged_throughout["source"],
            presets=["wcag"],
            adapter=FlashmapAdapter(),
            pub_key=flagged_throughout["public"],
            rerender_cover_model=False,
        )
        check = [c for c in report.checks if c.name == "cover_still_calm"][0]
        assert check.passed
        assert check.data["still_from"] == "neutral-card"

    @pytest.mark.parametrize("change", ["other_grey", "smaller", "declaration", "source_time"])
    def test_one_flat_colour_is_insufficient_for_a_neutral_cover(self, flagged_throughout, change):
        layout = flagged_throughout["layout"]
        manifest = json.loads(layout.still_manifest_path.read_text())
        if change == "other_grey":
            # Same shape, different pixels. Keep the original manifest.
            make_neutral_still(layout.still_path, width=320, height=180, rgb=(80, 80, 80))
        elif change == "smaller":
            make_neutral_still(layout.still_path, width=64, height=48)
        elif change == "declaration":
            manifest["neutral_rgb"] = [80, 80, 80]
        else:
            manifest["time_ms"] = 1000
        layout.still_manifest_path.write_text(json.dumps(manifest))
        assert still_is_flat(layout.still_path)[0]  # Every substitute passes the old check.
        report = run_verify(flagged_throughout)
        assert not report.passed
        assert "cover_still_calm" in failed_names(report)


class TestACoverStillThatCannotBeChecked:
    def test_a_still_from_the_film_with_no_time_blocks_publishing(self, built):
        """Fail closed. A question that cannot be answered is not an answer of yes."""
        manifest = json.loads(built["layout"].still_manifest_path.read_text())
        manifest["time_ms"] = None
        built["layout"].still_manifest_path.write_text(json.dumps(manifest))
        report = run_verify(built)
        assert not report.passed
        failed = [c for c in report.failures if c.name == "cover_still_calm"]
        assert failed
        assert "not from when" in failed[0].detail


class TestWhatAPassActuallyProves:
    """Two titles can both pass and have proved completely different things.

    Before this, a title with no flagged segment collected the same word as a
    title whose cover had been measured on its rendition, because the check
    that measures it only ran when there was an interval to sample. Fourteen
    of the twenty-one verified titles were in that state.
    """

    def test_a_title_with_nothing_flagged_gets_a_name_of_its_own(self, calm_built):
        report = run_verify(calm_built)
        assert report.passed, failed_names(report)
        assert report.outcome == OUTCOME_NO_FLAGGED_SEGMENTS
        assert check_named(report, "cover_actually_drawn:wcag") is None
        proof = check_named(report, "cover_proof:wcag")
        assert proof.passed
        assert proof.data["intervals"] == 0
        assert proof.data["proof_ran"] is False

    def test_a_flagged_title_that_passes_says_the_cover_was_proven_drawn(self, built):
        report = run_verify(built)
        assert report.passed, failed_names(report)
        assert report.outcome == OUTCOME_COVER_PROVEN_DRAWN
        assert check_named(report, "cover_actually_drawn:wcag").passed
        assert check_named(report, "cover_proof:wcag").data["intervals"] == 1

    def test_a_calm_title_reaches_the_catalog_under_its_own_name(self, calm_built):
        report = run_verify(calm_built)
        apply_to_catalog(calm_built["layout"], report)
        entry = read_entry(calm_built["layout"].entry_path)
        assert entry.notes["verify_outcome"] == OUTCOME_NO_FLAGGED_SEGMENTS
        # A title with nothing over the thresholds is still safe to play, so
        # naming what it proved does not take it out of kid mode.
        assert entry.kid_mode_visible

    def test_a_covered_title_reaches_the_catalog_under_the_other_one(self, built):
        report = run_verify(built)
        apply_to_catalog(built["layout"], report)
        entry = read_entry(built["layout"].entry_path)
        assert entry.notes["verify_outcome"] == OUTCOME_COVER_PROVEN_DRAWN
        assert entry.kid_mode_visible

    def test_the_summary_line_says_which_kind_of_pass_it_was(self, calm_built):
        report = run_verify(calm_built)
        assert OUTCOME_NO_FLAGGED_SEGMENTS in report.summary()

    def test_the_written_report_carries_the_outcome(self, calm_built):
        report = run_verify(calm_built)
        assert report.to_dict()["outcome"] == OUTCOME_NO_FLAGGED_SEGMENTS


class TestTheCoverProofCannotBeSkipped:
    """A title with intervals may not pass on a check that never ran.

    Seen to fail twice before the guard was trusted. Deleting the
    `cover_proof:{preset}` report.add from pipeline/verify.py, and separately
    short-circuiting it to `True`, each turn three of these red:

        FAILED pipeline/tests/test_verify.py::TestTheCoverProofCannotBeSkipped::
        test_an_empty_sample_takes_the_proof_away_and_verify_refuses
            assert not report.passed
        E   AssertionError: assert not True
        E    +  where True = VerifyReport(sha256='bf564a6819ff', ...).passed

        FAILED ...::test_a_drawn_check_that_ran_and_failed_is_not_read_as_a_proof
        E   AssertionError: assert 'cover_proof:wcag' in ['cover_actually_drawn:wcag']

    All three pass again once the check is restored.
    """

    def test_an_empty_sample_takes_the_proof_away_and_verify_refuses(
        self, built, monkeypatch
    ):
        # Exactly what a plan with no interval used to do to the drawn check,
        # done to a title that does have one to cover.
        monkeypatch.setattr(verify, "COVER_SAMPLE_LIMIT", 0)
        report = run_verify(built)
        assert not report.passed
        assert "cover_proof:wcag" in failed_names(report)
        assert check_named(report, "cover_actually_drawn:wcag") is None
        assert report.outcome == OUTCOME_FAILED

    def test_a_missing_cover_still_takes_the_proof_away_and_verify_refuses(self, built):
        built["layout"].still_path.unlink()
        report = run_verify(built)
        assert not report.passed
        assert "cover_proof:wcag" in failed_names(report)

    def test_a_drawn_check_that_ran_and_failed_is_not_read_as_a_proof(self, built):
        # The rendition still shows the film, so the drawn check runs and fails.
        shutil.copyfile(built["source"], built["layout"].safe_master("wcag"))
        report = run_verify(built)
        assert not report.passed
        assert "cover_actually_drawn:wcag" in failed_names(report)
        assert "cover_proof:wcag" in failed_names(report)
        assert report.outcome == OUTCOME_FAILED

    def test_no_preset_at_all_is_never_a_pass(self, built):
        report = run_verify(built, presets=[])
        assert not report.passed
        assert "presets_checked" in failed_names(report)
        assert report.outcome == OUTCOME_FAILED


class TestTheCoverProofReachesTheEdgesOfASpan:
    """A cover drawn at the middle of a span and gone before its end is not a cover.

    Until Oct 11, 2026 the proof measured one midpoint per covered span. Seen
    to fail that day: with the still matching at every midpoint and gone one
    frame before the end of the span, the midpoint-only proof passed the title
    (`assert not report.passed` red, `cover_actually_drawn:wcag` absent from
    the failed names). It passes once the proof samples the first frame, the
    middle and the last frame of each span.
    """

    def test_a_cover_that_is_gone_before_the_span_ends_is_caught(self, built, monkeypatch):
        plan = verify._load_plan(built["layout"], "wcag")
        midpoints = {round((i.start_ms + i.end_ms) / 2000.0, 6) for i in plan.intervals}
        assert midpoints, "the fixture title has a covered span"

        def fades_before_the_end(video, still_path, *, time_s):
            return 48.0 if round(time_s, 6) in midpoints else 10.0

        monkeypatch.setattr(verify, "cover_psnr", fades_before_the_end)
        report = run_verify(built)
        assert not report.passed
        assert "cover_actually_drawn:wcag" in failed_names(report)
        drawn = check_named(report, "cover_actually_drawn:wcag")
        assert drawn.data["worst_db"] == 10.0
        assert round(drawn.data["worst_at_s"], 6) not in midpoints

    def test_the_report_says_how_each_span_was_sampled_and_by_which_ffmpeg(self, built):
        report = run_verify(built)
        drawn = check_named(report, "cover_actually_drawn:wcag")
        assert drawn.passed, drawn.detail
        assert drawn.data["samples_per_interval"] == verify.COVER_SAMPLES_PER_INTERVAL == 3
        assert isinstance(drawn.data["ffmpeg"], str) and drawn.data["ffmpeg"].startswith("ffmpeg version")

    def test_a_span_shorter_than_three_frames_is_measured_once_in_the_middle(self):
        probe = SimpleNamespace(frame_interval_median_s=1 / 30, avg_frame_rate=30.0)
        short = CoverInterval(start_ms=1000.0, end_ms=1060.0)
        assert verify._cover_sample_times(short, probe) == [1.03]
        long = CoverInterval(start_ms=2500.0, end_ms=4500.0)
        first, middle, last = verify._cover_sample_times(long, probe)
        assert first == pytest.approx(2.5 + 1 / 30)
        assert middle == pytest.approx(3.5)
        assert last == pytest.approx(4.5 - 1 / 30)

