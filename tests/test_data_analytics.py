import pytest
from tools.analytics_tools import SessionDataAnalyzer, render_markdown_table

U, S = "u1", "s1"


def steady(speed=4.0, distance=400, step=1.0, offset=0.0):
    n = int(distance / speed / step)
    return [{"t_sec": i * step + offset, "distance_m": i * step * speed} for i in range(n + 1)]


def run_block(start_t, start_d, reps, step=1.0):
    """reps: list of (duration_s, distance_m) moving blocks; returns samples ending at block end."""
    out, t, d = [], start_t, start_d
    for dur, dist in reps:
        for i in range(int(dur / step)):
            t += step
            d += dist / (dur / step)
            out.append({"t_sec": t, "distance_m": d})
    return out


def interval_samples(set_rests=(60, 180), reps_per_set=4, sets=2, rep_s=20, rep_m=100, rest_s=60, set_rest_s=180):
    samples = [{"t_sec": 0.0, "distance_m": 0.0}]
    marks = []
    t, d = 0.0, 0.0
    for si in range(1, sets + 1):
        for ri in range(1, reps_per_set + 1):
            start = t
            for _ in range(rep_s):
                t += 1
                d += rep_m / rep_s
                samples.append({"t_sec": t, "distance_m": d})
            marks.append({"type": "work", "start_t": start, "end_t": t, "set_index": si, "rep_index": ri})
            last_rep, last_set = ri == reps_per_set, si == sets
            if last_rep and last_set:
                break
            for _ in range(set_rest_s if last_rep else rest_s):
                t += 1
                samples.append({"t_sec": t, "distance_m": d})
    return samples, marks


@pytest.fixture
def a():
    return SessionDataAnalyzer()


def test_steady_400m_gives_four_contiguous_segments(a):
    a.ingest_samples(U, S, steady())
    r = a.split_by_distance(U, S)
    segs = r["segments"]
    assert len(segs) == 4 and r["not_covered"] == []
    assert [s["time_s"] for s in segs] == [25.0] * 4
    for prev, nxt in zip(segs, segs[1:]):
        assert prev["end_m"] == nxt["start_m"] and prev["t_end_s"] == nxt["t_start_s"]
    assert all(s["end_m"] - s["start_m"] == 100 for s in segs)


def test_unaligned_samples_are_interpolated_and_flagged(a):
    # 3 s sampling at 4 m/s: boundaries at 25 s, 50 s ... mostly between samples
    samples = [{"t_sec": i * 3.0, "distance_m": i * 12.0} for i in range(0, 35)]
    a.ingest_samples(U, S, samples)
    r = a.split_by_distance(U, S)
    segs = r["segments"]
    assert segs[0]["end_boundary"] == "interpolated" and segs[0]["data_quality"] == "interpolated"
    assert segs[0]["time_s"] == pytest.approx(25.0)
    assert segs[0]["max_gap_m"] == 12.0
    assert any("interpolated" in w for w in r["warnings"])


def test_measured_boundaries_flagged_measured(a):
    a.ingest_samples(U, S, steady())
    assert all(s["data_quality"] == "measured" for s in a.split_by_distance(U, S)["segments"])


def test_partial_last_segment_excluded_and_reported(a):
    a.ingest_samples(U, S, steady(distance=450, speed=5.0, step=1.0))
    r = a.split_by_distance(U, S)
    assert len(r["segments"]) == 4
    assert r["not_covered"][0]["start_m"] == 400 and r["not_covered"][0]["end_m"] == 450


def test_requested_range_beyond_data_is_not_estimated(a):
    a.ingest_samples(U, S, steady())
    r = a.split_by_distance(U, S, end_m=600)
    assert len(r["segments"]) == 4
    assert [(c["start_m"], c["end_m"]) for c in r["not_covered"]] == [(400, 500), (500, 600)]
    assert any("beyond" in w for w in r["warnings"])


