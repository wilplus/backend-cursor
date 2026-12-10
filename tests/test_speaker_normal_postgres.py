"""
STORY    As a speaker, erasing a Take still finishes when my voice reference
         is already gone.
OUTCOME
  O1  Deleting a Take whose baseline row is gone succeeds.
PROVES   O1 -> test_deleting_a_take_whose_baseline_is_gone_succeeds
WHY      N780. An account erasure can remove the baseline before the Take
         row. The delete must not fail.
"""
import pytest
from psycopg2.extras import Json

from tests import test_phase1_processing_postgres as processing
from tests import test_training_consent_postgres as consent
from tests.test_real_take_reviews_postgres import source
from tests.test_training_consent_postgres import DSN, _one

db = consent.db
policy = processing.policy
training_policy = consent.training_policy

pytestmark = pytest.mark.skipif(not DSN, reason="disposable confident-moment rehearsal only")

_CONTRIBUTION = {
    "source": "take",
    "seconds": 2.0,
    "samples": [{"snippet_id": "clip", "cues": {"pitch_mean_st": 4.0}}],
}


def test_deleting_a_take_whose_baseline_is_gone_succeeds(db, source):
    user, take = source["user"], source["take"]
    _one(db, """
        INSERT INTO auth.users (id, email) VALUES (%s, %s)
        ON CONFLICT (id) DO NOTHING RETURNING id
    """, (user, f"{user}@example.com"))
    _one(db, """
        INSERT INTO public.take_voice_contributions (take_id, user_id, contribution, applied)
        VALUES (%s, %s, %s, true) RETURNING take_id
    """, (take, user, Json(_CONTRIBUTION)))
    _one(db, "DELETE FROM public.user_vv_baseline WHERE user_id = %s", (str(user),))
    assert _one(db, "SELECT public.change_vv_take_samples(%s, %s, -1)",
                (user, Json(_CONTRIBUTION))) is False
    assert _one(db, """
        DELETE FROM public.take_voice_contributions WHERE take_id = %s RETURNING take_id
    """, (take,)) == take
    assert _one(db, "SELECT count(*) FROM public.take_voice_contributions WHERE take_id = %s",
                (take,)) == 0
