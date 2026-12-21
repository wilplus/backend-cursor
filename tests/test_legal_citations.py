"""
GUARD      Every file, line and commit cited in the counsel pack
           (legal/phase1-2026.1/ and every docs/legal/*.md) still resolves.
CATCHES    A cited path that no longer exists; a cited line past the end of
           its file or on a blank/bare comment rule; a frontend line citation
           with no commit next to it; a cited commit that is not an ancestor
           of HEAD (a squash-merge destroys branch hashes).
IF REMOVED Counsel follows a citation in a signed, immutable document and
           lands on code that does not say what the document says (2026-09-18:
           the DPIA cited services/voice_confidence.py:177, a comment rule).
           It cannot check that a line still MEANS what the document claims.
PROVES     test_every_cited_path_in_the_counsel_pack_exists
           test_every_cited_line_is_real_and_not_blank
           test_frontend_citations_name_a_commit
           test_every_cited_commit_is_reachable_from_this_branch
             (git subprocesses; skipped on a shallow clone)
"""
from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: The documents that are sent to counsel. Keep in step with the cover note.
PACK_GLOB_DIR = os.path.join("legal", "phase1-2026.1")
#: EVERY markdown file under docs/legal, not a named three.
#:
#: This was a list of three, and the engineering brief — which is not on it —
#: carried two rotted citations for exactly as long as nothing covered it. A
#: hand-maintained list of which documents get checked fails the same way a
#: hand-maintained citation does: silently, and only in the document nobody
#: remembered to add. Anything that cites a file is worth checking, so the rule
#: is the directory rather than a roster of it.
PACK_EXTRA_DIR = os.path.join("docs", "legal")

# `tsx` before `ts`: leftmost alternation would otherwise match "page.ts" out of
# "page.tsx" and report a live file as missing.
_EXT = r"(?:tsx|ts|py|sql|json|txt|sh|md|mjs)"
_CITE = re.compile(r"`([A-Za-z0-9_][A-Za-z0-9_/.-]*\." + _EXT + r")((?::\d+(?:-\d+)?)*)[^`]*`")
_LINES = re.compile(r":(\d+)(?:-(\d+))?")

# Citations into the frontend repository, which is not checked out here.
_FRONTEND = ("frontend-cursor/", "src/app/")

# These signed documents describe booking before N739 retired new meetings.
_BOOKING_CITATION_DOCS = {
    "25-privacy-terms-3.6-new-features-SIGNED-2026-10-15.md",
    "29-terms-3.7-privacy-3.8-tokens-and-what-is-live-SIGNED-2026-10-27.md",
}
_BOOKING_CITATION_REVISION = "43ff7b5e7c9314de2fd7502e9e433dd12a864dd4"


# Docs the founder removed from `docs/` on 2026-12-18: the legal documents will
# be redrafted, and nothing but them read these. The signed documents keep
# citing them; each citation is read at the last `main` that held the file.
_RETIRED_DOCS_REVISION = "ecc92fb6afe4a9a76e6792f6d489462a172a631c"
_RETIRED_DOCS = frozenset({
    "docs/AI-CONTENT-MARKING-PROPOSAL.md", "docs/LEARNING-DOORS.md",
    "docs/MEASURE-exercise-human-delayed-v1.md", "docs/PHASE1-PROCESSING-RUNBOOK.md",
    "docs/PRODUCT-LEGAL-FLOW-PLF-1.1.md", "docs/VENDOR_DPA_REGISTER.md",
})