@pytest.mark.parametrize("bad", [
    [{"t_sec": 0, "distance_m": 0}, {"t_sec": 2, "distance_m": 5}, {"t_sec": 1, "distance_m": 6}],
    [{"t_sec": 0, "distance_m": 0}, {"t_sec": 1, "distance_m": 5}, {"t_sec": 2, "distance_m": 4}],
    [{"t_sec": 0, "distance_m": -1}, {"t_sec": 1, "distance_m": 5}],
    [{"t_sec": 0, "distance_m": 0}],
    [{"t_sec": 0, "distance_m": 0}, {"t_sec": "x", "distance_m": 1}],
])
def test_bad_samples_rejected(a, bad):
    r = a.ingest_samples(U, S, bad)
    assert r["status"] == "error" and r["warnings"]
    assert a.describe_session_data(U, S)["status"] == "error"  # nothing stored


def test_overlapping_markers_rejected(a):
    marks = [{"type": "work", "start_t": 0, "end_t": 10}, {"type": "work", "start_t": 5, "end_t": 15}]
    assert a.ingest_samples(U, S, steady(), marks)["status"] == "error"


def test_4x100m_with_markers_returns_4_reps(a):
    samples, marks = interval_samples(reps_per_set=4, sets=1)
    a.ingest_samples(U, S, samples, marks)
    r = a.extract_intervals(U, S, 100, requested_reps=4, requested_sets=1)
    work = [i for i in r["intervals"] if i["kind"] == "work"]
    assert len(work) == 4 and all(w["distance_m"] == 100 and w["time_s"] == 20 for w in work)
    assert not any("MISMATCH" in w for w in r["warnings"])


def test_2x4x100m_has_8_work_rows_with_interleaved_rests(a):
    samples, marks = interval_samples()
    a.ingest_samples(U, S, samples, marks)
    r = a.extract_intervals(U, S, 100, requested_reps=4, requested_sets=2)
    kinds = [i["kind"] for i in r["intervals"]]
    assert kinds.count("work") == 8
    assert kinds == ["work", "rest"] * 3 + ["work", "set_rest"] + ["work", "rest"] * 3 + ["work"]
    rests = [i["time_s"] for i in r["intervals"] if i["kind"] == "rest"]
    set_rests = [i["time_s"] for i in r["intervals"] if i["kind"] == "set_rest"]
    assert rests == [60] * 6 and set_rests == [180]
    assert [t["reps"] for t in r["set_totals"]] == [4, 4]
    assert r["set_totals"][0]["work_distance_m"] == 400
    assert len(r["ui"]["rows"]) == 8 + 7


def test_rests_auto_detected_without_markers(a):
    samples, _ = interval_samples()
    a.ingest_samples(U, S, samples)
    r = a.extract_intervals(U, S, 100, requested_reps=4, requested_sets=2)
    assert r["data_quality"]["source"] == "auto-detected"
    assert r["data_quality"]["reps_per_set"] == {"1": 4, "2": 4}
    assert [i["time_s"] for i in r["intervals"] if i["kind"] == "set_rest"] == [180]
    assert [i["time_s"] for i in r["intervals"] if i["kind"] == "rest"] == [60] * 6
    assert not any("MISMATCH" in w for w in r["warnings"])


def test_requested_4_reps_but_3_found_warns(a):
    samples, marks = interval_samples(reps_per_set=3, sets=1)
    a.ingest_samples(U, S, samples, marks)
    r = a.extract_intervals(U, S, 100, requested_reps=4, requested_sets=1)
    assert len([i for i in r["intervals"] if i["kind"] == "work"]) == 3
    assert any("MISMATCH" in w for w in r["warnings"])


def test_wrong_rep_distance_warns(a):
    samples, marks = interval_samples(reps_per_set=2, sets=1, rep_m=80)
    a.ingest_samples(U, S, samples, marks)
    r = a.extract_intervals(U, S, 100)
    assert any("not 100" in w for w in r["warnings"])


def test_markdown_table_shape_and_escaping():
    md = render_markdown_table(["A", "B"], [["x|y", 1], ["z", None]])
    lines = md.split("\n")
    assert lines[0] == "| A | B |" and lines[1] == "| --- | --- |"
    assert len(lines) == 4
    assert "x\\|y" in lines[2]


def test_every_result_has_ui_and_markdown(a):
    a.ingest_samples(U, S, steady())
    for r in (a.describe_session_data(U, S), a.split_by_distance(U, S), a.extract_intervals(U, S, 100),
              a.split_by_distance(U, "missing")):
        assert r["ui"]["type"] == "table" and r["markdown_table"].startswith("|")
        assert {"status", "summary", "data_quality", "warnings"} <= set(r)
    md = a.split_by_distance(U, S)["markdown_table"]
    assert len(md.split("\n")) == 2 + 4


