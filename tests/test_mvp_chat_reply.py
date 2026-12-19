"""STORY: A signed-in student types in the chat and gets the one reply.

N832. The model is off. The reply says they can record and get a trembling
result. No provider is called.
"""
from unittest.mock import patch


def test_a_typed_message_gets_the_one_reply_and_calls_no_model(app_client):
    with patch("services.llm_client.build_openai_client") as model:
        response = app_client.post("/v2/chat/query", json={"question": "hello"})
    assert response.status_code == 200
    body = response.get_json()
    assert body["answer"] == "You can record, and you get a trembling result."
    assert body["bubbles"] == [body["answer"]]
    model.assert_not_called()
