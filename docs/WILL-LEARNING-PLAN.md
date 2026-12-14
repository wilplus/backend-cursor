# Will's learning plan (founder, 2026-10-20)

> **Label: Reference** · how something works today; where it differs from the In force docs, they win. Every doc and its label: [`README.md`](../README.md) (N106).

**14 December 2026 · N810.** Chat no longer starts Principles, Sunday notes or life goals. Older saved records retain their access, export and deletion rules. Historical Sunday notes are closed. The earlier plans for those three features below have been retired. The remaining notebook, Strengths and Your Why behavior continues.

Will learns about each person from what they say and do, without retraining a
model: plain-text notes and kept events that any model can read. This page
holds the founder's decisions from the two question pages (the learning plan
and the voice notebook) and the order they are built in.

Built before this plan: the speaker memory (`docs/SPEAKER-MEMORY.md`): every
answer to "Did this help?" and every Take's outcome is kept, and Will reads a
short private note before it chats and before the summary after a Take.

## Step 1: the voice notebook (built 2026-10-20)

- **Who:** the founder only (ring row `voice_notebook`, ring 6).
- **How:** WhatsApp-like. `+` left of the message box, the mic right of it
  while the box is empty. Tap: it records (trash, the running time, send).
  Up to five minutes; it sends itself at the limit.
- **Typed notes:** a message starting with `#` is a note too. A voice note
  shows in the chat as `#` + its words, so both look the same.
- **Words:** transcribed by the same provider as Takes, under the
  processing-authorization path. Only hesitations and repeated words are
  taken out (`transcript_smoothing.strip_fillers`); every other word is kept.
- **Audio:** kept (a later feature reads how sure the voice sounded, and how
  consistent the founder is with themselves over time). Stored in the
  database next to the note, so account deletion removes it with the notes.
- **Private:** only the person and Will read notes. Never a coach, never the
  Ideal Text. Will reads the newest notes in the chat.
- **Consent:** before the first note, the notebook says why it exists (N195,
  not built yet): "The jitters before a talk are often about more than the
  talk. Underneath is a bigger question: where is my life going?" · "So we
  made a place for your answer: your goals, in your own words." · "A goal
  you can recall is a goal you can steer by. Keep yours here, and when the
  jitters come back before your next talk, we'll show you what you're doing
  it for." Then: "Your notes are private. Only you and Will read them. Keep
  a voice notebook?" **Yes** / **Not now**. After each note: "Noted."
- **Safety:** a note that sounds like a crisis gets the chat's existing
  safety reply at once.
