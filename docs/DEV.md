# What is in the app today

This page describes this branch. A path is the evidence.

## Surfaces

- Web landing, the tutor demo. `/` and `/example-drill`. `src/app/page.tsx`, `src/app/example-drill/`.
- iPhone app, for invited people. User agent `WillpowerLabApp`. `src/lib/nativeAppAgent.ts`.
- Invite. `/c/<token>`. The backend join is under `routes/v2/chats.py`.
- Sign-in. `/login`, `/signup`, `/auth/*`. Backend `routes/auth.py` and `routes/v2/login_code.py`. Password reset stays with sign-in. WhatsApp sign-in stays when it is on.
- Chat. A signed-in person who is not on the pilot allowlist keeps today's chat. An allowlisted person sees the voice chat: consent placeholder, enrollment, then a sentence. Draft sentences are shown only to the allowlist. `POST /v2/voice/recordings` stores the audio through processing authorization, judged against the account owner, and queues a job. If a job is already running, the refusal names that job so the chat can keep following it. After the 6 enrollment readings, those recordings are sent to Grok as one custom voice and the voice id is kept on `student_voice.embedding_path`. A practice take names one accent pattern. Grok speaks that same sentence in the custom voice, shaped only for that pattern. The first take stays on the sentence so the person can try the pattern again. The retry opens the next sentence. The chat plays the person's recording as WAV and the generated line beside it. The Grok calls use `XAI_API_KEY` and go through processing authorization. `routes/v2/voice_chat.py`, `voice_worker.py`, `voice/`, `content/`, `bin/install-mfa.sh`, `bin/railway-web.sh`, `bin/railway-worker.sh`.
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
