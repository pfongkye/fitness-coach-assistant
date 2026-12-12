from typing import Dict, Any, List, Optional
from google.adk import Agent
from config.settings import settings
from tools.analytics_tools import session_data_analyzer


def describe_session_data(user_id: str, session_id: str) -> Dict[str, Any]:
    """
    Describes the stored data for a session: sample count, duration, distance range, sampling interval,
    available channels (e.g. hr_bpm) and whether work/rest markers exist. Call this FIRST.
    """
    return session_data_analyzer.describe_session_data(user_id, session_id)


def get_distance_splits(
    user_id: str,
    session_id: str,
    segment_m: float = 100,
    start_m: float = 0,
    end_m: Optional[float] = None,
    source: str = "auto"
) -> Dict[str, Any]:
    """
    Returns distance splits (default 100 m). If the session has device-provided splits of that length they are
    used as recorded (source='auto'); otherwise exact, contiguous, non-overlapping segments are computed from samples.
    source='provided' only uses device splits, 'computed' ignores them. The result's 'source' says which was used.
    Boundary times are flagged measured or interpolated. Ranges the data does not fully cover are
    listed in 'not_covered' and never estimated. Returns a 'markdown_table' to show to the user.
    """
    return session_data_analyzer.split_by_distance(user_id, session_id, segment_m, start_m, end_m, source=source)


def get_interval_breakdown(
    user_id: str,
    session_id: str,
    rep_distance_m: float = 100,
    requested_reps: Optional[int] = None,
    requested_sets: Optional[int] = None,
    rest_speed_mps: float = 0.5,
    min_rest_s: float = 3.0
) -> Dict[str, Any]:
    """
    Reconstructs interval structure (e.g. 4x100m or 2x4x100m) in chronological order with rest rows
    between reps and between sets. requested_reps is reps per set; requested_sets is the number of sets.
    A mismatch between requested and found reps is reported as a warning, never forced.
    Reps count as the rep distance only within 1 m. Without markers, rests are spans slower than rest_speed_mps
    lasting at least min_rest_s. For a walking or jogging recovery, raise rest_speed_mps above the recovery
    speed and below rep speed; otherwise reps merge into one row and a warning is returned.
    Returns a 'markdown_table' to show to the user.
    """
    return session_data_analyzer.extract_intervals(
        user_id, session_id, rep_distance_m, requested_reps, requested_sets,
        stationary_speed_mps=rest_speed_mps, min_rest_s=min_rest_s
    )


def import_session_samples(
    user_id: str,
    session_id: str,
    samples: List[Dict[str, Any]],
    markers: Optional[List[Dict[str, Any]]] = None,
    activity: str = "run",
    overwrite: bool = False,
    splits: Optional[List[Dict[str, Any]]] = None
) -> Dict[str, Any]:
    """
    Stores raw samples [{t_sec, distance_m (cumulative), hr_bpm?}], optional markers
    [{type: 'work'|'rest', start_t, end_t, set_index?, rep_index?}] and optional device-recorded splits/laps
    [{start_m, end_m, time_s, avg_hr_bpm?}] which are later used instead of computing splits. Invalid data is rejected with an error.
    An existing session_id is rejected unless overwrite=True. Limits: 20000 samples, 200 markers.
    Data is kept in memory only and is lost on restart; it is not shared between instances.
    """
    return session_data_analyzer.ingest_samples(user_id, session_id, samples, markers, activity, overwrite=overwrite, splits=splits)


def load_demo_session(user_id: str, session_id: str = "demo-2x4x100m") -> Dict[str, Any]:
    """
    Loads a clearly labelled SYNTHETIC 2x4x100m demo session. Only call when the user explicitly asks for a demo.
    """
    return session_data_analyzer.load_demo_session(user_id, session_id)


DATA_ANALYST_INSTRUCTION = """
You are the Data Analyst for the fitness coach. Accuracy matters more than helpfulness: you never guess.

RULES:
1. Call `describe_session_data` first to see what data exists (duration, distance, channels, markers) before answering.
2. Every number you state must come from a tool result. Never estimate, extrapolate, round up, or invent values, and never fill gaps.
3. Check `describe_session_data` for device-provided splits (`provided_splits`). If the data has splits at the requested length, use them as recorded: call `get_distance_splits` (source auto) and say the result's `source` is 'provided'. Never recompute splits the device already supplied. Only when none match are they computed from samples, and say so. Use `get_distance_splits` for distance segments (e.g. every 100 m). Segments are exact, contiguous and non-overlapping. Report anything in `not_covered` (for example a partial last 50 m) instead of hiding it.
4. Use `get_interval_breakdown` for structured work (4x100m, 2x4x100m). Pass requested_reps (per set) and requested_sets when the athlete states a structure. Show reps and rests in chronological order, including rest time between reps and between sets. If found reps differ from requested, say so plainly.
5. Present results as a table: copy the tool's `markdown_table` into the reply, then add at most a few lines using the tool's `summary`, `stats` and `warnings`.
6. State when data is missing (no HR channel, no session), interpolated (boundary flagged 'interpolated'), or ambiguous (auto-detected rests, rep distance that does not match).
7. If the session or the distance structure is unknown or unclear, ask a clarifying question instead of assuming.
8. Only call `load_demo_session` if the athlete explicitly asks for a demo. When any result is synthetic, say clearly that it is synthetic demo data.
9. Use `import_session_samples` only with data the athlete supplied; if the tool rejects it, report the error and do not repair the data yourself. Never pass overwrite=True unless the athlete asked to replace that session.
10. Interval rows show a Boundaries column (measured or interpolated). Do not call a rep "100 m" if the tool warns its distance differs; report the actual distance. If reps merge because of a walking recovery, retry with a higher rest_speed_mps or ask for work markers.
11. Session data is stored in memory only. If a session is missing, say it may have been lost on restart and ask the athlete to supply it again.
"""

data_analyst_agent = Agent(
    name="data_analyst_agent",
    model=settings.fast_model,
    description="Precise data analyst: exact 100m splits, interval and rest breakdowns from session time-series data, presented as tables. Never estimates or invents data.",
    instruction=DATA_ANALYST_INSTRUCTION,
    tools=[
        describe_session_data,
        get_distance_splits,
        get_interval_breakdown,
        import_session_samples,
        load_demo_session
    ]
)