- **Life Panel:** a `#principle`, `#mistake` (and the Life Panel's other tags)
  is kept as a note and still answered by the Life Panel when it is on.

Code: `services/voice_notebook.py`, `routes/v2/voice_notebook.py`, migration
`a_voice_notebook_keeps_the_founders_notes.sql`, test
`tests/test_voice_notebook.py`; frontend `useVoiceNote.ts` and the Lounge
composer.

## Step 2: the Sunday note (a lens since 2026-10-26)

Built as the lens locked on 2026-10-26 (N158, N170),
<https://claude.ai/artifact/Bt2YEZLKhu9fLTA1deWTvo>. The rules are frontend
[`docs/flows/principles.md`](https://github.com/wilplus/frontend-cursor/blob/main/docs/flows/principles.md) §1 L.

- **When (L1):** on Sunday from 6 pm in the founder's time zone, once, from
  the worker's minute sweep (`sweep_due` → `run_sunday`), only when the
  last seven days of # notes show a pattern and no case was shown in those
  days; with nothing to find, nothing is sent. On any day, when asked in
  any words: `chat_turn` (a cheap pre-gate, then a small classifier, or
  "sunday note"/"#sunday" by name). Asked with nothing to find: "Nothing
  stands out in your notes from the last seven days yet." or "There are no
  # notes from the last seven days yet."
- **Reads:** only the # notes of the last seven days; the principles held
  and the talk goal as context. Never the Takes, the Lounge thread or
  Will's note on them.
- **Writes (L2):** "We spotted a pattern!" and the case in one sentence (no
  numbers), the second with the offer `sunday_note` (Not now |
  Investigate) and the two held principles most likely to apply.
- **The lens (L3 to L8):** `GET /v2/notebook/sunday/<id>` and `POST
  /v2/notebook/sunday/<id>/answer {step, value}`, steps open, bug (one of
  the four, or a name of their own), applied (a likely principle or none),
  reflection (their words or Skip), principle (accept, edit with their
  words, not_now), and dismiss for Not now in the Lounge. Every question and
  answer is a row of the one Lounge thread (metadata `sunday_note_id`,
  `sunday_step`), so the lens reopens where it stands; a repeat or
  out-of-turn tap writes nothing. Only accept or edit adds the principle to
  the Life Panel's active principles.
- **Will remembers:** the last case and the bug they named, in Will's
  private notebook block in the chat.
- **What stopped (2026-10-26):** the long case form (CASE AT HAND and its
  headings), Old | New, and reading the Takes, the thread and Will's note.
- Code: `services/sunday_note.py`, `routes/v2/voice_notebook.py`, migration
  `will_writes_the_founder_a_sunday_case.sql` (no new one), `tests/test_sunday_note.py`.

The plan as decided:


Sunday 6 pm local, and whenever asked, in the chat only. In the founder's
Dalio case form:

```
CASE AT HAND
WHAT ONE OF THOSE WAS IT?
👾 Too much pleasure  👾 Blind spots  👾 Hubris  👾 Wishful thinking
PRINCIPLES I APPLIED AND HOW I WEIGHED THEM
REFLECTIONS
NEW PRINCIPLE ⚜️
ADD PRINCIPLE
```

Each pattern has a button: a bug you already knew (old) or a new one. It reads
the week's notes, Takes and chat, and links helpful and harmful patterns to the
talk goal, the life goals and the principles. Will suggests principles; one is
added only when the founder approves it, and goes to the Life Panel's
principles. Never on the recording screens.

## Step 3: life goals, the Dalio way

**Decided 2026-10-26 (N172):** asked once after the first # note, one goal
per sitting in a lens, drafted only from the speaker's words, worked back
from the horizon to the quarter, the ladder per goal, kept in the Life
Panel, <https://claude.ai/artifact/HaWehtwfg1jzJvGeGM1c24>. The rules are
frontend
[`docs/flows/principles.md`](https://github.com/wilplus/frontend-cursor/blob/main/docs/flows/principles.md) §1 M.

Built (M1 to M15), founder only (ring row `life_goals`, ring 6):

- **The ask:** after a # note's "Noted." (typed, voice, or the held note on
  Yes), `life_goals.after_note` writes the two bubbles, the second with the
  offer `life_goals` (Not now | Start). Asked once; after Not now, once more
  after the next note (`life_goal_asks`).
- **Asked for in the chat:** `life_goals.chat_turn`, before the notebook's
  intercept: "#goals", or an ask for a goal in their own words (a keyword
  pre-gate, then a cheap classifier that answers none for the talk's goal).
  The reply carries `life_goals_open` (not an offer), and the Lounge opens
  the lens.
- **The lens** is the frontend's. Each answer is kept on a draft (`PUT
  /v2/life-goals/drafts`). Will's draft and redraft keep only quotes found
  word for word in the answers. A spoken answer is transcribed without
  becoming a note.
- **Set and changed:** `finish` posts the ladder (metadata `life_goal`) and
  "Noted. Your … goal is set." to the Lounge. `change_step` keeps the
  earlier words as a dated row in `life_goal_versions`. The talk goal
  changes the profile goal, with its own history.
- **The clash (M12, N185):** before a new goal is set, `check_clash`
  (`POST /v2/life-goals/<id>/clash/check`) asks the model whether its
  give-up pulls against a kept goal, from their words only, once per pair.
  `answer_clash` (`POST /v2/life-goals/<id>/clash`) keeps the answer on
  both ladders as `clashes`, shown as WHEN THEY CLASH; a changed answer
  keeps the earlier one as a dated version (step `clash`).
- **The quarter comes back (M13, N186):** no clock. The Lounge calls
  `POST /v2/life-goals/quarter/due` when it opens; `quarter_due` writes
  "The quarter ends today." (or "The quarter ended on {date}.") and "{emoji}
  {step}. Did it move?" with the offer `life_goals_quarter`, once per goal
  and quarter (`quarter.asked`). The quarter's last day is `quarter.on`, or
  its "31 December" read from the day the goal was made. `answer_quarter`
  takes Not now | Start; `quarter_notes` returns their own # notes from
  the quarter that say the same obstacle, most often none;
  `review_quarter` keeps the outcome in words on `reviews` and sets the
  next quarter's step, the earlier one kept as a version.
- **A note that sounds like a change (M14, N191):** once a goal is set,
  `after_note` hands the newest # note to `note_change`: the model says
  whether it changes one goal's quarter step, and the new words and the
  quote must be found word for word in the note, else nothing is asked.
  The ask ("Change {emoji} this quarter to “…”?", offer
  `life_goals_change`) keeps a `quarter.proposal`; `answer_change` (`POST
  /v2/life-goals/<id>/change`) writes it through `change_step` on Change,
  or drops it on Not now. Only the quarter step (the founder: "this
  quarter only is fine").
- **In the Life Panel (M15, N197):** the frontend's Goals screen shows the
  ladders above the three bets. `serialize` adds `set_on` and `history`:
  every version newest first (`life_goal_versions`), with the quarter's
  answers in words from `ladder.reviews`.
- **Will reads** the ladders in the chat (`prompt_lines`, inside the
  notebook block).
- **THIS WEEK (M10):** the career ladder shows this week's level from the
  plan while a plan runs (`this_week`, read-only from `get_open_plan`; the
  plan's G5), in the lens, on the Goals screen and in Will's prompt; with no
  plan, or the plan not on (ring row `plan`), the row is left out.
- Code: `services/life_goals.py`, `routes/v2/life_goals.py`, the store in
  `services/life_store.py`, migration `the_founder_keeps_life_goals`
  (0492), `tests/test_life_goals.py`.

What follows is the plan of 2026-10-20 it grew from.

Seven questions: What do you truly want most? What fits your nature and
strengths? What will you give up for it? Is it a real goal or a desire? What
will actually fulfil you? Is it ambitious enough? What path feels right?

Up to three spaces, each can hold a goal: personal life, career, the greater
good. The goal ladder: life goal → talk goal (the setup answer "What do you
want your audience to do?") → this week's focus (the moment being practised).

## The proverbial 15 minutes (N180, N183)

The app teaches the base; the speaker goes and lives it, away from the
phone, and comes back for a short recap. Personal details go in their own
paper notebook; the voice notebook stays for short # notes for Will.

- When the life goals lens first opens: "📓 Use your notebook!" and its
  explanation (frontend). When a goal is set: "That's the base. Now go and
  live it. Come back for a short recap." (`life_goals.finish`).
- "That's your 15 minutes for today." comes on a practice day once that
  day's practice is done, never on a clock: it waits for the plan's practice
  days (frontend `docs/flows/the-plan.md`); "Now go and live it, away from
  the phone." under it is gone (N319 item 4).

## Step 4: later

- Speaking-only thinking patterns: six signed patterns, consent first
  (sensitive information), the person can see and delete them, at most one
  gentle question per conversation, strengths too. "I'm worthless" and the
  like: Will steps out and the founder is quietly flagged.
- A look-back bubble after Take 3, then every few Takes.
- The notebook in four parts (speaking, goals, thinking, what to ask next),
  older lines fading.
- The bridge to life goals, once steps 1 to 3 work.
