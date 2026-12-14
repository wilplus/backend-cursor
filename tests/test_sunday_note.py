"""
STORY    As a notebook owner, I can still read my saved Sunday notes after
         the old prompt and answer flow is retired.
OUTCOME
  O1  A saved note opens as closed, with its case and my earlier replies.
      Only its owner with the notebook enabled can read a written note.
  O2  An old client's answer cannot create a new principle or reply.
PROVES   O1, O2 -> test_an_old_sunday_note_is_owner_only_and_read_only
"""
from flask import Flask

import auth
from routes.v2 import register_domains
from routes.v2.blueprint import v2_bp
from services.db import db


def test_an_old_sunday_note_is_owner_only_and_read_only(monkeypatch):
    register_domains()
    app = Flask(__name__)
    app.register_blueprint(v2_bp, url_prefix="/v2")
    client = app.test_client()
    saved = {"id": "n", "status": "written", "body": "A pattern.", "new_principle": "A reminder."}
    rows = [{"role": "user", "body": "My words.",
             "metadata": {"sunday_note_id": "n", "sunday_step": "reflection"}},
            {"role": "user", "body": "Different entry.",
             "metadata": {"sunday_note_id": "other", "sunday_step": "reflection"}}]
    monkeypatch.setattr(auth, "verify_supabase_token", lambda token: {"sub": token})
    monkeypatch.setattr("services.rings.feature_is_on_for_user", lambda *a, **k: True)
    monkeypatch.setattr(db, "get_sunday_note",
                        lambda user, note: saved if (user, note) == ("mine", "n") else None)
    monkeypatch.setattr(db, "get_lounge_messages_page", lambda user, limit: rows)
    url = "/v2/notebook/sunday/n"
    headers = {"Authorization": "Bearer mine"}
    response = client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.get_json() == {
        "id": "n", "case": "A pattern.", "step": "closed", "likely": [], "kind": "self",
        "new_principle": "A reminder.",
        "rows": [{"role": "user", "body": "My words.", "step": "reflection"}],
    }
    assert client.get(url, headers={"Authorization": "Bearer someone-else"}).status_code == 404
    assert client.post(url + "/answer", headers=headers, json={"step": "principle"}).status_code == 404
    saved["status"] = "pending"
    assert client.get(url, headers=headers).status_code == 404
    saved["status"] = "written"
    monkeypatch.setattr("services.rings.feature_is_on_for_user", lambda *a, **k: False)
    assert client.get(url, headers=headers).status_code == 404