def test_hr_absent_without_channel_and_averaged_with(a):
    a.ingest_samples(U, S, steady())
    r = a.split_by_distance(U, S)
    assert all(s["avg_hr_bpm"] is None for s in r["segments"])
    assert any("No heart rate" in w for w in r["warnings"])
    with_hr = [dict(s, hr_bpm=150.0 if s["t_sec"] < 50 else 170.0) for s in steady()]
    a.ingest_samples(U, "hr", with_hr)
    segs = a.split_by_distance(U, "hr")["segments"]
    assert segs[0]["avg_hr_bpm"] == pytest.approx(150.0, abs=1.0) and segs[3]["avg_hr_bpm"] == 170.0


def test_hr_with_gap_is_not_averaged(a):
    s = steady()
    s[10]["hr_bpm"] = 150.0
    a.ingest_samples(U, S, s)
    assert all(x["avg_hr_bpm"] is None for x in a.split_by_distance(U, S)["segments"])


def test_derived_stats_from_rows(a):
    samples = [{"t_sec": 0.0, "distance_m": 0.0}, {"t_sec": 20.0, "distance_m": 100.0},
               {"t_sec": 42.0, "distance_m": 200.0}]
    a.ingest_samples(U, S, samples)
    st = a.split_by_distance(U, S)["stats"]
    assert st["best"]["index"] == 1 and st["worst"]["index"] == 2
    assert st["fade_pct_first_vs_last"] == 10.0 and st["average_time_s"] == 21.0


def test_unknown_session_does_not_invent(a):
    r = a.split_by_distance(U, "nope")
    assert r["status"] == "error" and "nothing was estimated" in r["summary"]


def test_demo_is_flagged_synthetic_and_analyzable(a):
    assert a.load_demo_session(U)["synthetic"] is True
    sid = "demo-2x4x100m"
    for r in (a.describe_session_data(U, sid), a.split_by_distance(U, sid, 100), a.extract_intervals(U, sid, 100, 4, 2)):
        assert r["synthetic"] is True and "SYNTHETIC" in r["warnings"][0]
    r = a.extract_intervals(U, sid, 100, 4, 2)
    assert r["data_quality"]["reps_per_set"] == {"1": 4, "2": 4}
    assert not any("MISMATCH" in w for w in r["warnings"])
    assert a.describe_session_data(U, "other")["status"] == "error"  # demo never loaded silently


def test_agent_wiring():
    from agents.data_analyst import data_analyst_agent, DATA_ANALYST_INSTRUCTION
    from fitness_coach import root_agent
    names = {t.__name__ for t in data_analyst_agent.tools}
    assert names == {"describe_session_data", "get_distance_splits", "get_interval_breakdown",
                     "import_session_samples", "load_demo_session"}
    assert "never guess" in DATA_ANALYST_INSTRUCTION.lower() or "Never estimate" in DATA_ANALYST_INSTRUCTION
    assert data_analyst_agent in root_agent.sub_agents


# ---- review fixes ----

def _walk_recovery_samples(reps=4, rep_s=20, rest_s=30, rep_m=100, walk_mps=1.2):
    samples, t, d = [{"t_sec": 0.0, "distance_m": 0.0}], 0.0, 0.0
    for r in range(reps):
        for _ in range(rep_s):
            t += 1
            d += rep_m / rep_s
            samples.append({"t_sec": t, "distance_m": d})
        if r < reps - 1:
            for _ in range(rest_s):
                t += 1
                d += walk_mps
                samples.append({"t_sec": t, "distance_m": d})
    return samples


def test_104m_rep_is_not_presented_as_100m(a):
    samples = [{"t_sec": float(i), "distance_m": 5.2 * i} for i in range(21)]  # 104 m in 20 s
    a.ingest_samples(U, S, samples)
    r = a.extract_intervals(U, S, 100)
    assert r["intervals"][0]["matches_rep_distance"] is False
    assert any("not a 100 m rep" in w for w in r["warnings"])


