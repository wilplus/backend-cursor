"""Independent text and slide feedback scoring for a canonical recording."""
from __future__ import annotations

from dataclasses import replace
import logging
import time

from services.recording_state import RecordingState


logger = logging.getLogger(__name__)


def compute_overall_ranking(
    prelim: list,
    stickiness: list,
    slide_scores: list,
    llm_budget_indices: set[int],
) -> tuple[dict[int, float], dict[int, int]]:
    """Blend delivery and slide scores, then rank canonical budget pieces."""
    overall_by_index: dict[int, float] = {}
    rank_inputs: list[tuple[float, float, int, int]] = []
    for index in sorted(llm_budget_indices):
        piece = prelim[index]
        delivery = (
            stickiness[index] if index < len(stickiness) else {}
        ).get("composite")
        delivery = (
            float(delivery) if isinstance(delivery, (int, float)) else 0.0
        )
        slide = slide_scores[index] if index < len(slide_scores) else None
        slide_score = slide.get("composite") if isinstance(slide, dict) else None
        overall = (
            0.5 * delivery + 0.5 * float(slide_score)
            if isinstance(slide_score, (int, float))
            else delivery
        )
        overall_by_index[index] = overall
        rank_inputs.append((overall, delivery, piece["start_ms"], index))

    rank_by_index = {
        item[3]: rank + 1
        for rank, item in enumerate(sorted(
            rank_inputs,
            key=lambda value: (-value[0], -value[1], value[2]),
        ))
    }
    return overall_by_index, rank_by_index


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


def _piece_slide_input(piece: dict) -> dict:
    provenance = piece["metrics"].get("piece")
    return {
        "transcript": piece["transcript"],
        "duration_ms": piece["dur_ms"],
        "slide_index": (
            provenance.get("slide_index")
            if isinstance(provenance, dict)
            else None
        ),
    }


def _score_slides(
    state: RecordingState,
    pieces: list[dict],
    *,
    log: logging.Logger,
) -> tuple[list[dict], list[dict]]:
    """Return per-piece slide scores; failures preserve the empty score tier."""
    slide_scores: list[dict] = []
    slide_coverage: list[dict] = []
    try:
        slides = (state.session_context or {}).get("slides")
        if slides:
            from services.slide_alignment import compute_piece_slide_scores

            slide_scores = compute_piece_slide_scores(
                [_piece_slide_input(piece) for piece in pieces],
                slides,
                llm_budget_idx=set(state.llm_budget_indices),
            ) or []
    except Exception as error:
        log.warning(
            "process_lab_recording: slide scoring failed sid=%s err=%s",
            state.session_id,
            error,
        )
    return slide_scores, slide_coverage


def _moment_suites(state: RecordingState) -> tuple:
    """One VV suite per moment, from the PCM already decoded for this take."""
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
    """The VV suite of every moment. Memorable-moment and slide scores are gone (N714)."""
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
