"""WhatsApp: "the feedback from your coach is in" (founder 2026-10-12).

The speaker leaves a phone number in the Lounge's second footer offer (after
"Add to home screen"). Once the coach is done sharing (their word for a
Take, or their answers on moments), the speaker gets one WhatsApp message
beside the Lounge bubble (N171; when and to whom: ``coach_feedback_notice``).
It carries
no speaker content and no score (AC-9): only that feedback is in, and the
link to the app.

Storage is two columns on ``user_settings`` (0465), so the account-deletion
purge already takes the number with it.

Sent through Meta's WhatsApp Cloud API directly (no reseller). Sending is
off unless ``WHATSAPP_NOTIFICATIONS=true`` and the Meta variables are set
(config.py). It is always best-effort: a failed or skipped
message never fails the coach's save (LIVE LOOP).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import httpx

from config import Config

_log = logging.getLogger(__name__)

#: The message, as the founder worded it (2026-10-12).
COACH_FEEDBACK_IN = "The feedback from your coach is in!"

# E.164: a plus, a country code that does not start with 0, 8 to 15 digits.
_E164 = re.compile(r"^\+[1-9]\d{7,14}$")
_SEPARATORS = re.compile(r"[\s\-().]")
_GRAPH_URL = "https://graph.facebook.com/v21.0/{phone_number_id}/messages"
_TIMEOUT_SEC = 8.0


class WhatsAppRefusal(Exception):
    def __init__(self, message: str, code: str = "INVALID_INPUT", status: int = 422):
        super().__init__(message)
        self.message, self.code, self.status = message, code, status

    @property
    def body(self) -> dict:
        return {"code": self.code, "error": self.message}


def normalize_phone(raw: Any) -> str:
    """The number in E.164 (+447700900123), or WhatsAppRefusal. Spaces,
    dashes, dots and brackets are dropped; a leading 00 counts as +."""
    text = _SEPARATORS.sub("", str(raw or "").strip())
    if text.startswith("00"):
        text = "+" + text[2:]
    if not _E164.match(text):
        raise WhatsAppRefusal(
            "Enter the number with its country code, for example +44 7700 900123.")
    return text


def _settings(database: Any):
    return database.client.table("user_settings")


def whatsapp_state(database: Any, user_id: str) -> dict:
    """GET: {"phone": str|None}. A read failure reads as no number."""
    try:
        res = (_settings(database).select("whatsapp_phone")
               .eq("user_id", str(user_id)).limit(1).execute())
        row = (res.data or [{}])[0] or {}
        return {"phone": row.get("whatsapp_phone") or None}
    except Exception as e:  # noqa: BLE001 -- the offer just shows again
        _log.warning("whatsapp state read failed user=%s: %s", user_id, e)
        return {"phone": None}


def save_phone(database: Any, user_id: str, body: Any) -> dict:
    """PUT {"phone": "..."}: validate and save, stamping the opt-in time."""
    fields = body if isinstance(body, dict) else {}
    phone = normalize_phone(fields.get("phone"))
    now = datetime.now(timezone.utc).isoformat()
    _settings(database).upsert({
        "user_id": str(user_id),
        "whatsapp_phone": phone,
        "whatsapp_opted_in_at": now,
        "updated_at": now,
    }, on_conflict="user_id").execute()
    return {"phone": phone}


#: After a number is saved (founder 2026-10-15, approved in chat), word for
#: word as the Lounge's form says it (frontend WHATSAPP_COPY.saved).
SAVED = "Saved ✓ We'll message you on WhatsApp at {phone} when your coach's feedback is in."
#: A number typed in the chat waits for its code (N235): the WhatsApp
#: sign-up's words (N214 item 6), as the form's code step says them.
CHECK = "Enter the code we sent you on WhatsApp"

# A message that is only a phone number: digits with the usual separators.
_PHONE_LIKE = re.compile(r"^\+?[\d\s\-().]+$")




#: The answer to STOP (founder, N265; signed, Never 4).
STOPPED = "Done. We've stopped the WhatsApp messages."
_STOP = re.compile(r"^\s*stop[\s.!]*$", re.IGNORECASE)
#: What a reply that is not text was, in the founder's email (N265 item 2).
_KINDS = {"image": "a photo", "audio": "a voice message", "video": "a video",
          "document": "a document", "sticker": "a sticker", "location": "a location",
          "contacts": "a contact card", "reaction": "a reaction"}











def remove_phone(database: Any, user_id: str) -> dict:
    """DELETE: no more WhatsApp messages."""
    (_settings(database)
     .update({"whatsapp_phone": None, "whatsapp_opted_in_at": None,
              "updated_at": datetime.now(timezone.utc).isoformat()})
     .eq("user_id", str(user_id)).execute())
    return {"phone": None}






def send_template(to: str, *, template: str, params: list[str], text: str,
                  config: Any = None, button: Optional[str] = None) -> bool:
    """A message the business starts other than the coach's note (the
    booking's reminder, N144; the sign-in code, N214): the approved
    `template` with `params` as its body's {{1}}, {{2}}, ...; or `text` when
    no template is named, which WhatsApp only delivers within 24 hours of
    the person's last message. `button` fills the template's first button
    (an Authentication template's Copy code button carries the code). Same
    switch, number and redirect as send_whatsapp; raises on a provider
    error."""
    cfg = config or Config()

    def payload(number: str) -> dict:
        base = {"messaging_product": "whatsapp", "to": number.lstrip("+")}
        if not template:
            return {**base, "type": "text", "text": {"body": text}}
        components: list[dict] = [{"type": "body", "parameters": [
            {"type": "text", "text": p} for p in params]}]
        if button is not None:
            components.append({"type": "button", "sub_type": "url", "index": "0",
                               "parameters": [{"type": "text", "text": button}]})
        return {**base, "type": "template", "template": {
            "name": template,
            "language": {"code": cfg.WHATSAPP_TEMPLATE_LANGUAGE or "en"},
            "components": components}}

    return _deliver(to, cfg, payload)


def _deliver(to: str, cfg: Any, payload: Callable[[str], dict]) -> bool:
    if not cfg.WHATSAPP_NOTIFICATIONS:
        return False
    if not (cfg.WHATSAPP_ACCESS_TOKEN and cfg.WHATSAPP_PHONE_NUMBER_ID):
        _log.warning("whatsapp: WHATSAPP_NOTIFICATIONS is on but Meta is not configured")
        return False
    redirect = (cfg.WHATSAPP_REDIRECT_TO or "").strip()
    if redirect and not cfg.is_production:
        _log.info("whatsapp: redirecting a message to WHATSAPP_REDIRECT_TO (env=%s)", cfg.ENV)
        to = redirect
    body = payload(to)
    res = httpx.post(_GRAPH_URL.format(phone_number_id=cfg.WHATSAPP_PHONE_NUMBER_ID),
                     json=body,
                     headers={"Authorization": f"Bearer {cfg.WHATSAPP_ACCESS_TOKEN}"},
                     timeout=_TIMEOUT_SEC)
    if res.status_code >= 400:
        # Meta's own reason (code + message) so the Railway log says what to
        # fix; the request carried the token in a header, the reply never does.
        _log.warning("whatsapp: Meta refused the message status=%s error=%s",
                     res.status_code, _meta_error(res))
    res.raise_for_status()
    _log.info("whatsapp: Meta accepted the message template=%s",
              (body.get("template") or {}).get("name") or "(plain text)")
    return True


def _meta_error(res: Any) -> str:
    try:
        err = (res.json() or {}).get("error") or {}
        detail = (err.get("error_data") or {}).get("details") or ""
        return f"{err.get('code')} {err.get('message')} {detail}".strip()
    except Exception:  # noqa: BLE001 -- a log line, never a failure
        return (getattr(res, "text", "") or "")[:300]


