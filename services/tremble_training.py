"""Private tremble selection. No speaker, intervention or cause-training consumers."""
from dataclasses import dataclass, field

from services import corpus_split, tremble_rights
from services.chats import _rows, _table


def reviewed(db):
    """Page current decisions, independent of the admin UI's recent-200 limit."""
    from services.ai_page import REVIEWS
    offset, previous = 0, None
    while True:
        rows = _rows(_table(db, REVIEWS).select("take_id,moment_id")
                     .order("take_id").order("moment_id").range(offset, offset + 499))
        for row in rows:
            key = str(row["take_id"])
            if key != previous:
                yield key
                previous = key
        if len(rows) < 500:
            break
        offset += len(rows)


def authority(db, take, rights=None):
    """Only after _visible rechecks personal consent and archival state."""
    if take.get("source") == "audit_upload" and take.get("principal"):
        key = str(take["principal"])
        return key, None, corpus_split.corpus_split(key)
    if take.get("source") == "training_import" and take.get("recording_id"):
        return tremble_rights.external(db, take, rights)
    return None


@dataclass
class Decision:
    status: str
    parts: list = field(default_factory=list)
    provenance: str = "independent"
    excluded: list = field(default_factory=list)


def _assisted(first, row, split):
    """Only exact affirmative, server-recorded proposal-to-final-fragment links."""
    audit = row["fragment_review"]
    if not (row["trembling"] == first.get("answer") == audit.get("initial") == "yes"
            and first.get("version") == audit.get("version") == "phrase-timing-v1"
            and audit.get("prior_label") is first.get("prior_label") is False
            and audit.get("assisted") is True):
        return Decision("guided_or_unverified")
    if split != "train":
        return Decision("assisted_holdout")
    original = {p["id"]: p for p in first["ranges"]}
    parts = {p["id"]: p for p in row.get("fragments") or []}
    accepted, omitted = [], []
    for outcome in audit.get("ranges", []):
        proposal = original.get(outcome["id"])
        part = parts.get(outcome.get("fragment_id"))
        reason = outcome["result"]
        if reason == "accepted":
            if not proposal or not part or any(proposal[k] != outcome[k] or proposal[k] != part[k]
                                               for k in ("start_ms", "end_ms")):
                reason = "changed"
            elif part.get("cause") not in ("hard_word", "searching", "breath_and_pause"):
                reason = "uncertain"
            else:
                accepted.append(part)
                continue
        omitted.append({"id": outcome["id"], "reason": reason})
    omitted.extend({"id": key, "reason": "unverified"} for key in audit.get("added", []))
    return Decision("train_pending_audio" if accepted else "unconfirmed", accepted, "assisted", omitted)


def _receipt_matches(first, audit):
    return not (first.get("answer") not in ("yes", "no") or first.get("version") != "independent-v1" or first.get("ranges") != []
            or first.get("prior_label") is not False or not first.get("at")
            or audit.get("version") != first["version"] or audit.get("first_at") != first["at"]
            or "first_mark" not in audit or audit["first_mark"] != first.get("mark")
            or audit.get("assisted") is not False or audit.get("ranges") != []
            or audit.get("prior_label") is not False)


def _independent_reason(first: dict, label: dict) -> str | None:
    """Compare the final decision with the immutable first listen, never an editor flag."""
    audit = label.get("fragment_review") or {}
    if not _receipt_matches(first, audit):
        return "guided_or_unverified"
    if first["answer"] != label["trembling"] or audit.get("initial") != first["answer"]:
        return "changed"
    parts = label.get("fragments") or []
    mark = first.get("mark")
    if first["answer"] == "no":
        return "changed" if mark or parts or audit.get("added") != [] else None
    if not mark or not mark.get("id") or audit.get("added") != sorted(p["id"] for p in parts):
        return "mixed"
    parts = [p for p in parts if p["id"] == mark["id"]]
    if len(parts) != 1:
        return "mixed"
    if any(parts[0].get(k) != mark[k] for k in ("id", "start_ms", "end_ms")):
        return "changed"
    if audit.get("complete") is not True or parts[0].get("cause") not in ("hard_word", "searching", "breath_and_pause"):
        return "uncertain"
    return None