def test_rep_within_1m_matches(a):
    samples = [{"t_sec": float(i), "distance_m": 5.04 * i} for i in range(21)]  # 100.8 m
    a.ingest_samples(U, S, samples)
    assert a.extract_intervals(U, S, 100)["intervals"][0]["matches_rep_distance"] is True


def test_walking_recovery_merges_by_default_with_hint(a):
    a.ingest_samples(U, S, _walk_recovery_samples())
    r = a.extract_intervals(U, S, 100, requested_reps=4, requested_sets=1)
    assert len([i for i in r["intervals"] if i["kind"] == "work"]) == 1
    assert any("stationary_speed_mps" in w for w in r["warnings"])
    assert any("MISMATCH" in w for w in r["warnings"])


def test_walking_recovery_detected_with_higher_speed_threshold(a):
    a.ingest_samples(U, S, _walk_recovery_samples())
    r = a.extract_intervals(U, S, 100, requested_reps=4, requested_sets=1, stationary_speed_mps=2.0)
    work = [i for i in r["intervals"] if i["kind"] == "work"]
    assert len(work) == 4 and all(w["distance_m"] == 100 for w in work)
    assert [i["time_s"] for i in r["intervals"] if i["kind"] == "rest"] == [30] * 3
    assert not any("MISMATCH" in w for w in r["warnings"])


def test_agent_wrapper_exposes_rest_speed():
    from agents.data_analyst import get_interval_breakdown
    import inspect
    assert {"rest_speed_mps", "min_rest_s"} <= set(inspect.signature(get_interval_breakdown).parameters)


def test_interval_boundaries_flagged_measured_and_interpolated(a):
    samples, marks = interval_samples(reps_per_set=2, sets=1)
    a.ingest_samples(U, S, samples, marks)
    r = a.extract_intervals(U, S, 100)
    assert all(i["data_quality"] == "measured" for i in r["intervals"] if i["kind"] == "work")
    assert r["ui"]["columns"][-1] == "Boundaries"
    assert all(len(row) == len(r["ui"]["columns"]) for row in r["ui"]["rows"])
    a.ingest_samples(U, "i", samples, [{"type": "work", "start_t": 0.5, "end_t": 20.5}])
    r2 = a.extract_intervals(U, "i", 100)
    w = r2["intervals"][0]
    assert w["start_boundary"] == "interpolated" and w["end_boundary"] == "interpolated"
    assert any("interpolated" in x for x in r2["warnings"])
    assert r2["ui"]["rows"][0][-1] == "interpolated"


def test_overwrite_rejected_unless_requested(a):
    a.ingest_samples(U, S, steady())
    r = a.ingest_samples(U, S, steady(distance=800))
    assert r["status"] == "error" and "already exists" in r["summary"]
    assert a.describe_session_data(U, S)["info"]["total_distance_m"] == 400
    r = a.ingest_samples(U, S, steady(distance=800), overwrite=True)
    assert r["status"] == "success" and r["replaced"] is True and r["warnings"]
    assert a.describe_session_data(U, S)["info"]["total_distance_m"] == 800


def test_demo_does_not_overwrite_real_session(a):
    sid = "demo-2x4x100m"
    a.ingest_samples(U, sid, steady())
    assert a.load_demo_session(U, sid)["status"] == "error"
    assert a.describe_session_data(U, sid)["synthetic"] is False


def test_size_caps(a):
    from tools import analytics_tools as at
    big = [{"t_sec": float(i), "distance_m": float(i)} for i in range(at.MAX_SAMPLES + 1)]
    r = a.ingest_samples(U, S, big)
    assert r["status"] == "error" and "Too many samples" in r["summary"]
    marks = [{"type": "work", "start_t": i, "end_t": i + 0.5} for i in range(at.MAX_MARKERS + 1)]
    assert a.ingest_samples(U, S, steady(), marks)["status"] == "error"
    assert a.describe_session_data(U, S)["status"] == "error"


def test_partial_set_index_warns(a):
    samples, marks = interval_samples(reps_per_set=2, sets=1)
    del marks[1]["set_index"]
    a.ingest_samples(U, S, samples, marks)
    r = a.extract_intervals(U, S, 100)
    assert any("set_index" in w for w in r["warnings"])


