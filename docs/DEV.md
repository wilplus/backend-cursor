# What is in the app today

Evidence is a path. LIVE means a person can open it on main. HIDDEN means a flag or a ring. DEAD means nothing in the tree reaches it. Open pull requests are not in the app today.

## Surfaces

- Web landing, the tutor demo: LIVE. `/` and `/example-drill`. `src/app/page.tsx`, `src/app/example-drill/`.
- iPhone app: LIVE for invited people. User agent `WillpowerLabApp`. `src/lib/nativeAppAgent.ts`.
- Invite: LIVE. `/c/<token>`, backend `POST` join under `routes/v2/chats.py`.
- Sign-in: LIVE at `/login`, `/signup`, `/auth/*`. Backend `routes/auth.py` and `routes/v2/login_code.py`.
- Chat: LIVE for a signed-in person. The frame stays. A typed message gets one reply, "You can record, and you get a trembling result." The model stays wired and is off. The microphone records. `POST /v2/mvp/recordings` stores the audio and returns no trembling number until the detector is wired. `src/app/chat/`, `routes/v2/coaching.py`, `routes/v2/mvp_recording.py`.
- Privacy and terms: LIVE. `src/app/privacy/page.tsx`, `src/app/terms/page.tsx`.
- Tutor panel: LIVE on dev.willpowerlab.com. Setup, Students, Money and You. The founder keeps Rings and Project deletions. Users is gone.
- Sign-in keeps password reset. WhatsApp sign-in stays when it is on. The WhatsApp code is sent by `routes/v2/login_code.py`.
- Health: LIVE. `GET /health` in `app.py`.
- Payments: gone from the app. Tokens are not sold.
- Scheduled work: runs only where its secret is set; the production settings are not in the code. Retention `routes/retention_cleaner_webhook.py`, deletions `routes/deletion_completion_webhook.py`.
- Life panel HTTP routes: DEAD. `config.py` still names them. `routes/life_routes.py` is not in the tree, and `app.py` does not register one.

## Layout

Backend (`wilplus/backend-cursor`): `app.py` builds the Flask app. `routes/` is HTTP. `services/` is the work. `worker.py` runs the queue. `migrations/` is SQL. `tests/` is pytest. `scripts/` is the guards and `local_ci.sh`. `docs/` is this page, `BUSINESS.md`, the decisions log, and `archive/`. `legal/` and `docs/legal/` are the legal pack.

Frontend (`wilplus/frontend-cursor`): `src/app/` is pages. `src/components/` is the screens. `src/app/api/v2/` is the BFF to this backend. `src/lib/` is shared logic. `scripts/` is the guards and `local_ci.sh`.

## Run, check, ship, release

Backend: install `requirements.txt`, set `SUPABASE_URL` to a placeholder for tests (`https://ci-placeholder.invalid`), then `bash scripts/local_ci.sh`. Frontend: `bash scripts/local_ci.sh`.

Branch from `main`, open a pull request, squash-merge when the checks are green. A merge does not deploy. A GitHub Action moves `production` to the newest green `main` every two hours, and Railway and Vercel deploy from that. A merged migration runs at the next release: idempotent, and it never drops anything. Set any environment variable it needs before merging. A new migration gets an outside review first.

## Rules still in force for what is live

The trembling number is the one number a speaker sees, and only when the detector returns one. The loop is record, the trembling result, and the next recording. The app sends no mail. Password reset stays with sign-in. No new words on screen without the founder's OK. Every recording goes through the processing-authorization path (`routes/v2/processing_authorization.py`).

## Locked screens

These stay as they are. A visible change needs the founder's OK. The files are listed in the frontend `scripts/design-locked-files.txt` and `scripts/flow-pages.txt`, which point here.

- The chat frame, including New chat and the microphone.
- The consent screens and Settings.
- The tutor panel.
- Privacy and terms, unchanged.

## Kept as is

- `docs/SPEC-DECISIONS-LOG.md`, append only. This is the founder's decisions. It wins over the code.
- `legal/` and `docs/legal/`.
- `docs/SIGNED-line-bank-2026-10-06.md`, read by `tests/test_line_bank.py`.
- `docs/APP-MODEL-TO-DO.md`, `docs/TEST-STORIES.md`, `docs/TEST-STORIES.csv`, read by `scripts/app_model_stories.py` and `scripts/stories_csv.py`.
- Everything moved to `docs/archive/` is unchanged.

## In flight, not on main

Backend: #2293 a student belongs to one tutor. #2290 stop serving the admin AI page. Older open requests remain listed on GitHub.

Frontend: #1650 a tutor's menu. #1648 remove the admin AI tab, already done by #1649 on main.
