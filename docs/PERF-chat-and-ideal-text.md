# Load-time finding — chat + Ideal Text (ticket 7, 2026-07-26; audit refreshed 2026-11-16)

> **Label: Reference** · how something works today; where it differs from the In force docs, they win. Every doc and its label: [`README.md`](../README.md) (N106).

## Chat integration, 18 November 2026

The project listing carries each Take's own recorded slide range for review and rehearsal. The retired Progress card no longer requires a project-wide delivery score, attempt grouping, or a second read of coach feedback.

Under N663 and N665, the existing authorized `POST /v2/chat/query` remains
the single transport, including its durable claim, terminal receipt,
replay and charging. An explicit `arc_id` selects `services/project_chat.py`:
owner-checked, currently authorized Takes, transcript, qualitative vocal/verbal
cues, published feedback, deck, current Ideal Text and bounded conversation
rows from that project. Both persisted rows keep the project identity.
The shared history transport is retained; Speaking Coach filters project
rows before rendering or using them as conversational context.

Project Chat keeps the post-Take audience and desired-impact capture and
answers subsequent project questions without closing the composer. Its
state skips known audience/goal fields and varies language and tone from
the actual conversation. A recorded project uses the Take coaching model
and the same delivery evidence and reflection rules as Speaking Coach.
The project ranks passages from the existing batched snippet read and reads
Ideal Text through the owner-checked document core. A short acknowledgement
after setup has a deterministic fast path (N683). When the speaker describes
a fragment by subject, Project Chat includes passages with words alone and
can use one authorised semantic read if the candidate set exceeds the prompt
budget. The selected evidence reference serves the reply's exact recording
and requests its currently available practice. A follow-up can resolve the
last cited authorised Take from the existing project history in the same
snippet batch, including when it is older than the recent Takes.
An explicit request for AI audio, Sniper, or coach video uses that same
reference. The chat receives the requested intervention with the clip. An
AI example can reuse the saved practice of the cited Take after the same
ownership check.
A direct request to play or show that fragment can also match exact words from
recent project turns when a prior reply carried no clip reference. The reply
uses the recorded text and clip. A request to record the speaker's version can
carry the same reference to its available practice. An unresolved reference
gets a question about the fragment's words. If a follow-up generation fails in
an established project, the reply indicates the failure instead of reopening
the setup conversation.

A question about subsequent slides reads later passages of the active Take in
recording order, including pieces with words alone. The earlier clip stays in
history. The reply can cite a later playable fragment and offer a concrete
cue or wording from that evidence.

The small chat mic transcribes once and returns a signed receipt bound to the
audio and chat turn. Sending the message keeps the clip and its analysis in
`lounge_voice_replies`. The parent message supplies the project and Take
link. The coach resolves the clip from owner-scoped conversation history and
asks which recording to use if a question could refer to both. Short clips
use the Take's core delivery measurements and the speaker's existing
Willfidence reference when sufficient data is available. Only qualitative
observations reach the coach. Erasing the parent message erases the clip and
its analysis.

Under N694, a new saved chat recording is the current attempt even when the
speaker simply records a different ending without asking an analysis question.
Its own transcript and qualitative delivery observations reach the coach with
the recent scoped exchange and the project's known audience and goal. Earlier
recordings' cues remain attached to those versions. A typed revision is new
wording with unheard delivery. Corrections supply a sayable line or a concrete
exercise in the reply; unavailable vocal observations still allow wording help.
The saved-recording route uses the same focused coaching model as a Take review.
User mic messages retain their own playback. New coach replies set
`coach_moment.playback` explicitly for Take references, or
`chat_voice_focus.playback` for the exact saved chat clip. Original playback is
shown when it explains an audible observation or answers a replay request.
A reply citing a supported strength uses the same Take and fragment for its
original playback and exact spoken words.
Wording-only replies retain the source and exercise without adding the original
player. Generated AI audio and coach examples keep their own playback.

Published pace corrections attach the Sniper and its exact words. The
retry receipt names the coach reply that opened it. Its measured speech
window and the same-passage check determine whether the pace improved.
The next opening-emphasis example, when supported by the retry, uses a
separate AI voice cycle linked to that saved recording and the original
practice. It shares the authorised provider and generated-audio validation.
Playback checks the recording and practice permissions each time. Erasing
the retry also erases the generated audio. An inconclusive attempt repeats
the current exercise.

For a general request to improve, a published tempo fix uses the same
timestamp-based passage as Sniper. A request about a named or cited fragment
continues to use that fragment.