def test_rep_index_mismatch_and_rest_markers_reported(a):
    samples, marks = interval_samples(reps_per_set=2, sets=1)
    marks[1]["rep_index"] = 5
    marks.append({"type": "rest", "start_t": 20, "end_t": 80})
    ing = a.ingest_samples(U, S, samples, marks)
    assert any("Rest markers" in w for w in ing["warnings"])
    r = a.extract_intervals(U, S, 100)
    assert any("rep_index 5" in w for w in r["warnings"])
    assert any("Rest markers are not used" in w for w in r["warnings"])


# ------------------------------------------------------- device-provided splits
def _dev_splits():
    return [{"start_m": i * 100, "end_m": (i + 1) * 100, "time_s": 25 + i, "avg_hr_bpm": 150 + i} for i in range(4)]


def _with_splits(splits=None):
    a = SessionDataAnalyzer()
    r = a.ingest_samples(U, S, steady(speed=4.0, distance=400), splits=_dev_splits() if splits is None else splits)
    assert r["status"] == "success"
    return a


def test_describe_reports_provided_splits():
    info = _with_splits().describe_session_data(U, S)["info"]["provided_splits"]
    assert info == {"present": True, "count": 4, "lengths_m": {"100": 4}}


def test_describe_reports_no_provided_splits():
    a = SessionDataAnalyzer()
    a.ingest_samples(U, S, steady())
    assert a.describe_session_data(U, S)["info"]["provided_splits"]["present"] is False


def test_provided_splits_used_instead_of_computed():
    r = _with_splits().split_by_distance(U, S, 100)
    assert r["source"] == "provided"
    # computed from the steady 4 m/s samples would be 25.0 for every split
    assert [s["time_s"] for s in r["segments"]] == [25, 26, 27, 28]
    assert r["segments"][2]["avg_hr_bpm"] == 152
    assert any("not recomputed" in w for w in r["warnings"])


def test_source_computed_ignores_provided_splits():
    r = _with_splits().split_by_distance(U, S, 100, source="computed")
    assert r["source"] == "computed"
    assert [s["time_s"] for s in r["segments"]] == [25.0] * 4


def test_falls_back_to_computed_when_length_does_not_match():
    r = _with_splits().split_by_distance(U, S, 200)
    assert r["source"] == "computed"
    assert any("Device splits exist" in w for w in r["warnings"])


def test_source_provided_without_splits_is_error():
    a = SessionDataAnalyzer()
    a.ingest_samples(U, S, steady())
    assert a.split_by_distance(U, S, 100, source="provided")["status"] == "error"


def test_provided_splits_respect_range_and_report_missing():
    r = _with_splits().split_by_distance(U, S, 100, start_m=100, end_m=400)
    assert [s["start_m"] for s in r["segments"]] == [100, 200, 300]
    r2 = _with_splits(_dev_splits()[:2]).split_by_distance(U, S, 100)
    assert len(r2["segments"]) == 2
    assert any("Only 2 of 4" in w for w in r2["warnings"])


@pytest.mark.parametrize("bad", [
    [{"start_m": 0, "end_m": 100}],
    [{"start_m": 100, "end_m": 100, "time_s": 20}],
    [{"start_m": 0, "end_m": 100, "time_s": 0}],
    [{"start_m": 0, "end_m": 100, "time_s": 20}, {"start_m": 50, "end_m": 150, "time_s": 20}],
])
def test_invalid_provided_splits_rejected(bad):
    a = SessionDataAnalyzer()
    assert a.ingest_samples(U, S, steady(), splits=bad)["status"] == "error"
    assert a.describe_session_data(U, S)["status"] == "error"


def test_agent_tool_passes_splits_and_source():
    from agents import data_analyst as da
    da.session_data_analyzer = SessionDataAnalyzer()
    try:
        da.import_session_samples(U, "x", steady(), splits=_dev_splits())
        assert da.get_distance_splits(U, "x")["source"] == "provided"
        assert da.get_distance_splits(U, "x", source="computed")["source"] == "computed"
        assert "provided" in da.DATA_ANALYST_INSTRUCTION
    finally:
        from tools.analytics_tools import session_data_analyzer as orig
        da.session_data_analyzer = orig
