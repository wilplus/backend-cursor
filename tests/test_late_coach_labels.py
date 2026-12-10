"""
STORY    As the founder, I want a coach's late blind label to still reach the
         training copy without the worker asking Supabase about every unrated
         moment every minute, so that the project stays inside its API quota.
OUTCOME
  O1  The sweep copies each waiting moment's late coach Yes or No under the
      training yes its words were copied under; a moment with no rating, or
      one already labelled, copies nothing.
  O2  It reads a Take's ratings once, for all its waiting moments (N786).
  O3  The late-label check runs once an interval, not on every one-minute
      sweep (N786).
PROVES   O1 -> test_late_coach_labels_are_copied_with_one_read_per_take
         O2 -> test_late_coach_labels_are_copied_with_one_read_per_take
         O3 -> test_the_late_label_check_runs_once_an_interval
WHY      One minute of Supabase's API logs (2026-12-10) showed this check
         making 60 of every 100 requests while the project was over the Free
         plan's log ingestion and egress.
"""
from __future__ import annotations

from unittest import mock

from services import pipeline_jobs
from services import training_corpus as corpus


def _moment(take: str, grant: str, snippet: str, kind: str) -> dict:
    suffix = "transcript" if kind == "transcript_span" else "coach_label:yes"
    return {
        "acquisition_principal_id": f"principal-{take}",
        "training_grant_event_id": grant,
        "source_project_id": f"arc-{take}",
        "source_take_id": take,
        "source_ref": f"snippet:{snippet}:{suffix}",
        "item_kind": kind,
    }


class _Database:
    def __init__(self, rows: list[dict], ratings: dict[str, str]):
        self.rows, self.ratings = rows, ratings
        self.reads: list[tuple[str, list[str]]] = []
        self.recorded: list[dict] = []

    def list_training_moments(self, limit: int) -> list[dict]:
        return self.rows

    def get_mlc2_blind_coach_ratings(self, take_id, snippet_ids):
        self.reads.append((take_id, list(snippet_ids)))
        return {s: self.ratings[s] for s in snippet_ids if s in self.ratings}

    def record_training_corpus_item(self, item: dict) -> dict:
        self.recorded.append(item)
        return {"id": f"item-{len(self.recorded)}"}


def test_late_coach_labels_are_copied_with_one_read_per_take():
    database = _Database(
        rows=[
            _moment("take-a", "grant-a", "s1", "transcript_span"),
            _moment("take-a", "grant-a", "s2", "transcript_span"),
            _moment("take-a", "grant-a", "s3", "transcript_span"),
            _moment("take-a", "grant-a", "s3", "coach_label"),
            _moment("take-b", "grant-b", "s4", "transcript_span"),
        ],
        ratings={"s1": "rating_yes", "s3": "rating_yes", "s4": "rating_no"},
    )

    result = corpus.sweep_late_coach_labels(database=database, limit=100)

    assert result == {"status": "swept", "labels": 2}
    assert sorted(database.reads) == [
        ("take-a", ["s1", "s2"]), ("take-b", ["s4"])]
    copied = {(item["source_take_id"], item["training_grant_event_id"],
               item["source_ref"], item["content"]["value"],
               item["label_provenance"]) for item in database.recorded}
    assert copied == {
        ("take-a", "grant-a", "snippet:s1:coach_label:yes", "yes", "coach"),
        ("take-b", "grant-b", "snippet:s4:coach_label:no", "no", "coach"),
    }


class _Store:
    def __init__(self):
        self.expiry: dict[str, int] = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.expiry:
            return None
        self.expiry[key] = ex
        return True


def test_the_late_label_check_runs_once_an_interval():
    store = _Store()
    with mock.patch.object(pipeline_jobs.job_queue, "get_redis", return_value=store), \
            mock.patch.object(pipeline_jobs.config, "LATE_LABEL_SWEEP_INTERVAL_SECONDS", 3600):
        runs = [pipeline_jobs._late_label_sweep_due() for _ in range(3)]

    assert runs == [True, False, False]
    assert store.expiry == {"late-label-sweep:ran": 3600}
