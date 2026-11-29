"""
STORY: The founder asks for the right way of a labelled corpus clip, and the
    app builds it from the closest acted pair (N712).
OUTCOME: Directions from a pair have the right signs. The Praat guide on a
    synthetic clip is slower and longer when asked. A longer, hedgier rewrite
    is refused.
PROVES: test_directions_from_a_pair_have_the_right_signs,
    test_the_praat_guide_is_slower_and_longer_when_asked,
    test_a_longer_hedgier_line_is_refused,
    test_their_voice_is_cloned_only_for_the_call_and_a_refusal_is_not_replaced,
    test_delivery_directions_change_the_audio_without_rewriting (N723).
"""
import base64
import io
import wave

import numpy as np

from services import intervention_vv as iv
from services.vv_suite import SAMPLE_RATE, vocal


def _suite(pace, pauses, hedges=2.0, fillers=1.0, pitch_range=4.0, end=-5.0):
    return {"vocal": {"articulation_rate_wpm": pace, "pause_share": pauses, "pitch_range_st": pitch_range,
                      "pitch_end_slope": end, "loudness_end_drop_db": 1.0},
            "verbal": {"hedges_per_100": hedges, "fillers_per_100": fillers}}


def _voice(seconds=3.0, hz=140.0):
    t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
    return (0.25 * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_directions_from_a_pair_have_the_right_signs():
    plan = iv.directions(_suite(210, 0.02, hedges=4, fillers=3, pitch_range=2, end=4),
                         _suite(150, 0.16, hedges=1, fillers=0, pitch_range=6, end=-6), 1.0)
    assert plan["pace_ratio"] < 1
    assert plan["pause_share"] > 0
    assert plan["pitch_range_st"] > 0
    assert plan["pitch_end_sign"] < 0
    assert plan["loudness_end_drop_db"] == 0
    assert plan["hedges_per_100"] < 0 and plan["fillers_per_100"] < 0
    assert iv.verbal_moves(plan) is True


def test_the_praat_guide_is_slower_and_longer_when_asked():
    sig = _voice()
    guided = iv.guide(sig, {"pace_ratio": 0.7, "pause_share": 0.12, "pitch_range_st": 2.0, "pitch_end_sign": -1.0},
                      [{"word": "we", "start": 0.2, "end": 0.6}, {"word": "start.", "start": 1.4, "end": 2.4}])
    assert guided is not None and len(guided) > len(sig)
    before, after = vocal(sig, words=8), vocal(guided, words=8)
    assert after["articulation_rate_wpm"] < before["articulation_rate_wpm"]


class _Speech:
    def __init__(self, audio: bytes):
        self.audio = audio


class _Voice:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls: list[str] = []
        self.deleted = False

    def create_voice(self, **_kwargs):
        self.calls.append("create")
        if self.fail == "create":
            from services.elevenlabs_client import VoiceProviderError
            raise VoiceProviderError("invalid_key", 401)
        return "voice-1"

    def speak(self, **_kwargs):
        self.calls.append("speak")
        return _Speech(b"tts")

    def convert(self, **_kwargs):
        self.calls.append("convert")
        if self.fail == "convert":
            from services.elevenlabs_client import VoiceProviderError
            raise VoiceProviderError(
                "invalid_key", 401, "missing_permissions",
                "The API key is missing the permission speech_to_speech.")
        return _Speech(b"sts")

    def delete_voice(self, **_kwargs):
        self.deleted = True
        self.calls.append("delete")


def test_their_voice_is_cloned_only_for_the_call_and_a_refusal_is_not_replaced():
    voice = _Voice()
    heard = iv.say_in_their_voice(voice, owner_key="founder", sample=b"wav", delivery=b"guide",
                                  line="We start in March.", line_changed=False)
    assert heard == b"sts" and voice.calls == ["create", "convert", "delete"] and voice.deleted
    said = _Voice()
    iv.say_in_their_voice(said, owner_key="founder", sample=b"wav", delivery=None,
                          line="We start in March.", line_changed=True)
    assert said.calls == ["create", "speak", "delete"]
    refused = _Voice(fail="convert")
    try:
        iv.say_in_their_voice(refused, owner_key="founder", sample=b"wav", delivery=b"guide",
                              line="We start.", line_changed=False)
    except Exception as error:
        assert getattr(error, "status", None) == 401
        assert getattr(error, "message", None) == "The API key is missing the permission speech_to_speech."
        assert getattr(error, "code", None) == "missing_permissions"
    else:
        raise AssertionError("a refused speech-to-speech call was replaced")
    assert refused.calls == ["create", "convert", "delete"] and "speak" not in refused.calls
    idle = _Voice()

    def _nothing(*_args, **_kwargs):
        return {"line": "We start.", "line_changed": False, "audio": None, "generated": None}

    original = iv.for_clip
    iv.for_clip = _nothing
    try:
        skipped = iv.voice_for_clip(_voice(), "We start.", "Rushing", {}, 1.0, [], "en", None, None, idle, "founder")
    finally:
        iv.for_clip = original
    assert idle.calls == [] and skipped.get("voice") is None
    from services.elevenlabs_client import _error

    class _Response:
        status_code = 401

        def json(self):
            return {"detail": {"status": "missing_permissions",
                               "message": "The API key is missing the permission speech_to_speech."}}

    parsed = _error(_Response())
    assert parsed.status == 401 and parsed.code == "missing_permissions"
    assert parsed.message == "The API key is missing the permission speech_to_speech."


def test_a_longer_hedgier_line_is_refused():
    original = "We start in March."
    assert iv.line_ok(original, "I think we kind of start in March, and maybe later too, perhaps.", "en") is False
    assert iv.rewrite_line(original, "Rushing", [("Um we start.", "We start.")], "en",
                           lambda _messages: "I think we kind of start in March, perhaps, maybe, sort of later.") is None


def test_delivery_directions_change_the_audio_without_rewriting():
    signal = _voice()
    original = "We start in March."
    reference = vocal(signal, words=4)
    bright = iv.parse_delivery('{"pace_ratio":1.13,"pitch_shift_st":2,"gain_db":3}')
    serious = iv.parse_delivery('{"pace_ratio":0.82,"pitch_shift_st":-2,"pitch_range_st":-2}')
    for plan, pace_sign, pitch_sign in ((bright, 1, 1), (serious, -1, -1)):
        made = iv.build(signal, original, "Opening", {}, 1.0, [], "en", None, None, delivery=plan)
        assert made["line"] == original and made["guided"] == "direction"
        with wave.open(io.BytesIO(base64.b64decode(made["audio"]))) as audio:
            pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2") / 32768.0
        cues = vocal(pcm, words=4)
        assert (cues["articulation_rate_wpm"] - reference["articulation_rate_wpm"]) * pace_sign > 0
        assert (cues["pitch_mean_st"] - reference["pitch_mean_st"]) * pitch_sign > 0
        if plan is bright:
            assert cues["loudness_mean_db"] > reference["loudness_mean_db"]
    assert iv.parse_delivery('{"pace_ratio":19,"gain_db":NaN,"unsupported":1}') == {"pace_ratio": 1.25}
    assert iv.parse_delivery('{"pace_ratio":1,"gain_db":0}') == {}
