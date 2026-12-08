"""STORY: A coach's performance guides a private example in the Take owner's voice.
OUTCOME: The provider receives the coach's delivery with the speaker's voice identity,
and the app checks the exact words and honors withdrawal before serving the example.
"""
import base64
import io
import wave
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import numpy as np
import pytest

from services import ai_voice_clip, ai_voice_clone, ai_voice_limits, coach_feedforward, founder_clip_chat
from services import intervention_vv, llm
from services.authorized_provider import AuthorizedProviderAdapter, ProviderCoordinates
from services.elevenlabs_client import ElevenLabsClient, Speech
from services.refusal import Refusal

_LINE = "Give the deadline a moment."
_MP3 = b"ID3 synthetic provider audio"


@pytest.fixture
def setup(monkeypatch):
    curator, owner, take_id, recording, principal, coach_principal, audio_object = (str(uuid4()) for _ in range(7))
    take = {"id": take_id, "recording_id": recording, "user_id": owner, "principal": principal}
    signal = (np.sin(np.arange(32_000) * .08) * .15).astype(np.float32)
    demo = {"audio": base64.b64encode(intervention_vv._wav_bytes(signal)).decode(), "content_type": "audio/wav"}
    auth = Mock()
    auth.issue_provider_permit.return_value = {"permit_id": "synthetic-permit"}
    adapter = SimpleNamespace(
        coordinates=ProviderCoordinates(coach_principal, None, None),
        authorization=auth,
        transcribe_audio=Mock(return_value={"text": _LINE, "language": "en"}),
    )
    target = Mock(side_effect=lambda _database, user: "speaker-enrolled-voice" if user == owner else "coach-voice")
    monkeypatch.setattr(ai_voice_clone, "available_to", lambda user: user == owner)
    monkeypatch.setattr(ai_voice_clone, "voice_for", target)
    monkeypatch.setattr(ai_voice_clip, "_practice_allowed", lambda _database, acquired: None if acquired == principal else "off")
    monkeypatch.setattr(coach_feedforward, "practice_allowed", lambda *_: True)
    monkeypatch.setattr(ai_voice_limits, "clip_refusal", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(founder_clip_chat, "_founder_adapter", lambda database, actor, operation: adapter)
    monkeypatch.setattr(coach_feedforward, "decode_audio_to_pcm", lambda *_args, **_kwargs: signal)
    output_check = Mock(return_value={"text": _LINE, "language": "en"})
    monkeypatch.setattr(AuthorizedProviderAdapter, "transcribe_audio", output_check)
    provider = Mock(return_value=Speech(audio=_MP3, content_type="audio/mpeg", request_id=None, character_cost=None))
    monkeypatch.setattr(ElevenLabsClient, "convert", provider)
    words = [{"text": word} for word in _LINE.split()]
    return SimpleNamespace(
        take=take, curator=curator, coach_principal=coach_principal, audio_object=audio_object,
        signal=signal, demo=demo, auth=auth, adapter=adapter, target=target,
        output_check=output_check, provider=provider, words=words,
    )


@pytest.mark.parametrize("direction", ["", "Make the delivery a little louder."])
def test_coach_delivery_is_revoiced_using_the_speaker_identity(setup, monkeypatch, direction):
    guide = Mock(return_value=setup.signal * 1.25)
    interpret = Mock(return_value=SimpleNamespace(text='{"gain_db": 2}'))
    monkeypatch.setattr(llm, "chat_complete", interpret)
    monkeypatch.setattr(intervention_vv, "guide", guide)
    media = coach_feedforward.render(
        None, setup.curator, setup.take, setup.audio_object, setup.words, setup.demo, direction,
    )
    convert = setup.provider.call_args.kwargs
    assert convert["voice_id"] == "speaker-enrolled-voice"
    assert all(call.args[1] == setup.take["user_id"] for call in setup.target.call_args_list)
    if direction:
        assert interpret.call_args.kwargs["user"] == direction
        assert guide.call_args.args[1] == {"pitch_end_sign": 0.0, "gain_db": 2.0}
        assert convert["audio"] == intervention_vv._wav_bytes(setup.signal * 1.25)
    else:
        interpret.assert_not_called()
        guide.assert_not_called()
        assert convert["audio"] == base64.b64decode(setup.demo["audio"])
    setup.auth.require_current.assert_called_once_with(setup.coach_principal, operation="recording")
    permit = setup.auth.issue_provider_permit.call_args.kwargs
    assert permit["provider"] == "elevenlabs"
    assert permit["acquisition_principal_id"] == setup.take["principal"]
    assert permit["recording_id"] == setup.take["recording_id"]
    assert permit["minimum_data_manifest"]["content"] == ["coach_recording_audio", "speaker_voice_reference"]
    assert media["source"] == coach_feedforward.SOURCE
    assert media["coach_demo"] == setup.demo
    assert base64.b64decode(media["audio"]) == _MP3
    assert media["delivery_direction"] == direction
    assert coach_feedforward.current(None, setup.take, setup.audio_object, media)
    assert not coach_feedforward.current(None, setup.take, "another-recording", media)
    setup.target.side_effect = None
    setup.target.return_value = None
    assert not coach_feedforward.current(None, setup.take, setup.audio_object, media)


def test_a_different_coach_script_is_refused_before_voice_conversion(setup):
    setup.adapter.transcribe_audio.return_value = {"text": "Completely different words.", "language": "en"}
    with pytest.raises(Refusal, match="COACH_WORDS_CHANGED"):
        coach_feedforward.render(None, setup.curator, setup.take, setup.audio_object, setup.words, setup.demo, "")
    setup.provider.assert_not_called()


def test_a_changed_line_in_the_generated_voice_is_refused(setup):
    setup.output_check.return_value = {"text": "Give the next speaker a moment.", "language": "en"}
    with pytest.raises(Refusal, match="COACH_VOICE_CHECK_FAILED"):
        coach_feedforward.render(None, setup.curator, setup.take, setup.audio_object, setup.words, setup.demo, "")


def test_comparison_uses_the_same_voice_and_absolute_pace_for_written_and_combined(setup, monkeypatch):
    speak = Mock(return_value=Speech(audio=_MP3, content_type="audio/mpeg", request_id=None, character_cost=None))
    guide = Mock(return_value=setup.signal)
    monkeypatch.setattr(ElevenLabsClient, "speak", speak)
    monkeypatch.setattr(intervention_vv, "guide", guide)
    monkeypatch.setattr(coach_feedforward, "ProcessingAuthorizationService", lambda *_args, **_kwargs: setup.auth)
    monkeypatch.setattr(coach_feedforward, "_resolve_ffmpeg_executable", lambda: "synthetic-encoder")
    encoder = Mock(return_value=SimpleNamespace(stdout=_MP3))
    monkeypatch.setattr(coach_feedforward.subprocess, "run", encoder)

    controls = {"pace_ratio": .85}
    written = coach_feedforward.render_written(None, setup.take, setup.words, controls, 1.7)
    combined = coach_feedforward.render(None, setup.curator, setup.take, setup.audio_object,
                                         setup.words, setup.demo, "Slightly slower.", controls=controls, original_seconds=1.7)
    assert speak.call_args.kwargs["voice_id"] == setup.provider.call_args.kwargs["voice_id"] == "speaker-enrolled-voice"
    assert speak.call_args.kwargs["body"]["text"] == _LINE
    with wave.open(io.BytesIO(encoder.call_args.kwargs["input"]), "rb") as wav:
        samples = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2")
    assert float(abs(samples).max()) / 32767 == pytest.approx(.375, abs=.002)
    # The input is already the target length, so the combined run does not slow it again.
    guide.assert_not_called()
    assert written["audio"] == combined["audio"]


def test_written_preview_keeps_the_selected_words_by_retrying_with_gentler_delivery(setup, monkeypatch):
    speak = Mock(return_value=Speech(audio=_MP3, content_type="audio/mpeg", request_id=None, character_cost=None))
    guide = Mock(return_value=setup.signal)
    rejected, accepted = b"ID3 rejected", b"ID3 verified"
    encoder = Mock(side_effect=[SimpleNamespace(stdout=rejected), SimpleNamespace(stdout=accepted)])
    limit = Mock(return_value=None)
    monkeypatch.setattr(ElevenLabsClient, "speak", speak)
    monkeypatch.setattr(intervention_vv, "guide", guide)
    monkeypatch.setattr(ai_voice_limits, "clip_refusal", limit)
    monkeypatch.setattr(coach_feedforward, "ProcessingAuthorizationService", lambda *_args, **_kwargs: setup.auth)
    monkeypatch.setattr(coach_feedforward, "_resolve_ffmpeg_executable", lambda: "synthetic-encoder")
    monkeypatch.setattr(coach_feedforward.subprocess, "run", encoder)
    setup.output_check.side_effect = [
        {"text": "Give a moment.", "language": "en"},
        {"text": _LINE, "language": "en"},
    ]

    media = coach_feedforward.render_written(
        None, setup.take, setup.words, {"pace_ratio": 1.10, "pitch_shift_st": 2.0, "gain_db": 3.0},
        2.0, retry_words=True,
    )

    [first, second] = [attempt.args[1] for attempt in guide.call_args_list]
    assert first == pytest.approx({"pitch_end_sign": 0.0, "pace_ratio": 1.10, "pitch_shift_st": 2.0, "gain_db": 3.0})
    assert second == pytest.approx({"pitch_end_sign": 0.0, "pace_ratio": 1.05, "pitch_shift_st": 1.0, "gain_db": 1.5})
    assert speak.call_count == limit.call_count == 2
    assert speak.call_args_list[0] == speak.call_args_list[1]
    assert speak.call_args.kwargs["body"]["text"] == _LINE
    assert base64.b64decode(media["audio"]) == accepted
