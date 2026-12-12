"""VV suites for a canonical recording. Slide scores are not computed (N717)."""
from __future__ import annotations

from dataclasses import replace
import logging
import time

from services.recording_state import RecordingState
from services import tremble_detector


logger = logging.getLogger(__name__)


def _score_stickiness(state: RecordingState, pieces: list[dict]) -> list[dict]:
    """Score only the bounded expensive-analysis set, preserving list order."""
    if not state.run_analytics:
        return [{} for _ in pieces]

    from services.snippet_stickiness import score_snippets_stickiness

    budget_order = sorted(state.llm_budget_indices)
    budget_scores = score_snippets_stickiness([
        {"id": None, "transcript": pieces[index]["transcript"]}
        for index in budget_order
    ], target_language=state.transcription_language)
    scores: list[dict] = [{} for _ in pieces]
    for budget_position, piece_index in enumerate(budget_order):
        scores[piece_index] = (
            budget_scores[budget_position]
            if budget_position < len(budget_scores)
            else {}
        )
    return scores


def _moment_suites(state: RecordingState) -> tuple:
    """Step 1. One VV suite per moment, from the audio already decoded."""
    from services.vv_suite import SAMPLE_RATE, measure

    signal = state.signal
    language = state.transcription_language or "en"
    suites: list[dict | None] = []
    for piece in state.analyzed_pieces:
        start = int((piece.get("start_ms") or 0) * SAMPLE_RATE / 1000)
        length = int((piece.get("dur_ms") or 0) * SAMPLE_RATE / 1000)
        window = signal[start:start + length] if signal is not None and length else None
        if window is None or len(window) < SAMPLE_RATE // 2:
            suites.append(None)
            continue
        suites.append(measure(window, piece.get("transcript") or "", language))
    return tuple(suites)


def score_recording_feedback(
    state: RecordingState,
    *,
    log: logging.Logger = logger,
) -> RecordingState:
    """Step 1. Store a VV suite on every moment. No memorable-moment score (N714)."""
    started = time.monotonic()
    suites = _moment_suites(state) if state.run_analytics else ()
    if state.run_analytics:
        measured = sum(isinstance(suite, dict) for suite in suites)
        log.info(
            "presentation_take timing sid=%s stage=vv_suite ms=%d moments=%d measured=%d",
            state.session_id, int((time.monotonic() - started) * 1000),
            len(state.analyzed_pieces), measured,
        )
    return replace(
        state,
        stickiness=(),
        slide_scores=(),
        slide_coverage=(),
        overall_by_index={},
        rank_by_index={},
        vv_suites=suites,
    )


def join_recording_feedback(
    enriched: RecordingState,
    scored: RecordingState,
) -> RecordingState:
    """Join parallel stage outputs only when their shared identity matches.

    The acoustic branch owns canonical/analyzed metrics. The scoring branch
    owns text/slide scores and ranking. A mismatch means the branches did not
    derive from the same immutable prepared state and must fail before any row
    is persisted.
    """
    shared_coordinates = (
        "session_id",
        "recording_id",
        "canonical_pieces",
        "llm_budget_indices",
    )
    if any(
        getattr(enriched, field) != getattr(scored, field)
        for field in shared_coordinates
    ):
        raise ValueError("recording analysis branches do not share identity")

    pieces = []
    for index, piece in enumerate(enriched.analyzed_pieces):
        metrics = dict(piece.get("metrics") or {})
        suite = scored.vv_suites[index] if index < len(scored.vv_suites) else None
        if isinstance(suite, dict):
            metrics["vv"] = suite
        pieces.append({**piece, "metrics": metrics})
    tremble_detector.annotate(enriched.signal, pieces)
    return replace(
        enriched,
        analyzed_pieces=tuple(pieces),
        stickiness=(),
        slide_scores=(),
        slide_coverage=(),
        overall_by_index={},
        rank_by_index={},
        vv_suites=scored.vv_suites,
    )
