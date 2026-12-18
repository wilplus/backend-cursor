# CLAUDE.md

WillpowerLab. Read [BUSINESS.md](https://github.com/wilplus/backend-cursor/blob/main/docs/BUSINESS.md) and [DEV.md](https://github.com/wilplus/backend-cursor/blob/main/docs/DEV.md). The founder's decisions are [docs/SPEC-DECISIONS-LOG.md](https://github.com/wilplus/backend-cursor/blob/main/docs/SPEC-DECISIONS-LOG.md). Where those disagree with the code, the docs win.

## Never

1. The trembling number is the one number shown to a speaker, in a normal chat bubble (N832). No other scores, numbers or verdicts. Their own 1 to 10 answers are never shown back.
2. No coach sees the machine's guess before answering.
3. Never break record, the trembling number, the next recording. The microphone stays in the chat.
4. No new words on screen without the founder's OK.
5. Privacy and terms stay as they are until the founder updates them.

## How to ship

Branch from main, open a pull request, and squash-merge when the checks are green. Run `bash scripts/local_ci.sh` before pushing. A merge does not deploy. Production moves every two hours from green main. A merged migration runs then: make it idempotent and never drop anything. New migrations get an outside review before merging.

## How to test

Test what a speaker, coach or the founder cares about: public routes, service contracts and outcomes. Do not test libraries, the database driver or the framework. No coverage target. Cover sign-in, the chat reply, record, the trembling number, consent and deletion.

## Security

Never ask for or reuse passwords, tokens or keys in chat. Keys go into environment settings. Every recording and every provider call goes through the processing-authorization path.
