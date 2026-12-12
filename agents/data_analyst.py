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
    end_m: Optional[float] = None
) -> Dict[str, Any]:
    """
    Splits a session into exact, contiguous, non-overlapping distance segments (default 100 m).
    Boundary times are flagged measured or interpolated. Ranges the data does not fully cover are
    listed in 'not_covered' and never estimated. Returns a 'markdown_table' to show to the user.
    """
    return session_data_analyzer.split_by_distance(user_id, session_id, segment_m, start_m, end_m)


def get_interval_breakdown(
    user_id: str,
    session_id: str,
    rep_distance_m: float = 100,
    requested_reps: Optional[int] = None,
    requested_sets: Optional[int] = None
) -> Dict[str, Any]:
    """
    Reconstructs interval structure (e.g. 4x100m or 2x4x100m) in chronological order with rest rows
    between reps and between sets. requested_reps is reps per set; requested_sets is the number of sets.
    A mismatch between requested and found reps is reported as a warning, never forced.
    Returns a 'markdown_table' to show to the user.
    """
    return session_data_analyzer.extract_intervals(
        user_id, session_id, rep_distance_m, requested_reps, requested_sets
    )


def import_session_samples(
    user_id: str,
    session_id: str,
    samples: List[Dict[str, Any]],
    markers: Optional[List[Dict[str, Any]]] = None,
    activity: str = "run"
) -> Dict[str, Any]:
    """
    Stores raw samples [{t_sec, distance_m (cumulative), hr_bpm?}] and optional markers
    [{type: 'work'|'rest', start_t, end_t, set_index?, rep_index?}]. Invalid data is rejected with an error.
    """
    return session_data_analyzer.ingest_samples(user_id, session_id, samples, markers, activity)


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
3. Use `get_distance_splits` for distance segments (e.g. every 100 m). Segments are exact, contiguous and non-overlapping. Report anything in `not_covered` (for example a partial last 50 m) instead of hiding it.
4. Use `get_interval_breakdown` for structured work (4x100m, 2x4x100m). Pass requested_reps (per set) and requested_sets when the athlete states a structure. Show reps and rests in chronological order, including rest time between reps and between sets. If found reps differ from requested, say so plainly.
5. Present results as a table: copy the tool's `markdown_table` into the reply, then add at most a few lines using the tool's `summary`, `stats` and `warnings`.
6. State when data is missing (no HR channel, no session), interpolated (boundary flagged 'interpolated'), or ambiguous (auto-detected rests, rep distance that does not match).
7. If the session or the distance structure is unknown or unclear, ask a clarifying question instead of assuming.
8. Only call `load_demo_session` if the athlete explicitly asks for a demo. When any result is synthetic, say clearly that it is synthetic demo data.
9. Use `import_session_samples` only with data the athlete supplied; if the tool rejects it, report the error and do not repair the data yourself.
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