def selection(database, take, labels, clips, auth):
    """Metadata only, for a currently visible Take. Never supplies cause or writer targets."""
    from services.ai_page import Exclusions, TABLE, _moments, _snippet_window, training_parts
    split = auth[2]
    windows = {str(c["id"]): _snippet_window(c) for c in clips}
    independent = {k for k, row in labels.items()
                   if (row.get("fragment_review") or {}).get("version") == "independent-v1"}
    moments = _moments(database, take) if take.get("id") else []
    excluded = Exclusions(labels, moments)

    conflicts = set()
    if independent:
        first_by_id = {m["id"]: m.get("first_review") or {} for m in moments}
        seen = set()
        offset = 0
        while True:
            rows = _rows(_table(database, TABLE).select("moment_id,id,trembling,fragments,fragment_review,labeled_by")
                         .eq("take_id", str(take["id"])).order("id").range(offset, offset + 499))
            for row in rows:
                key = str(row["moment_id"])
                if key not in independent:
                    continue
                if row["id"] == labels[key]["id"]:
                    seen.add(key)
                if (first_by_id.get(key, {}).get("reviewer") != row["labeled_by"]
                        or _independent_reason(first_by_id.get(key, {}), row)):
                    conflicts.add(key)
            if len(rows) < 500:
                break
            offset += len(rows)
        conflicts.update(independent - seen)

    def reviewed_parts(key, label):
        matches = [m for m in moments if m["id"] == key]
        if len(matches) != 1:
            return Decision("guided_or_unverified")
        first = matches[0].get("first_review") or {}
        if key not in independent:
            if not matches[0].get("skipped_at"):
                decision = _assisted(first, label, split)
                if any(excluded.blocks(p["id"], p["start_ms"], p["end_ms"]) for p in decision.parts):
                    return Decision("skip_overlap")
                return decision
            return Decision("guided_or_unverified")
        reason = _independent_reason(first, label)
        if reason:
            return Decision(reason)
        if matches[0].get("skipped_at"):
            return Decision("changed")
        # An identical resave is safe. A conflicting decision followed by
        # restoring the original bounds must not reset independence.
        if key in conflicts:
            return Decision("changed")
        omitted = []
        parts = label.get("fragments") or []
        if parts:
            marked = first["mark"]["id"]
            omitted = [{"id": p["id"], "reason": "unverified"} for p in parts if p["id"] != marked]
            parts = [p for p in parts if p["id"] == marked]
        return Decision(split + "_pending_audio", parts, excluded=omitted)

    def select(key, label):
        if label.get("trembling") not in ("yes", "no"):
            return Decision("skipped")
        bounds = windows.get(key)
        if not bounds or (label.get("start_ms") is not None
                          and tuple(bounds) != (label["start_ms"], label["end_ms"])):
            return Decision("missing_clip")
        if key in excluded.partial or excluded.blocks(key, *bounds):
            return Decision("skip_overlap")
        omitted = []
        provenance = "independent"
        if label.get("fragment_review") is None:
            if auth[1] or any(m.get("first_review") for m in moments if m["id"] == key):
                return Decision("guided_or_unverified")
            # Preserve the original cause-only client and historical blind No.
            parts = list(training_parts(label, excluded))
        else:
            decision = reviewed_parts(key, label)
            if decision.status != split + "_pending_audio":
                return decision
            parts, omitted = decision.parts, decision.excluded
            provenance = decision.provenance
        parts = [p for p in parts if bounds[0] <= p["start_ms"] < p["end_ms"] <= bounds[1]
                 and not excluded.blocks(p.get("id"), p["start_ms"], p["end_ms"])]
        if label["trembling"] == "yes" and not parts:
            return Decision("missing_clip")
        return Decision(split + "_pending_audio", parts, provenance, omitted)

    return {key: select(key, row) for key, row in labels.items()}


def with_fallback(db, take, clips):
    # The admin displays one full recording if analysis returned no snippets.
    from services.ai_page import _moments, _snippet_window
    if any(_snippet_window(c) for c in clips):
        return clips
    return [dict(id="recording", start_offset_ms=0, duration_ms=m["end_ms"])
            for m in _moments(db, take) if m["id"] == "recording" and m["start_ms"] == 0]


def check(db, take_id, rights=None):
    """Offline operator check. Never claim use based on metadata alone."""
    from services.ai_page import _latest, _snippets, _visible
    take = _visible(db, take_id)
    if not take:
        return {"status": "ineligible_or_withdrawn"}
    auth = authority(db, take, rights)
    labels = _latest(db, take_id)
    if not auth:
        return {"status": "check_permissions_identity_registration_or_split"}
    clips = with_fallback(db, take, _snippets(db, take))
    decisions = selection(db, take, labels, clips, auth)
    return {key: {"status": d.status, "excluded": d.excluded, "label_id": labels[key]["id"],
                  "fragments": [p.get("id") for p in d.parts]} for key, d in decisions.items()}