An explicit request for AI audio, Sniper or a coach video keeps the cited
fragment's Take and carries its requested tool in the reply. AI audio uses
the existing authorised voice service and the same practice row per moment.
It can prepare a spoken example when the exact clip has recorded words and no
published exercise. The inline player refreshes the same example as it becomes
ready. Sniper and coach video use the available activity for that exact moment.

In Speaking Coach (`place=speaking`), ordinary conversation uses deterministic
routing and one `SPEC_SPEAKING_COACH` generation. Questions scoped to a Take
use one `SPEC_SPEAKING_COACH_TAKE` generation to ground the reflection in its
words and delivery. Product questions keep their existing app-aware path.
Project setup cannot consume a Speaking Coach turn.
The service defaults on; `SPEAKING_COACH_ENABLED=0` restores its previous
answer path. Retrieval is bounded to sixteen source reads, four projects
and four Takes per project, with a sixty-second derived cache and current
authorization checked again before reuse. Small greetings and joke requests
avoid evidence reads. The model specs use a fifteen-second provider timeout
and the shared language helper. Logs expose timings and call counts without
conversation words; no production latency improvement has been measured yet.

The frontend stores unfinished turns in the current tab, with their original
owner, project, history and UUID. Retry reuses the server receipt instead of
regenerating or charging again. A failed terminal response stays recoverable.
The existing feedback, transcript, Ideal Text, practice and recording doors
remain in the project.

## 2026-11-16 backend/API performance audit

Filter stamp: `JUSTIFIED-SCAFFOLDING` — category `F1-surface` — fences clear,
locks clear — redirect: reduce latency/query load on existing feedback, Ideal
Text, chat, queue and strengths surfaces without changing contracts.

This pass measured the request shapes in code and added only bounded,
read-only performance changes. Production traffic and production database
access were not available from this worktree, so the query counts below are
structural measurements, not claims about production wall-clock latency.
The existing `Server-Timing` header remains the production measurement path:
it reports total app time, DB-call count, summed DB wait and the slowest DB
call. Use it on the named routes before/after release; no deployment was
performed here.

### Implemented changes and before/after measurements

| Surface | Before | After | Contract/risk boundary |
|---|---:|---:|---|
| `GET /v2/explore/arc/<arc>/feedback` | `5T + 3R + 1` DB reads for `T` spoken Takes and `R` re-reads | 5 batched reads for up to 20 sessions/page, plus pagination for larger sets | Same per-Take payload; coach-only confidence labels still pass through `key_snippet_ids`; edits remain display-only |
| `GET /v2/chats/<thread>/messages` | authors, words, answer slides and join attribution read serially | Same 4 reads overlapped after identical ownership/filtering | No writes or filtering moved into worker threads; results are collected in submission order |
| `GET /v2/models/queue` | examples and private/exam access read serially | Same reads overlapped after the teaching/model scope is resolved | Model visibility, exam sealing, pause state and queue ordering remain in the rules layer |
| `POST /v2/strengths/today` | consent, talk dates and open plan read serially after gates | Same 3 reads overlapped after the existing ring/onboarding early exits | No new read happens when the feature is off, onboarding is active, or no date matches |

For the feedback path, a representative 3-Take arc with one re-read drops from
19 structural reads to 5 (14 fewer); a 10-Take arc with 10 re-reads drops from
81 to 5 before batch pagination. A fixed-delay 4-way, 25 ms synthetic
independent-read harness measured 128.9 ms serial versus 36.9 ms overlapped
(3.5×); this is a concurrency sanity check, not a production benchmark.

The new transcript-edit query uses the existing `idx_user_transcript_edits_session`
index. The existing migrations already index the other batch predicates:
snippet session, coach draft session, confidence-label snippet, chat member /
message thread, model teacher / example / answer, and strengths / notes. No
new migration is needed or included. This matters because `MIGRATE_ON_BOOT`
means merging a migration also runs it in production at the next release.

### Remaining bottlenecks and measurement plan

