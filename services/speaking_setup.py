"""Talk context stored in the signed replies of one personal conversation."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from services.content_language import resolve_content_language
from services.speaking_coach_scope import normalize, upcoming_talk
from services import speaking_intro_answers as intro_answers

META = "speaking_setup"
SCOPE = "speaking_setup_chat"
FIELDS = ("topic", "audience", "goal", "deadline")
INTRO_FIELDS = ("topic", "audience", "setting", "goal", "format", "duration", "feeling", "deadline", "readiness")
BEGIN = {"set up my talk", "ustaw moje wystapienie"}
EDIT = {"change speaking date", "zmien termin wystapienia"}
CONTINUE = {"continue to practice", "przejdz do cwiczen", "continue to coaching", "przejdz do treningu"}
LATER = {"set the date later", "ustaw termin pozniej"}
SKIP_REHEARSAL = {"skip rehearsal", "pomin rozgrzewke"}
FINISH_REHEARSAL = {"done planning the rehearsal", "zakoncz planowanie rozgrzewki"}
REHEARSAL = {"calendar15", "quick rehearsal", "show rehearsal", "krotka proba", "pokaz rozgrzewke"}
_FINISH_COACHING = {
    "finish practice", "finish coaching", "i m done practicing", "i m done practising", "that s enough for today",
    "zakoncz trening", "koncze trening", "na dzis wystarczy",
}
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2}) ([A-Za-z0-9_+/-]+))?")
_EVENT = re.compile(
    r"\b(?:i (?:have|ve got|am giving|m giving)|my|we have)\s+(?:(?:a|an|the|upcoming|important)\s+){0,3}"
    r"(?:talk|call|presentation|speech|pitch)\b|\b(?:mam|mamy)\s+"
    r"(?:(?:wazn\w*|krotk\w*)\s+)?(?:wystapien\w*|prezentacj\w*|rozmow\w*|call|spotkanie)\b"
)
_WEEKDAYS = (
    ("monday", "poniedzialek"), ("tuesday", "wtorek"), ("wednesday", "sroda", "srode"),
    ("thursday", "czwartek"), ("friday", "piatek"), ("saturday", "sobota", "sobote"),
    ("sunday", "niedziela", "niedziele"),
)
_CLOCK = re.compile(r"\b(?:at|o)\s+(\d{1,2})(?::(\d{2}))?(?:\s*([ap])\.?m\.?)?\b", re.I)
_COURTESY = re.compile(r"^(?:(?:ok(?:ay)?|sure|please|yes|dobra|prosze|tak)\s+)+|\s+(?:please|prosze)$")
_TAKE_REQUEST = re.compile(
    r"(?:(?:i (?:want|would like) to|i d like to|can (?:i|we)|could (?:i|we)|let s|i m ready to) )?"
    r"(?:practi[cs]e|rehearse)(?: (?:now|speaking|my speaking(?: skills)?|public speaking|"
    r"(?:my|the|this) (?:talk|speech|presentation|pitch)))?"
    r"|(?:(?:i (?:want|would like) to|i d like to|can i|let s|(?:where|how) (?:do|can) i) )?"
    r"(?:record|start(?: recording)?) (?:(?:a|another|my|the|this|the next|a new) )?"
    r"(?:take|presentation|pitch|speech|talk)"
    r"|(?:(?:chce|chcialbym|chcialabym|potrzebuje|mozemy|moge) )?"
    r"(?:pocwiczyc|pocwiczymy|pocwiczmy|przecwiczyc|pocwicz)(?: (?:teraz|mowienie|wystapienia|"
    r"(?:moja |moje |te )?(?:prezentacje|wystapienie|przemowienie)))?"
    r"|(?:(?:chce|moge) )?(?:nagrac|nagraj) (?:moja |moje |te )?"
    r"(?:probe|prezentacje|wystapienie|przemowienie)"
)
_SHORT_REQUEST = re.compile(
    r"(?:(?:i want to|i d like to|can i|let s) )?record (?:a )?(?:short|quick) (?:clip|sample|voice note)"
    r"|(?:(?:chce|moge) )?(?:nagraj|nagrac) krotk(?:a probke|i fragment|ie nagranie)"
)
_MIC_REQUEST = re.compile(
    r"(?:(?:where|how) (?:do|can|should) i|what (?:do|should) i|which button do i)"
    r" (?:(?:click|tap|press|use) (?:to record|to start recording)|(?:start )?record(?:ing)?)"
    r"(?: (?:here|now|in (?:this|the) chat))?"
    r"|(?:can i|i want to|let s|i m ready to) (?:record|start recording)(?: here| now)?"
    r"|record(?: here| now)?|start recording|where (?:is|s) the (?:mic|microphone)(?: button)?"
    r"|(?:gdzie|w co|co|jak) (?:(?:mam |moge |powinienem |powinnam )?(?:kliknac|nacisnac|stuknac)"
    r" (?:zeby|aby|by) (?:nagrac|zaczac nagrywac)"
    r"|(?:moge |mam )?(?:nagrac|nagrywac|zaczac nagrywac))"
    r"|(?:czy )?moge (?:tu )?nagrac|(?:chce |zaczynam )?nagrywac|rozpocznij nagranie|gdzie (?:jest|mam) mikrofon"
)
_MIC_PROMPT = ("Tap the mic to record.", "Naciśnij mikrofon, żeby zacząć nagrywać.")
_SLIDES_TOPIC = ("What do you want to focus on when you present these slides?",
                 "Na czym chcesz się skupić, gdy będziesz pokazywać te slajdy?")
_READINESS_QUESTION = ("How ready do you feel to give this talk right now?",
                       "Na ile czujesz, że możesz teraz wystąpić?")
_SOLO_READINESS_QUESTION = ("How ready do you feel to record this right now?",
                            "Na ile czujesz, że możesz teraz to nagrać?")
_QUESTIONS = {
    "topic": ("What are you speaking about?", "O czym będziesz mówić?"),
    "audience": ("Who are you speaking to about this?", "Komu chcesz o tym opowiedzieć?"),
    "setting": ("Where will you be speaking?", "W jakiej sytuacji będziesz mówić?"),
    "goal": ("What do you want them to take away?", "Co chcesz, żeby zapamiętali?"),
    "format": ("What kind of talk is it?", "Jaki to rodzaj wystąpienia?"),
    "duration": ("How much time will you have to speak? An estimate is fine.",
                 "Ile czasu będziesz mieć na swoją wypowiedź? Wystarczy przybliżony czas."),
    "feeling": ("How does speaking to them feel right now?", "Jak się teraz czujesz na myśl o tym wystąpieniu?"),
    "deadline": ("When will you speak? You can save just the date.",
                 "Kiedy występujesz? Możesz zapisać samą datę."),
    "readiness": _READINESS_QUESTION,
    "readiness_after": _READINESS_QUESTION,
}
_SOLO_QUESTIONS = {
    "goal": ("What do you want to get out of this practice?", "Co chcesz przećwiczyć w tym nagraniu?"),
    "duration": ("How long do you want this practice recording to be?", "Ile ma trwać Twoje nagranie próbne?"),
    "feeling": ("How do you feel about recording this?", "Jak się czujesz na myśl o tym nagraniu?"),
    "deadline": ("Do you have a date in mind for this recording?", "Czy masz już termin tego nagrania?"),
    "readiness": _SOLO_READINESS_QUESTION,
    "readiness_after": _SOLO_READINESS_QUESTION,
}
_NO_DATE = {"no date yet", "i don t have a date yet", "there s no deadline", "there is no deadline", "i have no deadline",
            "no deadline", "nie mam terminu", "nie mam ustalonego terminu", "nie ma terminu"}
_OWN_EVENT_FRAME = re.compile(
    r"\b(?:(?:i (?:ll|will|m|am)|we (?:ll|will|re|are)) (?:going to )?(?:be )?"
    r"(?:present(?:ing)?|speak(?:ing)?|talk(?:ing)?|giv(?:e|ing)|lead(?:ing)?|meet(?:ing)?|do(?:ing)?|go(?:ing)?|(?=on stage))"
    r"|(?:i|we) have|(?:my|our) (?:talk|presentation|pitch|speech|consultation|call)"
    r"|(?:it (?:s|is|will be)|to bedzie) (?=(?:an? )?(?:online|virtual|on stage|on zoom|na scenie|"
    r"webinar|consultation|konsultacj|prezentacj\w* online))"
    r"|(?:bede|bedziemy)(?: (?:mowic|prezentowac|przemawiac|prowadzic))?"
    r"|mam|mamy|poprowadze|prezentuje|wystapie|opowiem|moja prezentacja|moje wystapienie)\b"
)
_ONE_ON_ONE = re.compile(r"\b(?:one on one|1 on 1|1 na 1|w cztery oczy|indywidualn\w* konsultacj\w*)\b")
_STAGE = re.compile(r"\b(?:on (?:a |the )?stage|na scenie)\b")
_CONSULTATION = re.compile(r"\b(?:consultation|konsultacj\w*)\b")
_REMOTE = re.compile(r"\b(?:online|virtually|webinar\w*|zdalnie|virtual (?:talk|presentation|meeting)|video (?:call|meeting)|"
                     r"zdaln\w* (?:spotkani\w*|prezentacj\w*)|(?:on|over|via|na|przez) (?:zoom|teams|google meet))\b")
_HEADCOUNT = re.compile(
    r"\b(?:\d+|few|several|dozen|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|"
    r"kilka|kilku|kilkadziesiat|kilkanascie|dwie|trzy|cztery|piec|dziesiec|dwadziescia) "
    r"(?:people|attendees|listeners|participants|colleagues|students|osob\w*|uczestni\w*|sluchacz\w*)\b"
)
_ATTENDANCE = re.compile(r"\b(?:there (?:will|should|might) be|i (?:expect|m expecting)|join\w*|attend\w*|"
                         r"spodziewam sie|dolacz\w*|wezmi\w* udzial)\b")
_CAMERAS = re.compile(r"\bcameras? (?:\w+ )?(?:on|off)\b|\b(?:wlaczon\w*|wylaczon\w*) kamer\w*\b"
                      r"|\bkamer\w* (?:\w+ )?(?:wlaczon\w*|wylaczon\w*)\b")
_TOPIC_OR_NEGATION = re.compile(r"\b(?:about|dotyczy|o|not|nie|who|ktorzy|ktore)\b")
_AUDIENCE_STATED = re.compile(
    r"\b(?:my audience (?:is|will be)|i(?:['’](?:ll|m)| (?:will|am)) (?:be )?"
    r"(?:speak(?:ing)?|talk(?:ing)?|present(?:ing)?) to|moja publiczność to|będą mnie słuchać|"
    r"będę mówić do) +([^.!?\n]{2,120})", re.I,
)
_SOLO_SPEECH = re.compile(
    r"\b(?:i (?:ll|will|m|am) (?:going to )?(?:be )?(?:just )?"
    r"(?:talk(?:ing)?|speak(?:ing)?|record(?:ing)?(?: (?:this|it|myself))?|practi[cs](?:e|ing)|rehears(?:e|ing))"
    r" (?:just |only )?(?:(?:to|for) myself|on my own)|"
    r"(?:bede (?:mowic|nagrywac|cwiczyc)|mowie|nagrywam|cwicze) (?:tylko )?(?:(?:dla|do) siebie|w pojedynke))\b"
)
_AUDIENCE_END = re.compile(
    r",?\s+(?:about|o|on (?:zoom|teams)|na teams|na zoomie|(?:and )?my goal|(?:and )?i (?:want|feel)|"
    r"and (?:sitting|standing|recording)|(?:i )?moim celem|(?:i )?chcę)\b", re.I,
)
_GOAL_STATED = re.compile(
    r"\b(?:my goal is|i want them to|i (?:just |still |really )?want to(?= (?:practi[cs]e|improve|sound|work on|express)\b)|"
    r"moim celem jest|chcę,? żeby|chcę(?: po prostu)?(?= (?:przećwiczyć|poprawić|brzmieć|wyrażać)\b)) +"
    r"([^.!?\n]{2,140})", re.I,
)
_FEELING_STATED = re.compile(
    r"\b(?:i feel|czuję się) +([^.!?\n]{2,120})|\b(i(?:['’]m| am) (?:nervous|worried|excited|confident)\b[^.!?\n]*)",
    re.I,
)
_DEMAND = re.compile(r"\b(?:i(?:['’]m| am) worried about|the hardest part is|what worries me is|"
                     r"martwię się|najtrudniejsze jest) +([^.!?\n]{2,130})", re.I)
_RESOURCE = re.compile(r"\b(i (?:can draw on|have rehearsed|know the|know my|can rely on) [^.!?\n]{2,130}|"
                       r"(?:mogę się oprzeć na|znam|przećwiczyłem|przećwiczyłam) [^.!?\n]{2,130})", re.I)
_CORRECTION = re.compile(r"^(?:actually|correction|i meant|wlasciwie|jednak|poprawka|chodzilo mi o)\b")
_SIDE_QUESTION = re.compile(r"^(?:how (?:can|do|does|should|will|long|many)|what (?:is|are|should|does|do)|"
                            r"can (?:i|you)|could (?:i|you)|where (?:can|do|is)|do i|why|"
                            r"jak (?:mam|moge|dziala|dlugo)|czy (?:moge|masz|mam|musze)|co (?:to|zapisal\w*)|gdzie|dlaczego)\b")
_ASK_SOUND = re.compile(r"\b(?:how (?:do|did) i sound|how (?:is|was) my (?:voice|delivery)|"
                        r"jak brzmie|jak brzmial\w*|ocen (?:moj glos|moje tempo))\b")
_INTRO_ACK = {"hi", "hey", "hello", "hi there", "czesc", "hej", "hejs", "dzien dobry", "ok", "okay", "tak", "yes"}
_NO_SLIDES = {"i don t have slides", "i m not using slides", "without slides", "no slides", "bez slajdow", "nie mam slajdow"}


def _copy(lines: tuple[str, str], language: str) -> str:
    return lines[language == "pl"]


def _audience_question(sentences: list[str], language: str, *, setting: str | None = None) -> str:
    spoken = [normalize(sentence) for sentence in sentences]
    # Match the speaker's own event, so the subject of their talk doesn't become its format.
    settings = _event_settings(sentences)
    setting = setting or _speaking_setting(settings)
    if setting == "one_on_one":
        return _copy(("Who will you be speaking with?", "Z kim będziesz rozmawiać?"), language)
    if setting == "online":
        attendance = [sentence for sentence in spoken if _ATTENDANCE.search(sentence)]
        if not any(_HEADCOUNT.search(sentence) for sentence in (*settings, *attendance)):
            return _copy(("Roughly how many people will join live?", "Ile osób mniej więcej dołączy na żywo?"), language)
        if not any(_CAMERAS.search(sentence) for sentence in spoken):
            return _copy(("How many do you expect to have their cameras on?",
                          "Jak myślisz, ile osób włączy kamerę?"), language)
        return _copy(("Who’s joining online?", "Kto dołączy do spotkania?"), language)
    if setting == "stage":
        return _copy(("Who will be in the audience?", "Kto będzie na widowni?"), language)
    if setting == "consultation":
        return _copy(("Who will be in the room for the consultation?", "Z kim będziesz na konsultacji?"), language)
    return _copy(_QUESTIONS["audience"], language)


def _event_settings(sentences: list[str]) -> list[str]:
    # Keep clause breaks from transcripts so a stage phrase can end at a comma.
    spoken = [" , ".join(normalize(clause) for clause in re.split(r"[,;]", sentence)) for sentence in sentences]
    return [_TOPIC_OR_NEGATION.split(sentence[event.start():], maxsplit=1)[0].strip()
            for sentence in spoken if (event := _OWN_EVENT_FRAME.search(sentence))]


def _speaking_setting(settings: list[str]) -> str | None:
    for kind, cue in (("one_on_one", _ONE_ON_ONE), ("online", _REMOTE), ("stage", _STAGE), ("consultation", _CONSULTATION)):
        if any(cue.search(setting) for setting in settings):
            return kind
    return None


def introduction_pending(saved: dict) -> bool:
    return saved.get("introduction") is True and not saved.get("coaching_started")


def _open_completed_introduction(setup: dict) -> dict:
    """A finished Introduction enters Coaching, including signed replies from older clients."""
    if setup.get("step") == "ready" and introduction_pending(setup):
        return {**setup, "step": "practice", "coaching_started": True}
    return setup


def initial_introduction(language: str) -> dict:
    return {"introduction": True, "step": "topic", "language": language}


def seed_introduction(database, user: str, chat_id: str, language: str) -> None:
    from services.chat_query import persist_chat_turn

    reply = _prompt(initial_introduction(language), chat_id, language, datetime.now(timezone.utc))
    turn = str(uuid5(NAMESPACE_URL, f"willpowerlab:chat:{chat_id}:introduction"))
    persist_chat_turn(database, user, "", reply["answer"], user_client_id=turn,
                      intent="speaking_coach", row_metadata=reply["row_metadata"], scope_metadata={"chat_id": chat_id})


def recording_request(question: str) -> str | None:
    """A deliberate recording request. Advice about practising stays in chat."""
    words = _COURTESY.sub("", normalize(question)).strip()
    if _TAKE_REQUEST.fullmatch(words):
        return "take"
    if _SHORT_REQUEST.fullmatch(words):
        return "short"
    return "mic" if _MIC_REQUEST.fullmatch(words) else None


def practice_invitation(saved: dict, chat_id: str, language: str) -> dict:
    return _prompt({**saved, "step": "practice", "language": language, "open_deadline": False,
                    "rehearsal_offer": False}, chat_id, language, datetime.now(timezone.utc))


def short_mic_invitation(language: str) -> dict:
    return {"answer": _copy(_MIC_PROMPT, language), "row_metadata": {"chat_recording_ready": True}}


def deadline_hint(question: str) -> dict:
    """Suggest picker fields. Only an explicit picker save sets the deadline."""
    words = normalize(question).split()
    hint: dict[str, Any] = {}
    if day := re.search(r"\b\d{4}-\d{2}-\d{2}\b", question):
        hint["day"] = day[0]
    elif any(word in ("tomorrow", "jutro") for word in words):
        hint["days_from_today"] = 1
    elif any(word in ("today", "dzis", "dzisiaj") for word in words):
        hint["days_from_today"] = 0
    else:
        for index, names in enumerate(_WEEKDAYS):
            if any(name in words for name in names):
                hint["weekday"] = index
                hint["next_week"] = "next" in words or "przyszly" in words or "przyszla" in words
                break
    if clock := _CLOCK.search(question):
        hour = int(clock[1])
        minutes = int(clock[2] or 0)
        if clock[3] and 1 <= hour <= 12:
            hour = hour % 12 + (12 if clock[3].lower() == "p" else 0)
        elif not clock[2] and hour < 13:
            return hint
        if hour < 24 and minutes < 60:
            hint["time"] = f"{hour:02d}:{minutes:02d}"
    return hint


def mentions_speaking_event(question: str) -> bool:
    words = normalize(question)
    if re.search(r"\b(?:had|yesterday|last week|mialem|mialam|wczoraj)\b", words):
        return False
    return bool(_EVENT.search(words))


def parse_deadline(text: str, now: datetime) -> dict | None:
    """Accept an exact date or an unambiguous local wall time with its zone."""
    if not (match := _DATE.fullmatch(text)):
        return None
    day, time, zone_name = match.groups()
    try:
        wall = datetime.fromisoformat(f"{day}T{time}" if time else day)
        if not time:
            return {"day": day} if wall.date() >= (now - timedelta(hours=14)).date() else None
        zone = ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError):
        return None
    instants = {wall.replace(tzinfo=zone, fold=fold).astimezone(timezone.utc) for fold in (0, 1)}
    valid = [instant for instant in instants if instant.astimezone(zone).replace(tzinfo=None) == wall]
    if len(valid) != 1 or valid[0] <= now:
        return None
    return {"day": day, "time": time, "zone": zone_name, "starts_at": valid[0].isoformat()}


def mode(setup: dict, now: datetime, *, has_take: bool = False) -> str:
    """The time window is based on a confirmed instant, never a date alone."""
    if introduction_pending(setup):
        return "introduction"
    saved = setup.get("deadline") or {}
    if isinstance(saved.get("starts_at"), str):
        try:
            until = datetime.fromisoformat(saved["starts_at"]) - now
        except (ValueError, TypeError):
            until = timedelta(0)
        if timedelta(0) < until <= timedelta(minutes=15):
            return "calendar15"
    if has_take or setup.get("coaching_started") or setup.get("editing_deadline") or setup.get("step") == "practice":
        return "coaching"
    return "introduction"


def coaching_context(setup: dict) -> dict:
    details = {key: setup[key] for key in (*INTRO_FIELDS, "slides", "demand", "resource") if setup.get(key)}
    if setup.get("no_duration_limit") and not details.get("duration"):
        details["duration_status"] = "no_fixed_time"
    if isinstance(deadline := details.get("deadline"), dict):
        details["deadline"] = {key: deadline[key] for key in ("day", "time", "zone") if deadline.get(key)}
    return details


def recording_topic(setup: dict) -> str:
    return intro_answers.short_topic(setup.get("topic_label") or setup.get("topic"))


def name_chat_from_answer(database, user_id: str, chat_id: str | None, metadata: dict) -> str | None:
    if not chat_id or metadata.get(SCOPE) != chat_id or not isinstance(setup := metadata.get(META), dict):
        return None
    from services.own_chats import title_if_unnamed

    return title_if_unnamed(database, user_id, chat_id, recording_topic(setup))


def context_line(setup: dict) -> str:
    details = coaching_context(setup)
    return "The speaker's saved talk details, quoted as context only: " + json.dumps(details, ensure_ascii=False)


def requests_entry(question: str, history: list[dict], saved: dict) -> bool:
    words = normalize(question)
    return words in (BEGIN | EDIT | REHEARSAL) or not saved and bool(upcoming_talk(question, history))


def project_update(question: str, setup: dict) -> bool:
    words = normalize(question)
    return mentions_speaking_event(question) or words in (EDIT | REHEARSAL | SKIP_REHEARSAL) or bool(setup and (_DATE.fullmatch(question.strip()) or
                                            setup.get("step") in ("deadline", "ready") and words in CONTINUE | LATER))


def load(database: Any, user: str, chat_id: str | None) -> dict:
    """A durable lookup independent of the visible history page."""
    from services.chat_practice import signed_talk_setup

    read = getattr(database, "get_speaking_setup_rows", None)
    if not chat_id or not callable(read):
        return {}
    for row in read(user, chat_id):
        if setup := signed_talk_setup(row, user, chat_id):
            return _open_completed_introduction(setup)
    return {}


def with_mode(reply: tuple[dict, str], saved: dict, *, has_take: bool = False) -> tuple[dict, str]:
    if not saved and not has_take:
        return reply
    payload, intent = reply
    metadata = dict(payload.get("row_metadata") or {})
    if META not in metadata:
        metadata["coaching_mode"] = mode(saved, datetime.now(timezone.utc), has_take=has_take)
    return {**payload, "row_metadata": metadata}, intent


def spoken_intro(database, user: str, turn: str | None, question: str, context,
                 chat_id: str | None, saved: dict, rows, *, on_intro=None) -> dict | None:
    step = saved.get("step")
    fields = context if isinstance(context, dict) else {}
    first_intro = step is None and fields.get("speaking_setup_intro") is True
    if not chat_id or not turn or fields.get("review_focus") or fields.get("clip_reference") == "selected":
        return None
    if step not in INTRO_FIELDS and not introduction_pending(saved) and not (first_intro or mentions_speaking_event(question)):
        return None
    from services.chat_voice_reference import resolve

    reference = resolve(database, user, turn, "How do I sound?" if saved.get("listen_for_delivery") else question, rows=rows)
    if not reference or not reference.current_recording or not reference.evidence:
        return None
    words = str(reference.evidence.get("transcript") or "").strip()
    if not words:
        return None
    language = resolve_content_language(typed_message=words, fallback=reference.evidence.get("language"))
    if introduction_pending(saved):
        if on_intro:
            return on_intro(words, language, reference)
        return introduction_reply(words, chat_id, saved, language, slides=fields.get("speaking_setup_slides"), turn=turn)
    if first_intro and not (mentions_speaking_event(words) and deadline_hint(words)):
        return _advance(saved, "topic", words, chat_id, language, datetime.now(timezone.utc))
    return respond(words, [], chat_id, {**saved, "language": language} if step == "topic" else saved, language)


def _setup_question(setup: dict, step: str, language: str) -> tuple[dict, str, list[str]]:
    actions: list[str] = []
    questions = _SOLO_QUESTIONS if setup.get("setting") == "solo" else {}
    answer = _copy(questions.get(step, _QUESTIONS[step]), language)
    if step == "topic" and introduction_pending(setup) and setup.get("presentation_attached"):
        answer = _copy(_SLIDES_TOPIC, language)
    elif step == "audience" and introduction_pending(setup) and setup.get("topic"):
        answer = _audience_question(re.split(r"(?<=[.!?])\s+", setup["topic"]), language,
                                    setting=setup.get("setting"))
    elif step == "format" and setup.get("describe_format"):
        answer = _copy(("How would you describe the kind of talk you’re preparing?",
                        "Jak opiszesz rodzaj wystąpienia, do którego się przygotowujesz?"), language)
    elif step == "duration" and _offer_slides(setup):
        setup = {**setup, "offered_slides": True}
        answer += " " + _copy(("If you’re using slides, you can add them with the paperclip.",
                              "Jeśli masz slajdy, możesz dodać je przez spinacz."), language)
    if step == "deadline":
        actions = ["pick_talk_deadline"]
        hint = setup.get("deadline_hint") or {}
        if setup.get("open_deadline") and any(key in hint for key in ("day", "weekday", "days_from_today")):
            answer = _copy(("Can you confirm the date in the calendar?", "Czy możesz potwierdzić termin w kalendarzu?"), language)
    return setup, answer, actions


def _legacy_deadline_copy(setup: dict, step: str, language: str, answer: str,
                          actions: list[str]) -> tuple[str, list[str]]:
    if step in ("ready", "practice") and not introduction_pending(setup) and (deadline := setup.get("deadline")):
        when = " ".join(deadline[key] for key in ("day", "time", "zone") if key in deadline)
        if step == "ready" or setup.get("editing_deadline"):
            answer = _copy(("I saved your speaking date.", "Zapisałem termin wystąpienia."), language) + f" {when}"
        if setup.get("rehearsal_offer"):
            answer += " " + _copy(("Want a quick rehearsal to ease into your talk?",
                                   "Chcesz krótką próbę, żeby spokojniej wejść w wystąpienie?"), language)
            actions = ["calendar15_rehearsal"]
    return answer, actions


def _prompt(setup: dict, chat_id: str, language: str, now: datetime, *, finished_by_choice: bool = False) -> dict:
    previous_step = setup["step"]
    setup = _open_completed_introduction(setup)
    step = setup["step"]
    if not setup.get("topic_label") and (label := recording_topic(setup)):
        setup = {**setup, "topic_label": label}
    actions: list[str] = []
    if step in INTRO_FIELDS or step == "readiness_after":
        setup, answer, actions = _setup_question(setup, step, language)
    elif step == "ready":
        answer = _copy(("Setup is ready.", "Wszystko gotowe do ćwiczeń."), language)
        actions = ["continue_to_practice"]
    elif step == "rehearsal":
        answer = _copy(("Want a two-minute rehearsal before your talk?", "Chcesz krótką próbę przed wystąpieniem?"), language)
        actions = ["calendar15_rehearsal"]
    else:
        missing = any(not setup.get(field) for field in FIELDS)
        answer = _copy(_MIC_PROMPT, language)
        if setup.get("coaching_started") and (focus := _first_practice_focus(setup, language)):
            answer = f"{focus} {answer}"
        elif missing and finished_by_choice:
            answer += " " + _copy(("A little more context would help me tailor the feedback.",
                                   "Więcej szczegółów pomoże mi lepiej dopasować uwagi."), language)
        actions = ["start_first_recording"]
    answer, actions = _legacy_deadline_copy(setup, step, language, answer, actions)
    if step != "deadline":
        setup = {key: value for key, value in setup.items() if key != "editing_deadline"}
    metadata: dict = {META: setup, SCOPE: chat_id, "coaching_mode": mode(setup, now)}
    if previous_step == "ready" and step == "practice":
        summary = _copy(("Introduction complete. Here’s what I’ll use to guide your practice.",
                         "Wprowadzenie gotowe. To pomoże mi poprowadzić trening."), language)
        answer = f"{summary}\n\n{answer}"
        metadata["introduction_completed"] = True
    if not (step == "format" and setup.get("describe_format")) and (choices := intro_answers.choices(step, language)):
        metadata["speaking_choices"] = choices
    if actions == ["start_first_recording"]:
        metadata["chat_recording_ready"] = "take"
    return {"answer": answer, "suggested_actions": actions, "row_metadata": metadata}


def _advance(saved: dict, field: str, text: str, chat_id: str, language: str, now: datetime) -> dict:
    text = " ".join(text.split())
    sentences = [sentence for sentence in re.split(r"(?<=[.!?])\s+", text) if "?" not in sentence]
    facts = _literal_details(" ".join(sentences), sentences)
    facts.setdefault(field, text[:240])
    data = {**saved, "language": language}
    _remember_intro_facts(data, facts, text, None)
    remaining = FIELDS[FIELDS.index(field) + 1:]
    next_step = next((name for name in remaining if not data.get(name) and not (
        name == "deadline" and data.get("deadline_deferred")
    )), "ready")
    reply = _prompt({**data, "step": next_step}, chat_id, language, now)
    if field == "topic" and next_step == "audience":
        reply["answer"] = _audience_question(sentences, language, setting=data.get("setting"))
    return reply


def _introduction_next(saved: dict) -> str:
    handled = {"readiness": "readiness_before" in saved, "duration": "duration" in saved,
               "deadline": bool(saved.get("deadline") or saved.get("deadline_deferred"))}
    return next((field for field in INTRO_FIELDS if not handled.get(field, bool(saved.get(field)))), "ready")


def _offer_slides(setup: dict) -> bool:
    return not setup.get("presentation_attached") and not setup.get("offered_slides") and bool(re.search(
        r"\b(?:presentations?|pitches?|deck|slides|prezentacj\w*|slajd\w*|pitch)\b",
        normalize(f"{setup.get('format', '')} {setup.get('topic', '')}"),
    ))


def _first_practice_focus(setup: dict, language: str) -> str:
    goal = normalize(str(setup.get("goal") or ""))
    moment = normalize(str(setup.get("format") or ""))
    if re.search(r"\b(?:approve|decide|agree|accept|commit|zatwierdz\w*|zdecyd\w*|zgodz\w*)\b", goal):
        return _copy(("Start with the decision you’re asking them to make.",
                      "Zacznij od decyzji, o którą prosisz słuchaczy."), language)
    if moment in ("questions and answers", "pytania i odpowiedzi"):
        return _copy(("Start with your answer to the first question you expect.",
                      "Zacznij od odpowiedzi na pytanie, którego się spodziewasz."), language)
    if setup.get("setting") in {"one_on_one", "consultation"} or re.search(r"\b(?:conversation|rozmow\w*)\b", moment):
        return _copy(("Start with what you’ll say before you invite their first question.",
                      "Zacznij od tego, co powiesz przed pierwszym pytaniem słuchaczy."), language)
    if setup.get("format"):
        return _copy(("Start with the point you want your listeners to take away.",
                      "Zacznij od myśli, którą słuchacze mają zapamiętać."), language)
    return ""


def _literal_details(text: str, sentences: list[str]) -> dict:
    facts: dict[str, Any] = {}
    if setting := _speaking_setting(_event_settings(sentences)):
        facts["setting"] = setting
    if match := _AUDIENCE_STATED.search(text):
        audience = _AUDIENCE_END.split(match[1], maxsplit=1)[0].strip()
        if normalize(audience) not in {"", "them", "you", "people", "an audience", "nich", "was", "ludzi"}:
            facts["audience"] = audience
    if solo := _SOLO_SPEECH.search(normalize(text)):
        audience = normalize(facts.get("audience", ""))
        if not audience or re.match(r"(?:myself|siebie)\b", audience):
            facts["setting"] = "solo"
            facts["audience"] = "siebie" if re.search(r"\b(?:siebie|pojedynke)\b", solo[0]) else "myself"
    goals = [re.split(r"\s+(?:because|ponieważ)\b", match[1], maxsplit=1, flags=re.I)[0].strip()
             for match in _GOAL_STATED.finditer(text)]
    if goals:
        facts["goal"] = ". ".join(dict.fromkeys(goals))[:240]
    for field, pattern in (("feeling", _FEELING_STATED), ("demand", _DEMAND), ("resource", _RESOURCE)):
        if match := pattern.search(text):
            facts[field] = next(value for value in match.groups() if value)[:240]
    if kind := intro_answers.declared_format(text):
        facts["format"] = kind
    if duration := intro_answers.speech_duration(text):
        facts["duration"] = duration
    if any(normalize(sentence) in _NO_DATE for sentence in sentences):
        facts["deadline_deferred"] = True
    return facts


def _remember_intro_facts(data: dict, facts: dict, text: str, turn: str | None, *, topic_label: str = "") -> None:
    sources = dict(data.get("sources") or {})
    for field, value in facts.items():
        if data.get(field) is None or _CORRECTION.search(normalize(text)):
            data[field] = value
            if field == "topic":
                data["topic_label"] = topic_label or intro_answers.short_topic(value)
            quote = value if isinstance(value, str) and value in text else text
            sources[field] = {"turn": turn, "text": quote[:240]}
    if sources:
        data["sources"] = sources
    if data.get("topic") and data.get("presentation_attached"):
        data["introduced_with_slides"] = True


def _is_side_question(text: str, words: str) -> bool:
    return "?" in text or bool(_SIDE_QUESTION.search(words))


def _side_answer(words: str, data: dict, language: str, proposal: dict) -> str:
    if re.search(r"\b(?:slide[s]?|deck|presentation file|pdf|slajd\w*|zalacznik\w*|prezentacje dodac)\b", words):
        if re.search(r"\b(?:about|say|read|wczyt\w*|przeczyt\w*|temat|zawiera\w*)\b", words) and data.get("slides"):
            excerpt = next(iter(data["slides"]))[:140]
            return _copy((f"I can read this from your slides. “{excerpt}”", f"Na slajdach widzę ten fragment. „{excerpt}”"), language)
        if data.get("presentation_attached"):
            return _copy(("Your presentation is attached. You can replace it from the paperclip.",
                          "Prezentacja jest dodana. Możesz ją wymienić przez spinacz."), language)
        return _copy(("Use the paperclip to add slides if you’re using them.",
                      "Jeśli masz slajdy, możesz dodać je przez spinacz."), language)
    if re.search(r"\b(?:microphone|mic|record\w*|mikrofon\w*|nagrywa\w*|nagrac)\b", words):
        return _copy(("Tap the mic, say your answer, then tap Stop to send it.",
                      "Naciśnij mikrofon, odpowiedz i naciśnij Stop, żeby wysłać odpowiedź."), language)
    if re.search(r"\b(?:deadline|calendar|speaking date|kalendarz\w*|termin\w*)\b", words):
        return _copy(("You can save just the date, or add a time for the optional rehearsal.",
                      "Możesz zapisać samą datę albo dodać godzinę, żeby zaplanować krótką próbę."), language)
    reference = proposal.get("recall")
    if not reference and re.search(r"\b(?:did i say|did i tell you|you already know|co wiesz|co ci powiedzial\w*)\b", words):
        labels = (("topic", r"topic|temat"), ("audience", r"audience|listeners|sluchacz\w*"),
                  ("goal", r"goal|cel"), ("format", r"format|rodzaj"))
        reference = next((field for field, names in labels if re.search(rf"\b(?:{names})\b", words)), None)
    if reference and isinstance(data.get(reference), str):
        return _copy((f"You told me “{data[reference]}”.", f"Twoja odpowiedź to „{data[reference]}”."), language)
    return _copy(("Let’s keep getting the details of your talk.",
                  "Wróćmy do szczegółów Twojego wystąpienia."), language)


def _with_intro_answer(reply: dict, line: str) -> dict:
    reply["answer"] = f"{line}\n\n{reply['answer']}"
    return reply


def asks_for_delivery(question: str) -> bool:
    return bool(_ASK_SOUND.search(normalize(question)))


def _answer_pending_intro(data: dict, step: str, text: str, words: str, facts: dict) -> None:
    if step == "duration":
        accepted, duration = intro_answers.duration_answer(text)
        if accepted:
            facts["duration"] = duration
            data["no_duration_limit"] = intro_answers.has_no_limit(text)
    elif step == "readiness":
        accepted, level = intro_answers.readiness_answer(text)
        if accepted:
            facts["readiness_before"] = level
    elif step == "format":
        if words in intro_answers.MORE_FORMAT:
            data["describe_format"] = True
        else:
            facts.setdefault("format", text[:100])
    elif step not in facts:
        facts[step] = text[:240]


def _store_intro_slides(data: dict, slides: Any, attached: bool | None) -> None:
    if isinstance(slides, list):
        sections = [s.strip()[:360] for s in slides[:8] if isinstance(s, str) and s.strip()]
        data["slides"] = sections
        data["presentation_attached"] = bool(sections) if attached is None else attached
    elif attached is not None:
        data["presentation_attached"] = attached


def _requested_intro_calendar(question: str, words: str, data: dict, facts: dict, turn: str | None,
                              topic_label: str, chat_id: str, language: str, now: datetime) -> dict | None:
    hint = deadline_hint(question)
    if words in EDIT or mentions_speaking_event(question) and hint:
        text = " ".join(question.split())
        if data.get("step") == "topic" and re.search(r"\b(?:about|o temacie|dotyczy|na temat) [^\W\d_]+", words):
            facts.setdefault("topic", text[:240])
        _remember_intro_facts(data, facts, text, turn, topic_label=topic_label)
        return _prompt({**data, "step": "deadline", "deadline_hint": hint, "open_deadline": True}, chat_id, language, now)
    if words in REHEARSAL:
        return _prompt({**data, "step": "rehearsal" if data.get("deadline") else "deadline", "open_deadline": True},
                       chat_id, language, now)
    return None


def _answer_intro_deadline(question: str, words: str, data: dict, facts: dict, chat_id: str,
                           language: str, now: datetime) -> dict:
    if words in LATER | _NO_DATE | {"not yet", "jeszcze nie wiem"} or facts.get("deadline_deferred"):
        data.update(deadline_deferred=True, deadline_hint={}, open_deadline=False)
    elif deadline := parse_deadline(question.strip(), now):
        data.update(deadline=deadline, deadline_deferred=False, deadline_hint={}, open_deadline=False)
    else:
        hint = deadline_hint(question)
        return _prompt({**data, "deadline_hint": hint or data.get("deadline_hint", {}), "open_deadline": bool(hint)},
                       chat_id, language, now)
    return _prompt({**data, "step": _introduction_next(data)}, chat_id, language, now)


def _advance_introduction(data: dict, step: str, text: str, words: str, facts: dict, proposal: dict,
                          topic_label: str, turn: str | None, statements: list[str],
                          chat_id: str, language: str, now: datetime) -> dict:
    describes_other_field = bool(facts and step not in facts and (
        _CORRECTION.search(words) or step not in {"topic", "duration", "readiness"} and proposal.get("intent") != "answer"
    ))
    if not describes_other_field and proposal.get("intent") != "context_only":
        _answer_pending_intro(data, step, text, words, facts)
    _remember_intro_facts(data, facts, text, turn, topic_label=topic_label)
    next_step = _introduction_next(data)
    reply = _prompt({**data, "step": next_step}, chat_id, language, now)
    if step == "topic" and next_step == "audience":
        reply["answer"] = _audience_question(statements, language, setting=data.get("setting"))
    return reply



def _intro_recording_invitation(question: str, step: str, data: dict, chat_id: str,
                                language: str, now: datetime) -> dict | None:
    if step in INTRO_FIELDS and (recording_request(question) or asks_for_delivery(question)):
        if asks_for_delivery(question):
            data["listen_for_delivery"] = True
        reply = _prompt(data, chat_id, language, now)
        reply["answer"] = _copy(_MIC_PROMPT, language)
        reply["row_metadata"]["chat_recording_ready"] = True
        return reply
    return None


def _continue_after_side_question(words: str, data: dict, step: str, proposal: dict,
                                  chat_id: str, language: str, now: datetime) -> dict:
    if step in INTRO_FIELDS and step != "deadline":
        data["step"] = _introduction_next(data)
    line = _side_answer(words, data, language, proposal)
    reply = _prompt(data, chat_id, language, now)
    if step != data["step"]:
        return _with_intro_answer(reply, line)
    reply["answer"] = line
    return reply


def introduction_reply(question: str, chat_id: str, saved: dict, language: str, *, now: datetime | None = None,
                       slides: Any = None, attached: bool | None = None, proposal: dict | None = None,
                       turn: str | None = None) -> dict:
    """One signed conversation, with a checklist before the Coaching handoff."""
    now = now or datetime.now(timezone.utc)
    words = normalize(question)
    data = {**saved, "language": language}
    step = data["step"]
    _store_intro_slides(data, slides, attached)
    text = " ".join(question.split())
    sentences = re.split(r"(?<=[.!?])\s+", text)
    proposal = proposal or {}
    topic_label = proposal.get("topic_label", "")
    side_question = _is_side_question(question, words) or proposal.get("intent") == "side"
    statements = [sentence for sentence in sentences if "?" not in sentence]
    facts = {**(proposal.get("facts") or {}), **_literal_details(" ".join(statements), statements)}
    if reply := _requested_intro_calendar(question, words, data, facts, turn, topic_label, chat_id, language, now):
        return reply
    if invitation := _intro_recording_invitation(question, step, data, chat_id, language, now):
        return invitation
    if words in _NO_SLIDES:
        return _prompt({**data, "offered_slides": True}, chat_id, language, now)
    if side_question and words:
        _remember_intro_facts(data, facts, text, turn, topic_label=topic_label)
        return _continue_after_side_question(words, data, step, proposal, chat_id, language, now)
    if step == "deadline":
        _remember_intro_facts(data, facts, text, turn, topic_label=topic_label)
        return _answer_intro_deadline(question, words, data, facts, chat_id, language, now)
    if step == "rehearsal" and words in SKIP_REHEARSAL | FINISH_REHEARSAL:
        return _prompt({**data, "step": _introduction_next(data)}, chat_id, language, now)
    if step not in INTRO_FIELDS or not words or words in BEGIN | CONTINUE | _INTRO_ACK:
        return _prompt(data, chat_id, language, now)
    return _advance_introduction(data, step, text, words, facts, proposal, topic_label, turn, statements,
                                 chat_id, language, now)


def coaching_readiness(question: str, chat_id: str, saved: dict, language: str, *,
                       turn: str | None = None, now: datetime | None = None) -> dict | None:
    if not saved.get("coaching_started"):
        return None
    now = now or datetime.now(timezone.utc)
    words = normalize(question)
    if words in _FINISH_COACHING:
        if "readiness_after" in saved:
            return {"answer": _copy(("We’ve finished this check-in. Your practice is here whenever you need it.",
                                     "To podsumowanie jest już gotowe. Możesz wrócić do treningu w tym czacie."), language)}
        return _prompt({**saved, "step": "readiness_after"}, chat_id, language, now)
    if saved.get("step") != "readiness_after":
        return None
    accepted, level = intro_answers.readiness_answer(question)
    if not accepted:
        return None
    data = {**saved, "step": "practice"}
    _remember_intro_facts(data, {"readiness_after": level}, question, turn)
    change = intro_answers.readiness_change(saved.get("readiness_before"), level)
    data["readiness_change"] = change
    reply = _prompt(data, chat_id, language, now)
    reply["answer"] = _copy(
        ("You feel more ready than when we started. You can leave practice here.",
         "Masz teraz większe poczucie gotowości do wystąpienia. Możesz zakończyć trening."),
        language,
    ) if change == "more_ready" else _copy(
        ("Thanks for checking in. You can come back to this practice whenever you need it.",
         "Dzięki za odpowiedź. Możesz wrócić do tego treningu, kiedy zechcesz."),
        language,
    )
    reply["suggested_actions"] = []
    reply["row_metadata"].pop("chat_recording_ready", None)
    return reply


def _deadline_reply(question: str, words: str, saved: dict, chat_id: str, language: str, now: datetime) -> dict | None:
    step = saved.get("step")
    next_step = "practice" if step == "practice" or saved.get("editing_deadline") else "ready"
    if step in ("deadline", "ready", "practice") and _DATE.fullmatch(question.strip()):
        if deadline := parse_deadline(question.strip(), now):
            return _prompt({**saved, "deadline": deadline, "step": next_step, "rehearsal_offer": True,
                            "deadline_hint": {}, "open_deadline": False}, chat_id, language, now)
        return _prompt({**saved, "step": "deadline"}, chat_id, language, now) | {"answer": _copy(
            ("Choose a future date and an unambiguous time, or save just the date.",
             "Wybierz przyszły termin i jednoznaczną godzinę albo zapisz samą datę."), language)}
    if step == "deadline" and words in LATER:
        return _prompt({**saved, "step": next_step, "deadline_hint": {}, "open_deadline": False}, chat_id, language, now)
    return None


def _legacy_setup_transition(question: str, words: str, history: list[dict], saved: dict, chat_id: str,
                             language: str, now: datetime, slides: Any, hint: dict) -> dict | None:
    step = saved.get("step")
    if words in REHEARSAL:
        next_step = ("practice" if step == "practice" else "ready") if saved.get("deadline") else "deadline"
        return _prompt({**saved, "step": next_step, "language": language,
                        "open_deadline": next_step == "deadline", "rehearsal_offer": next_step != "deadline"},
                       chat_id, language, now)
    if mentions_speaking_event(question) and words not in BEGIN and (step != "topic" or hint):
        return _prompt({**saved, "step": "deadline", "language": language,
                        "editing_deadline": step == "practice", "open_deadline": True,
                        "deadline_hint": hint, "rehearsal_offer": False}, chat_id, language, now)
    if words in SKIP_REHEARSAL | FINISH_REHEARSAL and saved.get("rehearsal_offer"):
        return _prompt({**saved, "rehearsal_offer": False}, chat_id, language, now)
    if requests_entry(question, history, saved):
        if words in BEGIN and isinstance(slides, list):
            sections = [text.strip()[:360] for text in slides[:8] if isinstance(text, str) and text.strip()]
            if sections:
                saved = {**saved, "slides": sections}
        editing_deadline = words in EDIT and (saved.get("step") == "practice" or saved.get("editing_deadline"))
        next_step = "deadline" if words in EDIT else next((field for field in FIELDS if not saved.get(field)), "ready")
        return _prompt({**saved, "step": next_step, "language": language, "open_deadline": words in EDIT,
                        **({"editing_deadline": True} if editing_deadline else {})}, chat_id, language, now)
    return None


def respond(question: str, history: list[dict], chat_id: str, saved: dict, language: str,
            *, now: datetime | None = None, slides: Any = None) -> dict | None:
    """Advance only from the selected chat's pending prompt or a clear request."""
    now = now or datetime.now(timezone.utc)
    words = normalize(question)
    step = saved.get("step")
    hint = deadline_hint(question)
    if transition := _legacy_setup_transition(question, words, history, saved, chat_id, language, now, slides, hint):
        return transition
    language = saved.get("language") or language
    if reply := _deadline_reply(question, words, saved, chat_id, language, now):
        return reply
    if step in FIELDS + ("ready",) and words in CONTINUE:
        return _prompt({**saved, "step": "practice", "rehearsal_offer": False}, chat_id, language, now, finished_by_choice=True)
    if step not in FIELDS:
        return None
    if "?" in question or not words:
        return None
    if step == "deadline":
        payload = _prompt({**saved, "deadline_hint": hint, "open_deadline": bool(hint)}, chat_id, language, now)
        payload["answer"] = _copy(("Pick the date below. If you know the time, add it too.",
                                    "Wybierz datę poniżej. Jeśli znasz godzinę, też ją dodaj."), language)
        return payload
    if step == "topic":
        language = resolve_content_language(typed_message=question, fallback=language)
    return _advance(saved, step, question, chat_id, language, now)
