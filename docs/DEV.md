# What is in the app today

This page describes this branch. A path is the evidence.

## Surfaces

- Web landing, the tutor demo. `/` and `/example-drill`. `src/app/page.tsx`, `src/app/example-drill/`.
- iPhone app, for invited people. User agent `WillpowerLabApp`. `src/lib/nativeAppAgent.ts`.
- Invite. `/c/<token>`. The backend join is under `routes/v2/chats.py`.
- Sign-in. `/login`, `/signup`, `/auth/*`. Backend `routes/auth.py` and `routes/v2/login_code.py`. Password reset stays with sign-in. WhatsApp sign-in stays when it is on.
- Chat. Every signed-in person without a coach sees the voice chat once the 6 enrollment lines are approved; until then only the pilot allowlist does, and the rest keep today's chat. Draft words (enrollment lines, sentences, coach tips) are shown only to the allowlist. The voice chat lists the person's chats on the left (`GET /v2/voice/chats`), opens one (`GET /v2/voice/chats/<id>`, every take with its coach line and two clips), and `POST /v2/voice/session` with `new` starts a chat that goes on from the person's place on the ladder. Consent placeholder, then the 6 enrollment readings, then one sentence at a time. `POST /v2/voice/recordings` stores the audio through processing authorization, judged against the account owner, and queues a job. If a job is already running, the refusal names that job so the chat can keep following it. After the 6th reading, the open model (OpenVoice V2) learns the voice from the joined readings, on our own worker; no outside voice company is used, and `scripts/no_elevenlabs.py` keeps it that way. The voice is stored under `voice/<user>/` and its path is kept on `student_voice.embedding_path`. A practice take names at most one accent pattern: today only the falling end, where the median pitch of the last 150 ms of voice (skipping the last 30 ms) must be at least 3 semitones below the speaker's median. The reading voice (Kokoro-82M, a low or high voice by the speaker's pitch) says the sentence the native way, and OpenVoice makes it sound like the person; that line is made once per person and sentence and reused. The ladder: a first take with one thing to work on stays on the sentence and the coach gives one tip; a clean take, and every retry, opens the next sentence. The chat plays the person's recording as WAV and the generated line beside it. The worker needs about 2 GB of memory and loads both models at start. `routes/v2/voice_chat.py`, `services/voice_practice.py`, `voice_worker.py`, `voice/`, `content/`, `bin/install-mfa.sh`, `bin/railway-web.sh`, `bin/railway-worker.sh`.
- Coach practice. A coach is a row in `coach_users` with `is_active` on; that is the switch the founder uses, and there is no payment code. The first time, `POST /v2/coach` takes a name and what they coach and copies a starter list from `content/coach_starters.json`: 4 things to fix and 3 prompts, the coach's own from then on. A person who joins through the coach's link (`/c/<token>`) is their student. `GET /v2/practice` says what the student does now; `POST /v2/practice/takes` stores a recording through processing authorization. The coach answers a first try with one thing to fix or "good", and a second try with "better" or "not yet" (`POST /v2/coach/takes/<id>/answer`). One take waits per student; a new one takes its place, and an answer to the old one is refused. A coach's video comes in parts, is made into a 720p MP4 in the background, and replaces the old one only when it is ready. The coach's ear decides: nothing here analyses the voice or shows a guess. A coach's link has no daily join limit. Switching a coach off closes their page and gives their students the app without a coach. Files are under `practice/<user>/`. When an account deletion completes, `practice/`, `voice/` and `mvp/` files of that person are deleted first. `routes/v2/practice.py`, `services/coach_practice.py`, `services/coach_takes.py`, `services/practice_media.py`.
- The drill, not live. It runs on its own computer with `bash drill/start.sh` and opens at `http://localhost:8600`; the live app does not import it and the live server does not install it. The person first reads a short text, once, so the drill knows their voice. There is one voice per user, and the browser remembers it. To try the drill as another user on the same computer, open it in a private window: every private window is a new user and is asked for a voice. `drill/ear.py` finds what they said differently from the known sentence (the measured numbers are at the top of the file); it misses many left-out sounds, so the person can also pick a word. `drill/voice.py` says words well in the person's voice with Qwen3-TTS (likeness numbers at the top of the file). For each sound the person hears the whole word said right, once, just as the voice said it: no syllable is cut out or repeated, and no sound is made louder, longer or slower. `drill/engine.py` checks every clip with the ear, says it again when it is not right, and gives no clip at all when it stays wrong; the page then goes on with the next sound. `drill/reader.py` is a computer voice nobody hears; it tries out the machine at the start. In a sentence, the person's own or the one said right, every word is about as loud as the others (`even` in `drill/engine.py`): people start a sentence about 4 dB louder than they go on, and the founder heard that as a jump. The volume is steady inside a word and glides between words, because a volume that moves within a word makes a voice sound processed; nothing else in the voice is changed. Every clip that is played, theirs or made, sounds equally loud (`matched` in `drill/engine.py`): the volume follows the voice, not the highest peak, because one mouse click made their recording much quieter than the clip next to it. A word out of a take is played whole and without its neighbours, faded at both ends (`around` in `drill/ear.py`, with the measured numbers), and it is ready at once, before any clip is made. No word waits for the whole of a long text to be said. Every clip starts with a short silence, because headphones and speakers can swallow the first moment, and the record button only says it is recording once the microphone is on. A recording has no time limit: it ends when the person clicks. A word they did not get to is not corrected. A word the dictionary does not know, mostly a name, is read from its letters (`guessed` in `drill/sounds.py`) and never corrected. While a clip plays, the letters and the dictionary pronunciation under them follow what is being said. `drill/page.html` is the one page; its words are drafts. Recordings stay in memory; for the founder's own tests, `DRILL_KEEP=<folder>` also saves them there. After the first start it needs no internet. The Google Cloud Run container is not built yet.
- Privacy and terms. `src/app/privacy/page.tsx`, `src/app/terms/page.tsx`.
- The tutor panel, Rings and Project deletions are gone. A signed-in person can still ask to delete one of their own projects.
- Health. `GET /health` in `app.py`.
- Scheduled work runs only where its secret is set. Retention `routes/retention_cleaner_webhook.py`. Deletions `routes/deletion_completion_webhook.py`.

## Layout

Backend (`wilplus/backend-cursor`): `app.py` builds the Flask app. `routes/` is HTTP. `services/` is the work. `migrations/` is SQL. `tests/` is pytest. `scripts/` is the guards and `local_ci.sh`. `docs/` is this page, `BUSINESS.md`, and the decisions log. `legal/` and `docs/legal/` are the legal pack.

Frontend (`wilplus/frontend-cursor`): `src/app/` is pages. `src/components/` is the screens. `src/app/api/v2/` is the BFF to this backend. `src/lib/` is shared logic. `scripts/` is the guards and `local_ci.sh`.

## Run, check, ship, release

Backend: install `requirements.txt`, set `SUPABASE_URL` to a placeholder for tests (`https://ci-placeholder.invalid`), then `bash scripts/local_ci.sh`. Frontend: `bash scripts/local_ci.sh`.

Branch from `main`, open a pull request, squash-merge when the checks are green. A merge does not deploy. A GitHub Action moves `production` to the newest green `main` every two hours, and Railway and Vercel deploy from that. A merged migration runs at the next release: idempotent, and it never drops anything. Set any environment variable it needs before merging. A new migration gets an outside review first.

## Rules

The loop is record, the bubble and the generated clip, and the next recording. The bubble and the clip appear only when the AI app returns them. The app sends no mail. Password reset stays with sign-in. No new words on screen without the founder's OK. Every recording goes through the processing-authorization path (`routes/v2/processing_authorization.py`).

## Locked screens

These stay as they are. A visible change needs the founder's OK. The files are listed in the frontend `scripts/design-locked-files.txt` and `scripts/flow-pages.txt`.

- The chat frame and the microphone.
- The consent screens and Settings.
- Privacy and terms, unchanged.

## Kept

- `docs/SPEC-DECISIONS-LOG.md`. The founder's decisions. It wins over the code. From 19 December 2026, everything in the code needs a reason.
- `legal/` and `docs/legal/`.
- `docs/APP-MODEL-TO-DO.md`, `docs/TEST-STORIES.md` and `docs/TEST-STORIES.csv`, read by `scripts/app_model_stories.py` and `scripts/stories_csv.py`.
