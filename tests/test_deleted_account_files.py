"""
STORY    As someone who deletes their account, I want the recordings I made to
         be gone too, not only the rows about them.
OUTCOME
  O1  Before my deletion is marked done, every file in my folders is deleted,
      and nobody else's is touched.
  O2  If a file could not be deleted, my deletion is not marked done, so the
      next run tries again.
PROVES   O1 -> test_my_files_go_before_the_deletion_is_done
         O2 -> test_a_file_that_stays_keeps_the_deletion_open
WHY      The purge deletes files it has a record of. The practice and voice
         chat files are kept by folder, so without this they stayed.
"""
import pytest

from services import deletion_completion, practice_media
from tests.chat_fakes import ME, SOMEONE, _Store

PURGED = deletion_completion.Work("account", "request-1", "resume", "", "purge-1")


@pytest.fixture
def world(monkeypatch):
    store = _Store()
    store.tables = {
        "account_deletion_requests": [{"id": "request-1", "acquisition_principal_id": "owner-1"}],
        "owner_principals": [{"id": "owner-1", "user_id": ME}]}
    files = {f"practice/{ME}/takes/a.m4a", f"practice/{ME}/videos/b.mp4",
             f"voice/{ME}/c", f"mvp/{ME}/d", f"practice/{SOMEONE}/takes/e.m4a"}
    done = []
    monkeypatch.setattr(practice_media, "_keys_under",
                        lambda _b, prefix: sorted(f for f in files if f.startswith(prefix + "/")))
    monkeypatch.setattr(practice_media, "delete", lambda _b, keys: files.difference_update(keys))
    monkeypatch.setattr("services.lab_audio_storage.target_bucket", lambda: "audio")
    monkeypatch.setattr("services.lab_audio_storage.coach_bucket", lambda: "audio")
    monkeypatch.setattr(deletion_completion, "_finish", lambda _db, work: done.append(work.request_id))

    class Database:
        client = store

    def finish():
        return deletion_completion._purge_outcome(Database, PURGED, "purge-1", "done")

    return files, done, finish


def test_my_files_go_before_the_deletion_is_done(world):
    files, done, finish = world
    assert finish()["result"] == "completed"
    assert files == {f"practice/{SOMEONE}/takes/e.m4a"}
    assert done == ["request-1"]


def test_a_file_that_stays_keeps_the_deletion_open(world, monkeypatch):
    _files, done, finish = world
    monkeypatch.setattr(practice_media, "delete", lambda _b, _keys: None)
    with pytest.raises(RuntimeError):
        finish()
    assert done == []
