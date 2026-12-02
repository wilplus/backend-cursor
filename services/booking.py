"""Settle and retain human-coach bookings created before retirement."""
from __future__ import annotations

import base64
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from typing import Any, Optional
from zoneinfo import ZoneInfo

from config import Config
from services import whatsapp_notify
from services.db import db

logger = logging.getLogger(__name__)
config = Config()

BOOKING_KIND = "booking"
# The WhatsApp reminder goes 10 minutes before, with the join link (N165,
# N189). The worker's sweep (pipeline_jobs.run_sweep_loop) runs it every
# minute; a booking is due from 10 minutes before until 2 minutes before, so
# a late or missed sweep still sends the link, once.
REMINDER_BEFORE = timedelta(minutes=10)
REMINDER_WINDOW = timedelta(minutes=8)
#: A booking's own number is kept until its reminder has gone, and never past
#: an hour after its start (N233).
NUMBER_KEPT_AFTER_START = timedelta(hours=1)
class BookingError(Exception):
    """A request we refuse, with a code the frontend maps to words."""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.status = status


# ---------------------------------------------------------------- settings

def get_settings() -> dict:
    rows = (db.client.table("booking_settings").select("*").eq("id", 1)
            .limit(1).execute().data) or []
    if not rows:
        raise BookingError("NOT_SET_UP", "booking_settings has no row", 503)
    return rows[0]