# Code N792 removed (2026-12-11, the unused internals, second pass). The signed
# documents keep citing it; each citation is read at the last `main` that held
# the file, as the booking citations above are.
_RETIRED_REVISION = "009bc9624bf141e1dfa7a2f1496c94b7f4908da2"
# Routes the MVP removed (2026-12-18). The signed documents keep citing them;
# each citation is read at the last commit that held the file.
_MVP_RETIRED_REVISION = "e147d73084b9a604ddfc62a86bd4869d3ae8c455"
_MVP_RETIRED = frozenset({
    "routes/v2/user_account.py",
    "routes/v2/lab_recording.py",
    "routes/v2/mlc2_consent.py",
    "routes/phase2_guard.py",
    "scripts/render_doc_pdf.py",
    "scripts/report_public_coach_answer_videos.py",
    "services/acoustic_baseline.py",
    "services/acoustic_cues.py",
    "services/admin_takes.py",
    "services/ai_voice_clip.py",
    "services/ai_voice_clone.py",
    "services/booking.py",
    "services/chat_app_context.py",
    "services/chat_query.py",
    "services/coach_answer_video.py",
    "services/coach_moment_read.py",
    "services/coach_moments_queue.py",
    "services/coach_word_pairs.py",
    "services/confidence_labels.py",
    "services/confident_voice_practice.py",
    "services/detector_candidates.py",
    "services/detector_rollout.py",
    "services/elevenlabs_client.py",
    "services/error_presence_audit.py",
    "services/exercise_evaluation.py",
    "services/exercise_learned_order.py",
    "services/feedback_pairs.py",
    "services/goal_history.py",
    "services/lab_recording.py",
    "services/lab_recording_persistence.py",
    "services/lab_send.py",
    "services/llm.py",
    "services/moment_confidence.py",
    "services/part_acoustics.py",
    "services/person_asks.py",
    "services/power_phrase_ranking.py",
    "services/processing_purposes.py",
    "services/speaker_lookup.py",
    "services/speaker_memory.py",
    "services/take_sends.py",
    "services/token_account.py",
    "services/token_packages.py",
    "services/token_prices.py",
    "services/training_import.py",
    "services/verbal_cue_validation.py",
    "services/verbal_cues.py",
    "services/voice_confidence.py",
    "services/audio_storage.py",
    "services/ffmpeg_audio_extract.py",
    "services/webm_remux.py",
    "tests/test_cross_take_selection.py",
    "tests/test_phase1_compliance_contract.py",
    "tests/test_voice_confidence.py",
})
#: Files the MVP kept, whose cited lines moved. The signed pack still cites
#: the line as it stood on the last main that held the old file.
_MVP_SLIMMED = frozenset({
    "routes/v2/processing_authorization.py",
    "services/coach_video_storage.py",
})
_RETIRED = _RETIRED_DOCS | _MVP_RETIRED | frozenset({
    "services/mlc2_confidence_blind.py", "services/session_concatenation.py",
    "services/snippet_extraction.py", "services/tutor_video_url.py",
    "services/golden_evaluation.py", "services/model_training.py",
    "services/v4_coach_sheets.py", "services/confidence_dataset.py",
    "services/annotation_export.py", "services/model_promotion.py",
    "services/delayed_measure.py", "services/lend_your_ear.py",
    "services/communities.py", "services/feedback_digest.py",
    "scripts/export_annotation_events.py",
})


@lru_cache(maxsize=None)
def _retired_source(path: str) -> list[str] | None:
    if path in _RETIRED_DOCS:
        revision = _RETIRED_DOCS_REVISION
    elif path in _MVP_RETIRED:
        revision = _MVP_RETIRED_REVISION
    else:
        revision = _RETIRED_REVISION
    result = subprocess.run(
        ["git", "show", f"{revision}:{path}"],
        cwd=REPO, capture_output=True, text=True,
    )
    if result.returncode == 0:
        return result.stdout.splitlines()
    assert _is_shallow(REPO), result.stderr
    return None


@lru_cache(maxsize=1)
def _historical_booking_source() -> list[str] | None:
    result = subprocess.run(
        ["git", "show", f"{_BOOKING_CITATION_REVISION}:services/booking.py"],
        cwd=REPO, capture_output=True, text=True,
    )
    if result.returncode == 0:
        return result.stdout.splitlines()
    assert _is_shallow(REPO), result.stderr
    return None


def _pack_docs() -> list[str]:
    docs = []
    for root, _dirs, files in os.walk(os.path.join(REPO, PACK_GLOB_DIR)):
        docs += [os.path.join(root, f) for f in files if f.endswith(".md")]
    for root, _dirs, files in os.walk(os.path.join(REPO, PACK_EXTRA_DIR)):
        docs += [os.path.join(root, f) for f in files if f.endswith(".md")]
    return sorted(docs)


def _resolve(path: str, doc: str) -> str | None:
    """Repo-relative first, then relative to the citing document's directory."""
    for candidate in (path, os.path.join(os.path.dirname(doc), path)):
        full = os.path.normpath(os.path.join(REPO, candidate))
        if os.path.isfile(full) and full.startswith(REPO):
            return full
    return None


def _citations():
    for doc in _pack_docs():
        with open(doc, encoding="utf-8") as handle:
            for doc_line, text in enumerate(handle, 1):
                for match in _CITE.finditer(text):
                    yield doc, doc_line, match.group(1), match.group(2) or ""


