# What is in the app today

This page describes this branch. A path is the evidence.

## Surfaces

- Web landing, the tutor demo. `/` and `/example-drill`. `src/app/page.tsx`, `src/app/example-drill/`.
- iPhone app, for invited people. User agent `WillpowerLabApp`. `src/lib/nativeAppAgent.ts`.
- Invite. `/c/<token>`. The backend join is under `routes/v2/chats.py`.
- Sign-in. `/login`, `/signup`, `/auth/*`. Backend `routes/auth.py` and `routes/v2/login_code.py`. Password reset stays with sign-in. WhatsApp sign-in stays when it is on.
- Chat, for a signed-in person. The frame stays. The person records. `POST /v2/mvp/recordings` stores the audio, then asks the separate AI app at `AI_APP_URL` for `bubble` and `clip_base64`. Until that address is set, both stay empty. `src/app/chat/`, `routes/v2/mvp_recording.py`, `services/ai_app.py`.
- Voice loop, offline only until `VOICE_WORKER_ENABLED` is on. `python -m bench.run` cleans one recording, writes `analysis.json` and `clip.wav`. Sentences in `content/sentences.json` stay drafts, so none are shown. `voice/`, `bench/`, `content/`.
- Privacy and terms. `src/app/privacy/page.tsx`, `src/app/terms/page.tsx`.
- Tutor panel, on dev.willpowerlab.com. Setup, Students, Money and You. The founder keeps Rings and Project deletions.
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
- The tutor panel.
- Privacy and terms, unchanged.

## Kept

- `docs/SPEC-DECISIONS-LOG.md`. The founder's decisions. It wins over the code. From 19 December 2026, everything in the code needs a reason.
- `legal/` and `docs/legal/`.
- `docs/APP-MODEL-TO-DO.md`, `docs/TEST-STORIES.md` and `docs/TEST-STORIES.csv`, read by `scripts/app_model_stories.py` and `scripts/stories_csv.py`.