| Area | Remaining issue | Evidence/status | Next safe step |
|---|---|---|---|
| App boot | Import-time route registration plus provenance/snippet reachability checks still run on every web process | Code inspection only; this worktree cannot import `app.py` because its CI dependencies are not installed | Capture process-start timing around the existing boot checks in Railway; do not defer checks without an explicit live-loop review |
| Feedback | Large arcs can cross the 20-session or 1,000-row batch boundaries; signed playback and JSONB snippet payloads remain costly | Bounded batch code in `services/db.py`; no production row cardinalities available | Use `Server-Timing` and DB slowest-call data on the largest arc before narrowing projections |
| Ideal Text | Optional enrichment remains intentionally uncached and generation-fenced; the core snapshot is already one read model | Existing route uses parallel ownership/core reads and stale fence checks | Measure section-level timings; cache only immutable, actor-scoped payloads after freshness/tenant review |
| Conversational chat | LLM/provider latency and push side effects are outside the list/read changes | Route/service inspection; no upstream timing available here | Keep provider timing separate from DB timing before changing sequencing |
| Model queue | Clip URL signing and answer filtering still happen after the batched reads | Existing `with_clips` and `_waiting_for` paths | Measure queue sizes and `Server-Timing` before considering clip-url caching |
| Strengths/today | Ring and onboarding gates remain required reads and intentionally fail closed | Existing behavior preserved | Add a request-level timing sample if this surface is observed as slow; do not cache private freshness-sensitive state without a TTL decision |

No safe cache was added: these surfaces contain private, freshness-sensitive,
or authorization-dependent data, and the current evidence supports batching /
overlap more strongly than a cache policy.

## Prior measurement (2026-07-26)

**Measurement only, as instructed. No optimisation code in that pass.**

## What I could and could not measure

I have no access to production or to a database with real data, so **there are
no wall-clock numbers here.** What I did instead is a static call-graph profile
of both read paths (three levels deep through `routes/v2_routes.py` helpers),
counting DB round-trips and heavy service calls. That finds *structural* cost —
N+1 patterns, duplicate reads, work on the read path that belongs at write time
— which is where a 2-second budget is usually won or lost.

To get real numbers, someone with prod access should add per-request timing
around these two handlers. See "How to get real numbers" below.

## `GET /v2/explore/arc/<arc_id>/ideal-text` — this is the slow one

**17 DB round-trips**, 13 loops, 15 helper functions traversed.

Notable:

| Calls | Method | Note |
|---|---|---|
| 2× | `db.get_moment_suggestions_by_arc` | **same data fetched twice** in one request |
| 2× | `db.get_arc_sessions` | **same data fetched twice** |
| 1× per session | `db.get_coach_snippet_drafts` | inside `_moment_explanations_map`, which loops over sessions → **N round-trips for N takes** |
| 1× per session | (playback lookups) | `_moment_playback_map`, same per-session loop |
| 1× | `build_key_points` | on the read path, behind `KEY_POINTS_ENABLED` |

### The three things worth fixing, in order

1. **The two per-session loops.** `_moment_explanations_map` and
   `_moment_playback_map` each issue one query per take. An arc with many takes
   pays linearly on every single ideal-text load. A batched
   "drafts for these session ids" query would collapse each loop to one call.
   This is almost certainly the largest win and the least risky.

2. **The duplicated reads.** `get_moment_suggestions_by_arc` and
   `get_arc_sessions` are each called twice per request. Fetch once, pass the
   result down. Pure saving, no behaviour change.

3. **`build_key_points` on the read path.** It's flag-gated and off in prod
   today, so it isn't costing anything *yet* — but when `KEY_POINTS_ENABLED`
   flips it becomes per-request work. Worth precomputing at write time (it only
   changes when the text changes) before that flag goes on, rather than after
   someone notices.

## `POST /v2/chat/query` — not the problem

The historical measurement in this section predates retirement of the Strong
Sides collection. The active handler no longer loads that collection; rerun the
request trace before using the old round-trip count for capacity decisions.

Structurally this is already cheap. If chat *feels* slow, the cost is very
unlikely to be in this handler — look at the FE (bundle, waterfall, whether the
request is even fired eagerly) or at the LLM call if one happens on a path the
static walk didn't reach. **Do not optimise this endpoint on a hunch.**

## One N+1 this exercise caught, already fixed

Ticket 6 (the coach reference link) originally resolved the attached blog post
inside the per-moment decorator — one extra post lookup **per verified moment**,
on every ideal-text load. That's the exact pattern this ticket is about, and it
would have shipped in the same wave as the complaint about it. Now batched by
distinct slug (`_moment_reference_map`), with a test that pins the call count.

Worth naming because it's the general lesson: the read path grows an N+1 every
time a feature resolves something per item. The two per-session loops above are
older instances of the same habit.

## How to get real numbers

Whoever has prod access:

1. Time the two handlers end to end, and separately time the DB layer, so the
   split between query time and Python time is visible.
2. Do it on the arc with the **most takes**, not a median one — the per-session
   loops are invisible on a 1-take arc and dominate on a 10-take arc.
3. Report: total, DB total, number of queries, slowest single query.

If DB time dominates → fix items 1 and 2 above and re-measure. If Python time
dominates → the 13 loops over moments/snippets are the place to look. Either way
the answer should come from the measurement, not from this document.