def test_every_cited_path_in_the_counsel_pack_exists():
    """A dead path in a document a lawyer is asked to sign is a factual error."""
    missing = []
    for doc, doc_line, path, _lines in _citations():
        if path.startswith(_FRONTEND) or "/" not in path:
            continue  # other repo, or a bare filename used in prose
        if path in _RETIRED:
            _retired_source(path)  # resolves at the retiring revision, or a shallow clone
            continue
        if _resolve(path, doc) is None:
            missing.append(f"{os.path.relpath(doc, REPO)}:{doc_line} -> {path}")
    assert not missing, "cited files do not exist:\n  " + "\n  ".join(missing)


def _historical_mvp_source(path: str) -> list[str] | None:
    result = subprocess.run(
        ["git", "show", f"{_MVP_RETIRED_REVISION}:{path}"],
        cwd=REPO, capture_output=True, text=True,
    )
    if result.returncode == 0:
        return result.stdout.splitlines()
    assert _is_shallow(REPO), result.stderr
    return None


def _citation_source(doc, path):
    full = _resolve(path, doc)
    if path == "services/booking.py" and os.path.basename(doc) in _BOOKING_CITATION_DOCS:
        return _historical_booking_source()
    if path in _RETIRED:
        return _retired_source(path)
    if path in _MVP_SLIMMED:
        return _historical_mvp_source(path)
    if full is None:
        return None
    if path == "services/booking.py" and os.path.basename(doc) in _BOOKING_CITATION_DOCS:
        return _historical_booking_source()
    with open(full, encoding="utf-8", errors="replace") as handle:
        return handle.readlines()


def test_every_cited_line_is_real_and_not_blank():
    """`:177` pointed at a bare `#` for a day. That is the failure to catch."""
    broken = []
    for doc, doc_line, path, lines in _citations():
        if path.startswith(_FRONTEND) or not lines:
            continue
        source = _citation_source(doc, path)
        if source is None:
            continue
        for start, end in _LINES.findall(lines):
            first, last = int(start), int(end or start)
            where = f"{os.path.relpath(doc, REPO)}:{doc_line} -> {path}:{start}"
            if last > len(source):
                broken.append(f"{where} (file has {len(source)} lines)")
                continue
            # A range legitimately spans blank rows inside a docstring table, so
            # it only has to contain something. A bare `:N` has one chance to be
            # the line that carries the fact, which is the check that matters.
            body = [line.strip().strip("#─-= ") for line in source[first - 1:last]]
            if not any(body):
                broken.append(f"{where} (blank or bare comment rule)")
    assert not broken, "citations point at nothing:\n  " + "\n  ".join(broken)


def test_frontend_citations_name_a_commit():
    """The frontend copy changes under the pack; only a commit stays true.

    `08-RECONCILIATION.md` cites text that has since been corrected on the live
    site. Without a commit those line numbers now resolve to unrelated copy, and
    counsel reads a false statement we are asserting we made.
    """
    unpinned = []
    for doc, doc_line, path, lines in _citations():
        if not path.startswith(_FRONTEND) or not lines:
            continue
        with open(doc, encoding="utf-8") as handle:
            body = handle.readlines()
        window = "".join(body[max(0, doc_line - 6):doc_line + 5])
        if not re.search(r"`[0-9a-f]{7,40}`", window):
            unpinned.append(f"{os.path.relpath(doc, REPO)}:{doc_line} -> {path}{lines}")
    assert not unpinned, (
        "frontend citations with a line number but no nearby commit:\n  "
        + "\n  ".join(unpinned))