def set_user_price(user_id: str, price_cents: Optional[int]) -> Optional[int]:
    """Set one person's price; None goes back to the list price."""
    if price_cents is None:
        db.client.table("booking_user_prices").delete().eq("user_id", user_id).execute()
        return None
    if not 0 <= int(price_cents) <= 10_000_000:
        raise BookingError("INVALID_INPUT", "The price must be zero or more.")
    db.client.table("booking_user_prices").upsert({
        "user_id": user_id, "price_cents": int(price_cents),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    return int(price_cents)


def _dt(value: str) -> datetime:
    d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def confirm_checkout(session_id: str) -> Optional[dict]:
    """Confirm the booking behind a paid Checkout Session. Idempotent; safe to
    call from the webhook and from the success page. Returns the booking row,
    or None when the session is not a paid booking of ours."""
    import stripe
    api_key = (getattr(config, "STRIPE_SECRET_KEY", None) or "").strip()
    if not api_key:
        return None
    stripe.api_key = api_key
    session = stripe.checkout.Session.retrieve(str(session_id))
    md = _get(session, "metadata") or {}
    booking_id = str(_get(md, "booking_id") or "")
    if _get(md, "kind") != BOOKING_KIND or not booking_id:
        return None
    rows = db.client.table("bookings").select("*").eq("id", booking_id).limit(1).execute().data or []
    if not rows:
        logger.error("booking: paid session %s names unknown booking %s", session_id, booking_id)
        return None
    row = rows[0]
    if _get(session, "payment_status") != "paid":
        return row
    if (str(_get(session, "currency") or "").lower() != row["currency"]
            or int(_get(session, "amount_total") or -1) != int(row["price_cents"])):
        logger.error("booking: amount mismatch session=%s booking=%s", session_id, booking_id)
        return row
    # Paid through a price link: that price becomes theirs. Only on the first
    # confirmation, so a reload of the success page later never undoes a
    # price the admin has since changed.
    if _get(md, "price_link") == "1" and row.get("user_id") and not row.get("confirmed_at"):
        try:
            set_user_price(str(row["user_id"]), int(row["price_cents"]))
        except Exception as e:  # the booking stands; the admin can set it by hand
            logger.error("booking: price link price not saved booking=%s: %s", booking_id, e, exc_info=True)
    return _confirm(booking_id, session_id=str(session_id))


def _confirm(booking_id: str, *, session_id: Optional[str], paid_tokens: int = 0) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    upd: dict[str, Any] = {"status": "confirmed", "confirmed_at": now}
    if session_id:
        upd["stripe_session_id"] = session_id
    # A paid hold is confirmed even if it outlived held_until: the guest paid.
    db.client.table("bookings").update(upd).eq("id", booking_id).in_("status", ["held", "cancelled"]) \
        .is_("confirmed_at", "null").execute()
    # Claim the emails exactly once, whoever gets here first.
    claimed = (db.client.table("bookings").update({"emails_sent_at": now}).eq("id", booking_id)
               .eq("status", "confirmed").is_("emails_sent_at", "null").execute().data) or []
    row = (db.client.table("bookings").select("*").eq("id", booking_id).limit(1).execute().data or [{}])[0]
    if claimed:
        try:
            send_confirmation_emails(row, paid_tokens=paid_tokens)
        except Exception as e:  # the booking stands; the host sees it in admin
            logger.error("booking: confirmation emails failed booking=%s: %s", booking_id, e, exc_info=True)
    return row


def booking_for_guest(*, session_id: str = "", booking_id: str = "") -> Optional[dict]:
    """What the success page shows. A Stripe session id is unguessable, so it
    is the guest's key; a booking id only works for a free meeting."""
    row = None
    if session_id:
        row = confirm_checkout(session_id)
    elif booking_id and re.fullmatch(r"[0-9a-f-]{36}", booking_id):
        rows = db.client.table("bookings").select("*").eq("id", booking_id) \
            .eq("price_cents", 0).limit(1).execute().data or []
        row = rows[0] if rows else None
    if not row:
        return None
    return {
        "status": row["status"], "title": row["title"], "start_at": row["start_at"],
        "end_at": row["end_at"], "guest_name": row["guest_name"], "guest_email": row["guest_email"],
        "guest_timezone": row["guest_timezone"],
        "meet_url": row["meet_url"] if row["status"] == "confirmed" else "",
        "price_cents": row["price_cents"], "currency": row["currency"],
        "list_price_cents": row.get("list_price_cents") or row["price_cents"],
        "due_cents": row.get("due_cents") or 0,
    }


def erase_for_user(user_id: str) -> dict:
    """Closing an account (founder 2026-10-15, fix 6; Privacy 3.6 §7, §9):
    a booking goes with the account, except a paid lesson's accounting
    record, which keeps only the date, the price, the currency and the
    Stripe reference; the name, the email, the WhatsApp number, the note and
    the time zone are wiped and the row no longer names the account. Called at the
    termination request with the AI voice's erase. Never raises."""
    out = {"deleted": 0, "kept_for_accounting": 0}
    if not user_id:
        return out
    try:
        rows = (db.client.table("bookings").select("id,status,price_cents,stripe_session_id")
                .eq("user_id", str(user_id)).execute().data) or []
        for row in rows:
            paid = (row.get("status") == "confirmed" and bool(row.get("stripe_session_id"))
                    and int(row.get("price_cents") or 0) > 0)
            if paid:
                db.client.table("bookings").update({
                    "guest_name": "", "guest_email": "", "note": "",
                    "guest_timezone": "UTC", "user_id": None, "guest_whatsapp": None,
                }).eq("id", row["id"]).execute()
                out["kept_for_accounting"] += 1
            else:
                db.client.table("bookings").delete().eq("id", row["id"]).execute()
                out["deleted"] += 1
    except Exception as error:  # noqa: BLE001 -- never blocks the deletion request
        logger.warning("booking: erase failed user=%s: %s", user_id, type(error).__name__,
                       exc_info=True)
    return out


def admin_bookings() -> list[dict]:
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    rows = (db.client.table("bookings")
            .select("id,start_at,end_at,status,guest_name,guest_email,guest_timezone,note,price_cents,list_price_cents,due_cents,currency,confirmed_at")
            .eq("status", "confirmed").gte("end_at", since).order("start_at").execute().data) or []
    return rows


# ------------------------------------------------------------------- emails

def money(cents: int, currency: str) -> str:
    symbols = {"usd": "$", "eur": "€", "gbp": "£"}
    amount = f"{cents / 100:,.2f}".replace(".00", "")
    sym = symbols.get(currency.lower())
    return f"{sym}{amount}" if sym else f"{amount} {currency.upper()}"


def _when(start: datetime, end: datetime, tz_name: str) -> str:
    tz = ZoneInfo(tz_name)
    s, e = start.astimezone(tz), end.astimezone(tz)
    city = tz_name.split("/")[-1].replace("_", " ")
    return (f"{s:%A, %B} {s.day}, {s.strftime('%I:%M %p').lstrip('0')}"
            f" – {e.strftime('%I:%M %p').lstrip('0')} ({city} time)")


def _ics_text(value: str) -> str:
    return (value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n"))


def build_invite(row: dict, *, organizer_email: str, host_email: str, host_name: str,
                 publish: bool = False) -> str:
    """An iCalendar REQUEST both mail apps (Proton, Gmail, Apple, Outlook)
    offer to add to the calendar. `publish` makes the host's own copy: a
    plain event with no organizer or attendees, because Proton refuses
    ("Invalid response") an invitation whose organizer is one of the
    reader's own addresses."""
    fmt = "%Y%m%dT%H%M%SZ"
    start, end = _dt(row["start_at"]), _dt(row["end_at"])
    desc = f"Join on Google Meet: {row['meet_url']}\n\nTo cancel or move, reply to the confirmation email."
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//WillpowerLab//Booking//EN",
        "CALSCALE:GREGORIAN", f"METHOD:{'PUBLISH' if publish else 'REQUEST'}", "BEGIN:VEVENT",
        f"UID:booking-{row['id']}@willpowerlab.com",
        f"DTSTAMP:{datetime.now(timezone.utc).strftime(fmt)}",
        f"DTSTART:{start.astimezone(timezone.utc).strftime(fmt)}",
        f"DTEND:{end.astimezone(timezone.utc).strftime(fmt)}",
        f"SUMMARY:{_ics_text(row['title'] + ' with ' + host_name + ' & ' + row['guest_name'])}",
        f"DESCRIPTION:{_ics_text(desc)}",
        f"LOCATION:{_ics_text(row['meet_url'])}",
        f"URL:{row['meet_url']}",
        *([] if publish else [
            f"ORGANIZER;CN={_ics_text(host_name)}:mailto:{organizer_email}",
            f"ATTENDEE;CN={_ics_text(host_name)};ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{host_email}",
            f"ATTENDEE;CN={_ics_text(row['guest_name'])};ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:{row['guest_email']}",
        ]),
        "SEQUENCE:0", "STATUS:CONFIRMED", "TRANSP:OPAQUE",
        "BEGIN:VALARM", "TRIGGER:-PT1H", "ACTION:DISPLAY",
        f"DESCRIPTION:{_ics_text(row['title'])} in 1 hour", "END:VALARM",
        "END:VEVENT", "END:VCALENDAR",
    ]
    return "".join(_fold(line) + "\r\n" for line in lines)


def _fold(line: str) -> str:
    """RFC 5545: lines longer than 75 octets continue on a line starting
    with a space."""
    out: list[str] = []
    cur = b""
    for ch in line:
        enc = ch.encode("utf-8")
        if len(cur) + len(enc) > (75 if not out else 74):
            out.append(cur.decode("utf-8"))
            cur = b""
        cur += enc
    out.append(cur.decode("utf-8"))
    return "\r\n ".join(out)


def _email_html(paragraphs: list[str]) -> str:
    body = "".join(f'<p style="margin:0 0 14px">{p}</p>' for p in paragraphs)
    return ('<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
            f'font-size:15px;line-height:1.5;color:#141414;max-width:520px">{body}</div>')


def send_confirmation_emails(row: dict, *, paid_tokens: int = 0) -> None:
    from services.email_service import send_email_resend

    s = get_settings()
    host_email = (config.ADMIN_EMAIL or "artur@willonski.com").strip()
    organizer = parseaddr(config.RESEND_FROM_EMAIL or "")[1] or host_email
    invite = build_invite(row, organizer_email=organizer, host_email=host_email, host_name=s["host_name"])
    attachment = [{
        "filename": "invite.ics",
        "content": base64.b64encode(invite.encode("utf-8")).decode("ascii"),
        "content_type": "text/calendar; method=REQUEST; charset=UTF-8",
    }]
    own = build_invite(row, organizer_email=organizer, host_email=host_email,
                       host_name=s["host_name"], publish=True)
    host_attachment = [{
        "filename": "booking.ics",
        "content": base64.b64encode(own.encode("utf-8")).decode("ascii"),
        "content_type": "text/calendar; method=PUBLISH; charset=UTF-8",
    }]
    due = int(row.get("due_cents") or 0)
    from services.token_prices import display_unit
    paid = (f"Paid with {paid_tokens // display_unit():,} tokens." if paid_tokens
            else f"To be paid {money(due, row['currency'])}." if due and not int(row["price_cents"])
            else "No price (link without a price)." if row.get("list_price_cents") == 0
            else f"Paid {money(int(row['price_cents']), row['currency'])}.")
    start, end = _dt(row["start_at"]), _dt(row["end_at"])
    e = html.escape
    meet = e(row["meet_url"])
    meet_link = f'<a href="{meet}">{meet}</a>'
    first = e(row["guest_name"].split(" ")[0])
    guest_tz = row.get("guest_timezone") or "UTC"
    gs = start.astimezone(ZoneInfo(guest_tz))

    send_email_resend(
        to=row["guest_email"],
        subject=f"Confirmed: {row['title']}, {gs:%a %b} {gs.day} at {gs.strftime('%I:%M %p').lstrip('0')}",
        html=_email_html([
            f"Hi {first},",
            f"You're booked: {e(row['title'])} with {e(s['host_name'])}.",
            f"<strong>{e(_when(start, end, guest_tz))}</strong>",
            f"Join on Google Meet: {meet_link}",
            "The calendar invite is attached. Need to cancel or move it? Reply to this email.",
        ]),
        headers={"Reply-To": host_email},
        attachments=attachment,
    )
    note = f"<br>Note: {e(row['note'])}" if row.get("note") else ""
    send_email_resend(
        to=host_email,
        subject=f"New booking: {row['guest_name']}, {_when(start, end, s['timezone'])}",
        html=_email_html([
            f"<strong>{e(row['guest_name'])}</strong> ({e(row['guest_email'])}) booked {e(row['title'])}.",
            f"<strong>{e(_when(start, end, s['timezone']))}</strong><br>"
            f"Their time: {e(_when(start, end, guest_tz))}",
            f"{e(paid)}{note}",
            f"Google Meet: {meet_link}",
        ]),
        headers={"Reply-To": row["guest_email"]},
        attachments=host_attachment,
    )


# ----------------------------------------------------------------- WhatsApp

# A booking with a WhatsApp number gets one WhatsApp: the join link 10
# minutes before (founder 2026-10-26, N165, N189). The booking form asks for
# no number (N207): the reminder goes to the number saved on the account, and
# a booking made before keeps the number it carries.
# The booking is confirmed by the email with the calendar invite only; the
# WhatsApp "You're booked" went (N189 item 3). The reminder's words (N200):
# Meta's template carries them with the Meet link as {{1}}; this is the
# plain-text fallback.
WHATSAPP_REMINDER = "Your coaching session starts in 10 minutes. Join here: {meet} See you there."


def _reminder_number(row: dict) -> Optional[str]:
    """Where a booking's reminder goes: the number the booking carries (made
    before N207), else the number saved on the account, once the privacy
    version names the reminder (BOOKING_WHATSAPP_TO_ACCOUNT); else None."""
    if row.get("guest_whatsapp"):
        return str(row["guest_whatsapp"])
    if not (config.BOOKING_WHATSAPP_TO_ACCOUNT and row.get("user_id")):
        return None
    return whatsapp_notify.whatsapp_state(db, str(row["user_id"])).get("phone")


def forget_past_booking_numbers(now: Optional[datetime] = None) -> int:
    """Clear the number a booking carries (made before N207) once its start is
    more than an hour past, reminded or not, so no booking keeps a number it
    no longer needs (N233). The account's own number is not touched. Runs in
    the worker's minute sweep whether WhatsApp is on or off."""
    now = now or datetime.now(timezone.utc)
    cleared = (db.client.table("bookings").update({"guest_whatsapp": None})
               .not_.is_("guest_whatsapp", "null")
               .lt("start_at", (now - NUMBER_KEPT_AFTER_START).isoformat())
               .execute().data) or []
    return len(cleared)


def send_whatsapp_reminders(now: Optional[datetime] = None) -> dict:
    """The reminder 10 minutes before, on WhatsApp, with the join link, for
    every confirmed booking with a number (``_reminder_number``), from the
    worker's sweep every minute. Each booking is claimed before its message
    goes, so two sweeps at once send it once; a message Meta refuses is given
    back for the next sweep to try."""
    out = {"due": 0, "sent": 0}
    if not config.WHATSAPP_NOTIFICATIONS:
        return out
    now = now or datetime.now(timezone.utc)
    rows = (db.client.table("bookings").select("id,user_id,start_at,guest_whatsapp,meet_url")
            .eq("status", "confirmed").is_("whatsapp_reminder_sent_at", "null")
            .gt("start_at", (now + REMINDER_BEFORE - REMINDER_WINDOW).isoformat())
            .lte("start_at", (now + REMINDER_BEFORE).isoformat())
            .execute().data) or []
    for row in rows:
        to = _reminder_number(row)
        if not to:
            continue
        out["due"] += 1
        claimed = (db.client.table("bookings").update({"whatsapp_reminder_sent_at": now.isoformat()})
                   .eq("id", row["id"]).is_("whatsapp_reminder_sent_at", "null").execute().data) or []
        if not claimed:
            continue
        try:
            sent = whatsapp_notify.send_template(
                to, config=config,
                template=config.WHATSAPP_BOOKING_REMINDER_TEMPLATE, params=[row["meet_url"]],
                text=WHATSAPP_REMINDER.format(meet=row["meet_url"]))
        except Exception as e:  # noqa: BLE001 -- given back; the next run tries again
            db.client.table("bookings").update({"whatsapp_reminder_sent_at": None}).eq("id", row["id"]).execute()
            logger.warning("booking: WhatsApp reminder failed booking=%s: %s", row["id"], type(e).__name__)
            continue
        if sent:
            out["sent"] += 1
            _forget_number(row)
    return out


def _forget_number(row: dict) -> None:
    """Its one message has gone: the booking forgets the number it carries
    (N233). Outside the send's try, so a failed write never gives the
    reminder back to be sent twice; forget_past_booking_numbers clears it
    an hour after the start anyway."""
    if not row.get("guest_whatsapp"):
        return
    try:
        db.client.table("bookings").update({"guest_whatsapp": None}).eq("id", row["id"]).execute()
    except Exception as e:  # noqa: BLE001 -- the past-booking sweep clears it later
        logger.warning("booking: could not clear the number booking=%s: %s", row["id"], type(e).__name__)
