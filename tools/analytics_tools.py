import math
import statistics
from typing import Dict, Any, List, Optional, Tuple

EPS = 1e-6
MAX_SAMPLES = 20000
MAX_MARKERS = 200
MAX_SPLITS = 2000
SPLIT_LENGTH_TOL_M = 0.5
VALID_MARKER_TYPES = ("work", "rest")


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _fmt_pace_km(seconds_per_km: float) -> str:
    total = int(round(seconds_per_km))
    return f"{total // 60}:{total % 60:02d}"


def _escape_cell(value: Any) -> str:
    """Escapes a value for a GitHub markdown table cell."""
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def render_markdown_table(columns: List[str], rows: List[List[Any]]) -> str:
    """Builds a GitHub markdown table. Pipe characters and newlines in cells are escaped."""
    header = "| " + " | ".join(_escape_cell(c) for c in columns) + " |"
    divider = "| " + " | ".join("---" for _ in columns) + " |"
    body = ["| " + " | ".join(_escape_cell(c) for c in row) + " |" for row in rows]
    return "\n".join([header, divider] + body)


def derive_segment_stats(segments: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Derived stats computed only from the given segment rows (each needs 'index' and 'time_s').
    Returns an empty dict when there are no segments; fade and consistency need at least 2.
    """
    if not segments:
        return {}
    times = [s["time_s"] for s in segments]
    best = min(segments, key=lambda s: s["time_s"])
    worst = max(segments, key=lambda s: s["time_s"])
    stats: Dict[str, Any] = {
        "count": len(segments),
        "best": {"index": best["index"], "time_s": best["time_s"]},
        "worst": {"index": worst["index"], "time_s": worst["time_s"]},
        "average_time_s": round(sum(times) / len(times), 2),
    }
    if len(segments) >= 2:
        stats["fade_pct_first_vs_last"] = round((times[-1] - times[0]) / times[0] * 100, 2)
        mean = sum(times) / len(times)
        stats["consistency_cv_pct"] = round(statistics.pstdev(times) / mean * 100, 2)
    return stats


def build_result(
    status: str,
    summary: str,
    title: str,
    columns: List[str],
    rows: List[List[Any]],
    footer: str = "",
    data_quality: Optional[Dict[str, Any]] = None,
    warnings: Optional[List[str]] = None,
    **extra: Any,
) -> Dict[str, Any]:
    """Standard rich-UI envelope returned by every analysis."""
    result = {
        "status": status,
        "summary": summary,
        "ui": {"type": "table", "title": title, "columns": columns, "rows": rows, "footer": footer},
        "markdown_table": render_markdown_table(columns, rows),
        "data_quality": data_quality or {},
        "warnings": warnings or [],
    }
    result.update(extra)
    return result


def _error(message: str) -> Dict[str, Any]:
    return build_result(
        "error", message, "Error", ["Error"], [[message]],
        warnings=[message], error=message,
    )


class SessionDataAnalyzer:
    """
    Dissects raw time-series session data (cumulative distance vs time) into exact
    distance splits and interval structures. Never estimates missing data: anything
    not covered by samples is reported as not covered, and interpolation is flagged.

    LIMITATION: sessions are held in process memory only. They are lost on restart and are not shared
    between instances (e.g. several Cloud Run instances). Data enters only through ingest_samples; there is
    no link to the stored workout history.
    """

    def __init__(self):
        self._sessions: Dict[str, Dict[str, Dict[str, Any]]] = {}

    # ------------------------------------------------------------------ ingest
    def ingest_samples(
        self,
        user_id: str,
        session_id: str,
        samples: List[Dict[str, Any]],
        markers: Optional[List[Dict[str, Any]]] = None,
        activity: str = "run",
        synthetic: bool = False,
        overwrite: bool = False,
        splits: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        Validates and stores raw samples (and optional device-recorded splits/laps). Invalid input is rejected, never silently fixed.
        An existing session_id is not replaced unless overwrite=True. Size is capped
        (MAX_SAMPLES samples, MAX_MARKERS markers).
        """
        if not isinstance(samples, list) or len(samples) < 2:
            return _error("At least 2 samples are required.")
        if len(samples) > MAX_SAMPLES:
            return _error(f"Too many samples ({len(samples)}); the limit is {MAX_SAMPLES}. Nothing was stored.")
        if markers and (not isinstance(markers, list) or len(markers) > MAX_MARKERS):
            return _error(f"Markers must be a list of at most {MAX_MARKERS}. Nothing was stored.")
        if self._get(user_id, session_id) and not overwrite:
            return _error(f"Session '{session_id}' already exists and was not replaced. Use a new session_id or pass overwrite=True.")
        clean: List[Dict[str, Any]] = []
        prev_t = prev_d = None
        for i, s in enumerate(samples):
            if not isinstance(s, dict):
                return _error(f"Sample {i} is not an object.")
            t, d = s.get("t_sec"), s.get("distance_m")
            if not _is_num(t) or not _is_num(d):
                return _error(f"Sample {i} needs numeric t_sec and distance_m.")
            if t < 0 or d < 0:
                return _error(f"Sample {i} has a negative t_sec or distance_m.")
            if prev_t is not None and t <= prev_t:
                return _error(f"Sample {i}: t_sec must be strictly increasing ({t} after {prev_t}).")
            if prev_d is not None and d < prev_d:
                return _error(f"Sample {i}: distance_m must not decrease ({d} after {prev_d}).")
            row: Dict[str, Any] = {"t_sec": float(t), "distance_m": float(d)}
            for channel in ("hr_bpm", "cadence", "power_w"):
                v = s.get(channel)
                if v is None:
                    continue
                if not _is_num(v) or v < 0:
                    return _error(f"Sample {i}: {channel} must be a non-negative number.")
                row[channel] = float(v)
            clean.append(row)
            prev_t, prev_d = t, d

        clean_markers: List[Dict[str, Any]] = []
        if markers:
            last_end = None
            ordered = sorted(markers, key=lambda m: m.get("start_t", 0) if isinstance(m, dict) else 0)
            for i, m in enumerate(ordered):
                if not isinstance(m, dict) or m.get("type") not in VALID_MARKER_TYPES:
                    return _error(f"Marker {i}: type must be one of {list(VALID_MARKER_TYPES)}.")
                st, en = m.get("start_t"), m.get("end_t")
                if not _is_num(st) or not _is_num(en) or en <= st:
                    return _error(f"Marker {i}: needs numeric start_t < end_t.")
                if st < clean[0]["t_sec"] - EPS or en > clean[-1]["t_sec"] + EPS:
                    return _error(f"Marker {i}: [{st}, {en}] is outside the sample time range.")
                if last_end is not None and st < last_end - EPS:
                    return _error(f"Marker {i}: overlaps the previous marker.")
                last_end = en
                cm = {"type": m["type"], "start_t": float(st), "end_t": float(en)}
                for key in ("set_index", "rep_index"):
                    if m.get(key) is not None:
                        if not isinstance(m[key], int) or isinstance(m[key], bool) or m[key] < 1:
                            return _error(f"Marker {i}: {key} must be a positive integer.")
                        cm[key] = m[key]
                clean_markers.append(cm)

        clean_splits, split_err = self._validate_splits(splits)
        if split_err:
            return _error(split_err)

        ingest_warnings: List[str] = []
        if any(m["type"] == "rest" for m in clean_markers):
            ingest_warnings.append("Rest markers are stored but not used: rests are computed as the gaps between work markers.")
        replaced = self._get(user_id, session_id) is not None
        if replaced:
            ingest_warnings.append(f"Existing session '{session_id}' was replaced.")
        self._sessions.setdefault(user_id, {})[session_id] = {
            "samples": clean, "markers": clean_markers, "activity": activity, "synthetic": bool(synthetic),
            "provided_splits": clean_splits,
        }
        return {
            "status": "success",
            "replaced": replaced,
            "warnings": ingest_warnings,
            "session_id": session_id,
            "sample_count": len(clean),
            "marker_count": len(clean_markers),
            "provided_split_count": len(clean_splits),
            "synthetic": bool(synthetic),
        }

    @staticmethod
    def _validate_splits(splits: Optional[List[Dict[str, Any]]]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Validates device splits [{start_m, end_m, time_s, avg_hr_bpm?}]. Returns (clean, error)."""
        if not splits:
            return [], None
        if not isinstance(splits, list) or len(splits) > MAX_SPLITS:
            return [], f"Splits must be a list of at most {MAX_SPLITS}. Nothing was stored."
        clean: List[Dict[str, Any]] = []
        prev_end = None
        for i, sp in enumerate(sorted((x for x in splits if isinstance(x, dict)), key=lambda x: x.get("start_m", 0) if _is_num(x.get("start_m")) else 0)):
            a, b, t = sp.get("start_m"), sp.get("end_m"), sp.get("time_s")
            if not (_is_num(a) and _is_num(b) and _is_num(t)) or a < 0 or b <= a or t <= 0:
                return [], f"Split {i}: needs numeric start_m >= 0, end_m > start_m and time_s > 0."
            if prev_end is not None and a < prev_end - EPS:
                return [], f"Split {i}: overlaps the previous split."
            row: Dict[str, Any] = {"start_m": float(a), "end_m": float(b), "time_s": float(t)}
            hr = sp.get("avg_hr_bpm")
            if hr is not None:
                if not _is_num(hr) or hr < 0:
                    return [], f"Split {i}: avg_hr_bpm must be a non-negative number."
                row["avg_hr_bpm"] = float(hr)
            clean.append(row)
            prev_end = b
        if len(clean) != len(splits):
            return [], "Every split must be an object."
        return clean, None

    def _get(self, user_id: str, session_id: str) -> Optional[Dict[str, Any]]:
        return self._sessions.get(user_id, {}).get(session_id)

    def _no_session(self, session_id: str) -> Dict[str, Any]:
        return _error(f"No data found for session '{session_id}'. Ask the athlete to provide samples; nothing was estimated.")

    @staticmethod
    def _synthetic_warning(session: Dict[str, Any], warnings: List[str]) -> None:
        if session["synthetic"]:
            warnings.insert(0, "SYNTHETIC DEMO DATA: not a real athlete session.")

    # --------------------------------------------------------------- describe
    def describe_session_data(self, user_id: str, session_id: str) -> Dict[str, Any]:
        """Summarises what data exists so answers can be checked against it."""
        session = self._get(user_id, session_id)
        if not session:
            return self._no_session(session_id)
        samples = session["samples"]
        dts = [b["t_sec"] - a["t_sec"] for a, b in zip(samples, samples[1:])]
        channels = [c for c in ("hr_bpm", "cadence", "power_w") if any(c in s for s in samples)]
        partial = [c for c in channels if not all(c in s for s in samples)]
        markers = session["markers"]
        warnings: List[str] = []
        self._synthetic_warning(session, warnings)
        if partial:
            warnings.append(f"Channels with gaps (not present in every sample): {partial}.")
        info = {
            "sample_count": len(samples),
            "duration_s": round(samples[-1]["t_sec"] - samples[0]["t_sec"], 3),
            "total_distance_m": round(samples[-1]["distance_m"] - samples[0]["distance_m"], 3),
            "first_distance_m": samples[0]["distance_m"],
            "last_distance_m": samples[-1]["distance_m"],
            "sampling_interval_s": {
                "min": round(min(dts), 3), "max": round(max(dts), 3), "mean": round(sum(dts) / len(dts), 3),
            },
            "channels": ["t_sec", "distance_m"] + channels,
            "markers_present": bool(markers),
            "marker_counts": {k: sum(1 for m in markers if m["type"] == k) for k in VALID_MARKER_TYPES},
            "activity": session["activity"],
            "synthetic": session["synthetic"],
            "provided_splits": self._provided_split_info(session),
        }
        rows = [
            ["Samples", info["sample_count"]],
            ["Duration (s)", info["duration_s"]],
            ["Distance (m)", f'{info["first_distance_m"]} to {info["last_distance_m"]}'],
            ["Sampling interval (s)", f'min {info["sampling_interval_s"]["min"]} / mean {info["sampling_interval_s"]["mean"]} / max {info["sampling_interval_s"]["max"]}'],
            ["Channels", ", ".join(info["channels"])],
            ["Markers", f'work {info["marker_counts"]["work"]}, rest {info["marker_counts"]["rest"]}'],
            ["Device splits", self._provided_split_text(info["provided_splits"])],
        ]
        return build_result(
            "success",
            f'{info["sample_count"]} samples, {info["duration_s"]} s, {info["total_distance_m"]} m.',
            f"Session data: {session_id}", ["Field", "Value"], rows,
            footer="SYNTHETIC DEMO DATA" if session["synthetic"] else "",
            data_quality=info, warnings=warnings, synthetic=session["synthetic"], info=info,
        )

    @staticmethod
    def _provided_split_info(session: Dict[str, Any]) -> Dict[str, Any]:
        sp = session.get("provided_splits") or []
        lengths: Dict[str, int] = {}
        for x in sp:
            key = str(round(x["end_m"] - x["start_m"], 1)).rstrip("0").rstrip(".")
            lengths[key] = lengths.get(key, 0) + 1
        return {"present": bool(sp), "count": len(sp), "lengths_m": lengths}

    @staticmethod
    def _provided_split_text(info: Dict[str, Any]) -> str:
        if not info["present"]:
            return "none (splits will be computed from samples)"
        return f'{info["count"]} provided (' + ", ".join(f"{n} x {l} m" for l, n in info["lengths_m"].items()) + ")"

    # --------------------------------------------------------- interpolation
    @staticmethod
    def _time_at_distance(samples: List[Dict[str, Any]], d: float, leaving: bool) -> Optional[Tuple[float, bool, float]]:
        """
        Time at cumulative distance d. Returns (time, measured, bracket_gap_m) or None if d is outside the data.
        With a stationary pause at d, leaving=False gives the arrival time and leaving=True the departure time.
        """
        if d < samples[0]["distance_m"] - EPS or d > samples[-1]["distance_m"] + EPS:
            return None
        exact = [s for s in samples if abs(s["distance_m"] - d) <= EPS]
        if exact:
            s = exact[-1] if leaving else exact[0]
            return s["t_sec"], True, 0.0
        for a, b in zip(samples, samples[1:]):
            if a["distance_m"] < d < b["distance_m"]:
                frac = (d - a["distance_m"]) / (b["distance_m"] - a["distance_m"])
                return a["t_sec"] + frac * (b["t_sec"] - a["t_sec"]), False, b["distance_m"] - a["distance_m"]
        return None

    @staticmethod
    def _distance_at_time_q(samples: List[Dict[str, Any]], t: float) -> Optional[Tuple[float, bool]]:
        """Distance at time t and whether t coincides with a sample (measured) or was interpolated."""
        if t < samples[0]["t_sec"] - EPS or t > samples[-1]["t_sec"] + EPS:
            return None
        for s in samples:
            if abs(s["t_sec"] - t) <= EPS:
                return s["distance_m"], True
        for a, b in zip(samples, samples[1:]):
            if a["t_sec"] < t < b["t_sec"]:
                frac = (t - a["t_sec"]) / (b["t_sec"] - a["t_sec"])
                return a["distance_m"] + frac * (b["distance_m"] - a["distance_m"]), False
        return None

    @staticmethod
    def _distance_at_time(samples: List[Dict[str, Any]], t: float) -> Optional[float]:
        r = SessionDataAnalyzer._distance_at_time_q(samples, t)
        return None if r is None else r[0]

    @staticmethod
    def _avg_channel(samples: List[Dict[str, Any]], channel: str, t0: float, t1: float) -> Optional[float]:
        """Time weighted (trapezoid) average. None unless every sample it depends on has the channel."""
        if t1 <= t0:
            return None

        def value_at(t: float) -> Optional[float]:
            for a, b in zip(samples, samples[1:]):
                if a["t_sec"] - EPS <= t <= b["t_sec"] + EPS:
                    if channel not in a or channel not in b:
                        return None
                    frac = min(max((t - a["t_sec"]) / (b["t_sec"] - a["t_sec"]), 0.0), 1.0)
                    return a[channel] + frac * (b[channel] - a[channel])
            return None

        pts: List[Tuple[float, Optional[float]]] = [(t0, value_at(t0))]
        pts.extend((s["t_sec"], s.get(channel)) for s in samples if t0 < s["t_sec"] < t1)
        pts.append((t1, value_at(t1)))
        if any(v is None for _, v in pts):
            return None
        area = sum((p2[0] - p1[0]) * (p1[1] + p2[1]) / 2 for p1, p2 in zip(pts, pts[1:]))
        return area / (t1 - t0)

    @staticmethod
    def _stationary_seconds(samples: List[Dict[str, Any]], t0: float, t1: float, speed_threshold: float) -> float:
        total = 0.0
        for a, b in zip(samples, samples[1:]):
            lo, hi = max(a["t_sec"], t0), min(b["t_sec"], t1)
            if hi <= lo:
                continue
            if (b["distance_m"] - a["distance_m"]) / (b["t_sec"] - a["t_sec"]) < speed_threshold:
                total += hi - lo
        return total

    # ----------------------------------------------------------------- splits
    def split_by_distance(
        self,
        user_id: str,
        session_id: str,
        segment_m: float = 100,
        start_m: float = 0,
        end_m: Optional[float] = None,
        stationary_speed_mps: float = 0.5,
        source: str = "auto",
    ) -> Dict[str, Any]:
        """
        Non-overlapping contiguous segments of exactly segment_m. Uncovered distance is reported, not estimated.
        source='auto' uses device-provided splits when the session has them at this segment length,
        otherwise computes from samples. 'provided' never computes; 'computed' ignores provided splits.
        """
        session = self._get(user_id, session_id)
        if not session:
            return self._no_session(session_id)
        if not _is_num(segment_m) or segment_m <= 0:
            return _error("segment_m must be a positive number.")
        if not _is_num(start_m) or start_m < 0 or (end_m is not None and (not _is_num(end_m) or end_m <= start_m)):
            return _error("start_m must be >= 0 and end_m must be greater than start_m.")

        if source not in ("auto", "provided", "computed"):
            return _error("source must be 'auto', 'provided' or 'computed'.")

        samples = session["samples"]
        data_end = samples[-1]["distance_m"]
        target_end = data_end if end_m is None else float(end_m)
        provided_note: Optional[str] = None
        if source != "computed":
            info = self._provided_split_info(session)
            if info["present"]:
                matching = [x for x in session["provided_splits"]
                            if abs((x["end_m"] - x["start_m"]) - segment_m) <= SPLIT_LENGTH_TOL_M
                            and x["start_m"] >= start_m - EPS and x["end_m"] <= target_end + EPS]
                if matching:
                    return self._provided_split_result(session, session_id, matching, segment_m, start_m, target_end)
                provided_note = (f"Device splits exist ({self._provided_split_text(info)}) but none are {segment_m} m "
                                 f"within the requested range; splits were computed from samples instead.")
            elif source == "provided":
                provided_note = "This session has no device-provided splits."
            if source == "provided":
                return _error(provided_note or "No matching device-provided splits.")
        n_requested = int(math.floor((target_end - start_m) / segment_m + EPS))
        has_hr = any("hr_bpm" in s for s in samples)
        warnings: List[str] = []
        self._synthetic_warning(session, warnings)
        if provided_note:
            warnings.append(provided_note)

        segments: List[Dict[str, Any]] = []
        not_covered: List[Dict[str, Any]] = []
        covered_until = start_m
        for k in range(n_requested):
            b0, b1 = start_m + k * segment_m, start_m + (k + 1) * segment_m
            r0 = self._time_at_distance(samples, b0, leaving=True)
            r1 = self._time_at_distance(samples, b1, leaving=False)
            if r0 is None or r1 is None:
                not_covered.append({"start_m": b0, "end_m": b1, "reason": "data does not fully cover this segment"})
                continue
            (t0, m0, g0), (t1, m1, g1) = r0, r1
            dur = t1 - t0
            if dur <= 0:
                not_covered.append({"start_m": b0, "end_m": b1, "reason": "zero elapsed time between boundaries"})
                continue
            covered_until = b1
            hr = self._avg_channel(samples, "hr_bpm", t0, t1) if has_hr else None
            paused = self._stationary_seconds(samples, t0, t1, stationary_speed_mps)
            seg_warn = []
            if paused > 0:
                seg_warn.append(f"{round(paused, 2)} s of near-stationary time inside this segment")
            segments.append({
                "index": len(segments) + 1,
                "start_m": b0, "end_m": b1,
                "t_start_s": round(t0, 3), "t_end_s": round(t1, 3),
                "time_s": round(dur, 3),
                "pace_s_per_100m": round(dur / segment_m * 100, 3),
                "pace_s_per_km": round(dur / segment_m * 1000, 2),
                "speed_mps": round(segment_m / dur, 3),
                "avg_hr_bpm": None if hr is None else round(hr, 1),
                "start_boundary": "measured" if m0 else "interpolated",
                "end_boundary": "measured" if m1 else "interpolated",
                "max_gap_m": round(max(g0, g1), 3),
                "data_quality": "measured" if (m0 and m1) else "interpolated",
                "stationary_s": round(paused, 3),
                "notes": seg_warn,
            })
        tail_start = start_m + n_requested * segment_m
        if target_end - tail_start > EPS:
            not_covered.append({
                "start_m": tail_start, "end_m": target_end,
                "reason": f"remaining {round(target_end - tail_start, 3)} m is shorter than one {segment_m} m segment",
            })
        if end_m is not None and end_m > data_end + EPS:
            warnings.append(f"Requested end {end_m} m is beyond the recorded {data_end} m.")
        if not_covered:
            warnings.append(f"{len(not_covered)} range(s) not covered by data and excluded: " +
                            ", ".join(f'{c["start_m"]}-{c["end_m"]} m' for c in not_covered))
        interp = sum(1 for s in segments if s["data_quality"] == "interpolated")
        if interp:
            warnings.append(f"{interp} of {len(segments)} segment(s) have boundary times interpolated between samples (max gap {max(s['max_gap_m'] for s in segments)} m).")
        if any(s["stationary_s"] > 0 for s in segments):
            warnings.append("Some segments contain near-stationary time (rest inside a segment); check stationary_s.")
        if not has_hr:
            warnings.append("No heart rate data in this session; HR is not shown.")

        columns = ["#", "From (m)", "To (m)", "Time (s)", "Pace (s/100m)", "Pace (/km)", "Speed (m/s)", "Avg HR", "Boundaries"]
        rows = [[
            s["index"], s["start_m"], s["end_m"], s["time_s"], s["pace_s_per_100m"],
            _fmt_pace_km(s["pace_s_per_km"]), s["speed_mps"],
            "n/a" if s["avg_hr_bpm"] is None else s["avg_hr_bpm"], s["data_quality"],
        ] for s in segments]
        stats = derive_segment_stats(segments)
        footer = ""
        if stats:
            footer = f'Best #{stats["best"]["index"]} ({stats["best"]["time_s"]} s), worst #{stats["worst"]["index"]} ({stats["worst"]["time_s"]} s), average {stats["average_time_s"]} s'
            if "fade_pct_first_vs_last" in stats:
                footer += f', fade first vs last {stats["fade_pct_first_vs_last"]}%, consistency CV {stats["consistency_cv_pct"]}%'
        if session["synthetic"]:
            footer = ("SYNTHETIC DEMO DATA. " + footer).strip()
        summary = f"{len(segments)} segment(s) of {segment_m} m; {len(not_covered)} range(s) not covered."
        return build_result(
            "success" if segments else "no_data", summary,
            f"{segment_m} m splits: {session_id}", columns, rows, footer,
            data_quality={"segments": len(segments), "interpolated_segments": interp,
                          "covered_until_m": covered_until, "has_hr": has_hr, "source": "computed"},
            source="computed",
            warnings=warnings, synthetic=session["synthetic"],
            segments=segments, not_covered=not_covered, stats=stats,
        )

    def _provided_split_result(
        self, session: Dict[str, Any], session_id: str, matching: List[Dict[str, Any]],
        segment_m: float, start_m: float, target_end: float,
    ) -> Dict[str, Any]:
        """Builds the split table from device-recorded splits as given; nothing is recomputed."""
        warnings: List[str] = []
        self._synthetic_warning(session, warnings)
        segments: List[Dict[str, Any]] = []
        for x in matching:
            length = x["end_m"] - x["start_m"]
            dur = x["time_s"]
            segments.append({
                "index": len(segments) + 1, "start_m": x["start_m"], "end_m": x["end_m"],
                "length_m": length, "time_s": round(dur, 3),
                "pace_s_per_100m": round(dur / length * 100, 3),
                "pace_s_per_km": round(dur / length * 1000, 2),
                "speed_mps": round(length / dur, 3),
                "avg_hr_bpm": x.get("avg_hr_bpm"),
                "start_boundary": "provided", "end_boundary": "provided", "data_quality": "provided",
                "notes": [],
            })
        warnings.append("Using device-provided splits as recorded; they were not recomputed from samples.")
        expected = int(math.floor((target_end - start_m) / segment_m + EPS))
        if len(segments) < expected:
            warnings.append(f"Only {len(segments)} of {expected} expected {segment_m} m segment(s) were provided by the device; the rest are not covered and were not computed.")
        if any(abs(s["length_m"] - segment_m) > EPS for s in segments):
            warnings.append(f"Some provided splits differ slightly from {segment_m} m (within {SPLIT_LENGTH_TOL_M} m); the actual length is in the segment data.")
        if any(a["end_m"] < b["start_m"] - EPS for a, b in zip(segments, segments[1:])):
            warnings.append("Provided splits are not contiguous: there are gaps between some of them.")
        if any(s["avg_hr_bpm"] is None for s in segments):
            warnings.append("Some provided splits have no heart rate; HR is shown as n/a.")
        columns = ["#", "From (m)", "To (m)", "Time (s)", "Pace (s/100m)", "Pace (/km)", "Speed (m/s)", "Avg HR", "Source"]
        rows = [[
            s["index"], s["start_m"], s["end_m"], s["time_s"], s["pace_s_per_100m"],
            _fmt_pace_km(s["pace_s_per_km"]), s["speed_mps"],
            "n/a" if s["avg_hr_bpm"] is None else s["avg_hr_bpm"], "provided",
        ] for s in segments]
        stats = derive_segment_stats(segments)
        footer = f'Best #{stats["best"]["index"]} ({stats["best"]["time_s"]} s), worst #{stats["worst"]["index"]} ({stats["worst"]["time_s"]} s), average {stats["average_time_s"]} s'
        if "fade_pct_first_vs_last" in stats:
            footer += f', fade first vs last {stats["fade_pct_first_vs_last"]}%, consistency CV {stats["consistency_cv_pct"]}%'
        if session["synthetic"]:
            footer = ("SYNTHETIC DEMO DATA. " + footer).strip()
        return build_result(
            "success", f"{len(segments)} device-provided split(s) of about {segment_m} m.",
            f"{segment_m} m splits (device-provided): {session_id}", columns, rows, footer,
            data_quality={"segments": len(segments), "source": "provided"},
            warnings=warnings, synthetic=session["synthetic"], segments=segments, not_covered=[],
            stats=stats, source="provided",
        )

    # -------------------------------------------------------------- intervals
    def extract_intervals(
        self,
        user_id: str,
        session_id: str,
        rep_distance_m: float = 100,
        requested_reps: Optional[int] = None,
        requested_sets: Optional[int] = None,
        stationary_speed_mps: float = 0.5,
        min_rest_s: float = 3.0,
        set_rest_min_s: float = 120.0,
        distance_tolerance_m: float = 1.0,
    ) -> Dict[str, Any]:
        """
        Work/rest structure in chronological order. Uses explicit markers when present, otherwise detects
        rests as spans with speed < stationary_speed_mps lasting >= min_rest_s. Rests of at least
        set_rest_min_s are treated as between-set rests (only when markers carry no set_index).
        A rep counts as rep_distance_m only within +/- distance_tolerance_m (default 1 m); anything else is warned.
        For a walking or jogging recovery, set stationary_speed_mps above the recovery speed and below rep speed.
        requested_reps is reps per set (e.g. 4 for 2x4x100m); requested_sets defaults to 1 when only reps are given.
        """
        session = self._get(user_id, session_id)
        if not session:
            return self._no_session(session_id)
        if not _is_num(rep_distance_m) or rep_distance_m <= 0:
            return _error("rep_distance_m must be a positive number.")
        samples = session["samples"]
        warnings: List[str] = []
        self._synthetic_warning(session, warnings)

        if session["markers"]:
            source = "markers"
            works = [(m["start_t"], m["end_t"], m.get("set_index"), m.get("rep_index"))
                     for m in session["markers"] if m["type"] == "work"]
            if any(m["type"] == "rest" for m in session["markers"]):
                warnings.append("Rest markers are not used: rests are computed as the gaps between work markers.")
        else:
            source = "auto-detected"
            works = [(a, b, None, None) for a, b in self._detect_work_spans(samples, stationary_speed_mps, min_rest_s)]
            warnings.append(
                f"No markers: rests auto-detected (speed < {stationary_speed_mps} m/s for >= {min_rest_s} s); "
                f"rests >= {set_rest_min_s} s are treated as between-set rests."
            )
        if not works:
            return build_result(
                "no_data", "No work intervals found.", f"Intervals: {session_id}",
                ["Result"], [["No work intervals found in the data."]], warnings=warnings + ["No work intervals found."],
                synthetic=session["synthetic"], intervals=[],
            )

        # group into sets
        explicit_sets = all(w[2] is not None for w in works)
        if not explicit_sets and any(w[2] is not None for w in works):
            warnings.append("Only some work markers carry set_index, so it was ignored and sets were grouped by rest length "
                            f"(rests >= {set_rest_min_s} s start a new set). Give every marker a set_index to control sets.")
        set_ids: List[int] = []
        cur = 1
        for i, w in enumerate(works):
            if explicit_sets:
                set_ids.append(w[2])
            else:
                if i > 0 and works[i][0] - works[i - 1][1] >= set_rest_min_s - EPS:
                    cur += 1
                set_ids.append(cur)

        rows_data: List[Dict[str, Any]] = []
        rep_in_set: Dict[int, int] = {}
        reps_per_set: Dict[int, int] = {}
        for i, ((t0, t1, _, marker_rep), set_id) in enumerate(zip(works, set_ids)):
            q0, q1 = self._distance_at_time_q(samples, t0), self._distance_at_time_q(samples, t1)
            if q0 is None or q1 is None:
                return _error(f"Work interval {t0}-{t1} s is outside the sample range.")
            (d0, m0), (d1, m1) = q0, q1
            rep = rep_in_set.get(set_id, 0) + 1
            rep_in_set[set_id] = rep
            if marker_rep is not None and marker_rep != rep:
                warnings.append(f"Set {set_id}: marker rep_index {marker_rep} differs from chronological rep {rep}; chronological order is shown.")
            reps_per_set[set_id] = rep
            dist, dur = d1 - d0, t1 - t0
            pace = dur / dist * 100 if dist > 0 else None
            work_row = {
                "kind": "work", "set": set_id, "rep": rep, "start_t": round(t0, 3), "end_t": round(t1, 3),
                "distance_m": round(dist, 2), "time_s": round(dur, 3),
                "pace_s_per_100m": None if pace is None else round(pace, 2),
                "matches_rep_distance": abs(dist - rep_distance_m) <= distance_tolerance_m + EPS,
                "start_boundary": "measured" if m0 else "interpolated",
                "end_boundary": "measured" if m1 else "interpolated",
                "data_quality": "measured" if (m0 and m1) else "interpolated",
            }
            rows_data.append(work_row)
            if not work_row["matches_rep_distance"]:
                warnings.append(f"Set {set_id} rep {rep}: covered {work_row['distance_m']} m, not {rep_distance_m} m "
                                f"(tolerance {distance_tolerance_m} m). It is not a {rep_distance_m:g} m rep.")
            if i + 1 < len(works):
                rest_s = works[i + 1][0] - t1
                if rest_s > EPS:
                    between_sets = set_ids[i + 1] != set_id
                    rows_data.append({
                        "kind": "set_rest" if between_sets else "rest", "set": set_id, "rep": rep,
                        "start_t": round(t1, 3), "end_t": round(works[i + 1][0], 3), "time_s": round(rest_s, 3),
                    })

        work_rows = [r for r in rows_data if r["kind"] == "work"]
        n_sets = len(reps_per_set)
        detected_reps = sorted(reps_per_set.values())
        if requested_reps is not None or requested_sets is not None:
            exp_sets = requested_sets if requested_sets is not None else 1
            if requested_reps is None:
                mismatch = n_sets != exp_sets
                expected_txt = f"{exp_sets} set(s)"
            else:
                mismatch = n_sets != exp_sets or any(c != requested_reps for c in reps_per_set.values())
                expected_txt = f"{exp_sets}x{requested_reps}x{rep_distance_m:g}m"
            if mismatch:
                found_txt = f"{n_sets} set(s) with reps per set {[reps_per_set[k] for k in sorted(reps_per_set)]}"
                warnings.append(f"MISMATCH: requested {expected_txt} but found {found_txt}. Showing what was found.")

        interp_reps = sum(1 for r in work_rows if r["data_quality"] == "interpolated")
        if interp_reps:
            warnings.append(f"{interp_reps} of {len(work_rows)} work rep(s) have start/end distance interpolated between samples.")
        if source == "auto-detected" and any(not r["matches_rep_distance"] for r in work_rows):
            warnings.append("Auto-detected reps do not match the rep distance. If the recovery is walking or jogging, "
                            "raise stationary_speed_mps above the recovery speed (and below rep speed), or provide work markers.")

        columns = ["Set", "Rep", "Type", "Distance (m)", "Time (s)", "Pace (s/100m)", "Clock (s)", "Boundaries"]
        label = {"work": "Work", "rest": "Rest", "set_rest": "Set rest"}
        rows: List[List[Any]] = []
        for r in rows_data:
            if r["kind"] == "work":
                rows.append([r["set"], r["rep"], "Work", r["distance_m"], r["time_s"],
                             "n/a" if r["pace_s_per_100m"] is None else r["pace_s_per_100m"],
                             f'{r["start_t"]}-{r["end_t"]}', r["data_quality"]])
            else:
                rows.append([r["set"], "-", label[r["kind"]], "-", r["time_s"], "-", f'{r["start_t"]}-{r["end_t"]}', "-"])

        set_totals = []
        for sid in sorted(reps_per_set):
            ws = [r for r in work_rows if r["set"] == sid]
            set_totals.append({
                "set": sid, "reps": len(ws),
                "work_distance_m": round(sum(r["distance_m"] for r in ws), 2),
                "work_time_s": round(sum(r["time_s"] for r in ws), 3),
            })
        footer = "; ".join(f'Set {t["set"]}: {t["reps"]} reps, {t["work_distance_m"]} m, {t["work_time_s"]} s work' for t in set_totals)
        if session["synthetic"]:
            footer = "SYNTHETIC DEMO DATA. " + footer
        stats = derive_segment_stats([
            {"index": f'{r["set"]}.{r["rep"]}', "time_s": r["time_s"]} for r in work_rows
        ])
        summary = f"{len(work_rows)} work rep(s) in {n_sets} set(s) (reps per set: {[reps_per_set[k] for k in sorted(reps_per_set)]}), source: {source}."
        return build_result(
            "success", summary, f"Intervals: {session_id}", columns, rows, footer,
            data_quality={"source": source, "work_reps": len(work_rows), "sets": n_sets,
                          "reps_per_set": {str(k): v for k, v in reps_per_set.items()}},
            warnings=warnings, synthetic=session["synthetic"],
            intervals=rows_data, set_totals=set_totals, stats=stats,
        )

    @staticmethod
    def _detect_work_spans(samples: List[Dict[str, Any]], speed_threshold: float, min_rest_s: float) -> List[Tuple[float, float]]:
        # stationary runs from consecutive low-speed sample pairs
        rests: List[List[float]] = []
        for a, b in zip(samples, samples[1:]):
            slow = (b["distance_m"] - a["distance_m"]) / (b["t_sec"] - a["t_sec"]) < speed_threshold
            if slow:
                if rests and abs(rests[-1][1] - a["t_sec"]) <= EPS:
                    rests[-1][1] = b["t_sec"]
                else:
                    rests.append([a["t_sec"], b["t_sec"]])
        rests = [r for r in rests if r[1] - r[0] >= min_rest_s - EPS]
        works: List[Tuple[float, float]] = []
        cursor = samples[0]["t_sec"]
        for r0, r1 in rests:
            if r0 - cursor > EPS:
                works.append((cursor, r0))
            cursor = r1
        if samples[-1]["t_sec"] - cursor > EPS:
            works.append((cursor, samples[-1]["t_sec"]))
        # drop spans that cover no distance
        return [(a, b) for a, b in works
                if (SessionDataAnalyzer._distance_at_time(samples, b) or 0) - (SessionDataAnalyzer._distance_at_time(samples, a) or 0) > EPS]

    # ------------------------------------------------------------------- demo
    def load_demo_session(self, user_id: str, session_id: str = "demo-2x4x100m", overwrite: bool = False) -> Dict[str, Any]:
        """
        Loads a deterministic SYNTHETIC 2x4x100m session (1 Hz, no markers): 60 s rest between reps,
        180 s between sets. Always flagged synthetic. Only for explicit demo requests.
        """
        rep_times = [[16, 16, 17, 18], [17, 17, 18, 19]]
        samples: List[Dict[str, Any]] = []
        t, dist = 0, 0.0

        def add(hr: float) -> None:
            samples.append({"t_sec": float(t), "distance_m": dist, "hr_bpm": hr})

        add(100)
        for si, reps in enumerate(rep_times):
            for ri, dur in enumerate(reps):
                speed = 100 / dur
                for k in range(dur):
                    t += 1
                    dist += speed
                    add(140 + 4 * (si * 4 + ri) + k * 0.5)
                last_rep = ri == len(reps) - 1
                if si == len(rep_times) - 1 and last_rep:
                    break
                rest = 180 if last_rep else 60
                for _ in range(rest):
                    t += 1
                    add(max(110, 165 - _ * 0.3))
        for s in samples:
            s["distance_m"] = round(s["distance_m"], 6)
        result = self.ingest_samples(user_id, session_id, samples, None, "run", synthetic=True, overwrite=overwrite)
        if result["status"] == "success":
            result["warning"] = "SYNTHETIC DEMO DATA: generated, not a real athlete session."
        return result


session_data_analyzer = SessionDataAnalyzer()