# Commits cited in the pack that live in `wilplus/frontend-cursor`, verified
# against a FULL clone of it on 2026-09-18 (both clones ship shallow at 50
# commits, which is why an earlier pass could not resolve any of them and had to
# say so rather than call them broken). Each is an ancestor of that repo's
# `main`. Listed explicitly because this repository cannot reach that one: an
# unlisted hash is therefore treated as a backend hash and must resolve here.
#
# Matched by prefix in either direction, because the pack cites the same commit
# at seven and at eight characters.
_FRONTEND_COMMITS = (
    "3202b5a1",  # 2026-05-07  legal pages first ship
    "9815b7a2",  # 2026-06-06  WillpowerLab rebrand
    "01026bf0",  # 2026-07-24  Terms + Privacy v1.0
    "9a5a1a85",  # 2026-08-13  Legal v1.1 (#288)
    "f97ad632",  # 2026-08-13  v1.1 pages
    "7a46c279",  # 2026-08-28  v1.2
    "179600c4",  # 2026-09-17  pages render the stored bytes (#384)
    "162b340a",  # 2026-09-17  drop the fallback banner (#385)
    "15d95706",  # 2026-09-17  zero-data-retention + data-sharing correction (#386)
    "9f740756",  # 2026-09-18  last revision holding "opt-in and off by default"
    "f4607888",  # 2026-09-18  acceptance screen (#389)
    "c9a42974",  # 2026-09-18  landing; the CTA stops claiming consent (#400)
    "ae212ee9",  # 2026-09-19  Art 50(2) marking of generated text (#406)
    "9a928fd6",  # 2026-10-05  `main` when 03 v1.1 read what the screens label (#609)
    "bfd45f1a",  # 2026-10-14  `main` when 25 (signed 2026-10-15) read startOAuth.ts and tokens/copy.ts (#788)
)


def _is_frontend(sha: str) -> bool:
    return any(sha.startswith(k) or k.startswith(sha) for k in _FRONTEND_COMMITS)

# Backticked hex that is not a commit reference: a duration in seconds, and
# the Meta Business portfolio and WhatsApp Business account ids (the processor
# contact log and 25, signed 2026-10-15).
_NOT_A_COMMIT = {"604800", "1096268846348586", "1109192322091002"}

_HASH = re.compile(r"`([0-9a-f]{7,40})`")


def _is_shallow(repo: str) -> bool:
    """Ask git, not the filesystem.

    This guard used to test for `<repo>/.git/shallow`. In a worktree `.git` is
    a file pointing into the git dir the worktrees share, so that path never
    exists there, shallow or not. After the gate's own fetch made the shared
    clone shallow (#911, 2026-10-06), every worktree run failed
    test_every_cited_commit_is_reachable_from_this_branch on commits that were
    all present, while the main checkout skipped it.
    """
    out = subprocess.run(["git", "rev-parse", "--is-shallow-repository"],
                         cwd=repo, capture_output=True, text=True)
    return out.stdout.strip() == "true"


def test_every_cited_commit_is_reachable_from_this_branch():
    """A squash-merge destroys the working-branch hash the pack was drafted from.

    Two citations were dead when this was written. `81369c0`, named in the AI Act
    determination §9 as the commit that renamed the band labels — the section
    counsel reads immediately before ticking `emotion_intention_inference` — was
    in neither repository; the rename shipped as `e5e02d6`. `8f3e51d7`, named in
    `accepted-versions/README.md` as the correction of six false statements, is
    on an unmerged branch and is not the text that went live.

    Both are the same failure: this repository squash-merges, so a hash taken
    from a branch stops existing the moment the PR lands. A lawyer given the pack
    cannot resolve one, and nothing in the document says it should not be there.
    """
    if _is_shallow(REPO):
        import pytest
        pytest.skip("shallow clone: absent objects would be a false positive")

    dead = []
    for doc, doc_line, sha in {
        (doc, doc_line, m.group(1))
        for doc in _pack_docs()
        for doc_line, text in enumerate(open(doc, encoding="utf-8"), 1)
        for m in _HASH.finditer(text)
    }:
        if _is_frontend(sha) or sha in _NOT_A_COMMIT:
            continue
        # A hash may be named precisely to say it is NOT on main — that is the
        # correction, not the defect. The exemption is earned by the document
        # saying so at the point of use, not by a list kept here.
        body = open(doc, encoding="utf-8").readlines()
        if "not on `main`" in "".join(body[max(0, doc_line - 4):doc_line + 3]):
            continue
        where = f"{os.path.relpath(doc, REPO)}:{doc_line} -> {sha}"
        kind = subprocess.run(["git", "cat-file", "-t", sha], cwd=REPO,
                              capture_output=True, text=True)
        if kind.stdout.strip() != "commit":
            dead.append(f"{where} (no such commit here, and not a listed frontend commit)")
            continue
        reachable = subprocess.run(["git", "merge-base", "--is-ancestor", sha, "HEAD"],
                                   cwd=REPO, capture_output=True)
        if reachable.returncode != 0:
            dead.append(f"{where} (exists but is not an ancestor of HEAD)")
    assert not dead, "commits a reader could not resolve:\n  " + "\n  ".join(sorted(dead))
