# CLAUDE.md

WillpowerLab. Read [BUSINESS.md](https://github.com/wilplus/backend-cursor/blob/main/docs/BUSINESS.md) and [DEV.md](https://github.com/wilplus/backend-cursor/blob/main/docs/DEV.md). The founder's decisions are [docs/SPEC-DECISIONS-LOG.md](https://github.com/wilplus/backend-cursor/blob/main/docs/SPEC-DECISIONS-LOG.md). Where those disagree with the code, the docs win.

## Never

1. No scores, numbers or verdicts shown to speakers. Feedback is in words. A processing-progress percentage and a token price are allowed, and so is a count of where the speaker is in their plan. Their own 1 to 10 answers are never shown back.
2. No coach sees the machine's guess before answering.
3. Never break record, process, Ideal Text, next Take. Before a later Take, the feelings check includes Skip.
4. No new words on screen without the founder's OK.
5. The Ideal Text is only what the speaker said in their latest Take. Old versions stay.

## How to ship

Branch from main, open a pull request, and squash-merge when the checks are green. Run `bash scripts/local_ci.sh` before pushing. A merge does not deploy. Production moves every two hours from green main. A merged migration runs then: make it idempotent and never drop anything. New migrations get an outside review before merging.

## How to test

Test what a speaker, coach or the founder cares about: public routes, service contracts and outcomes. Do not test libraries, the database driver or the framework. No coverage target. Cover record, Ideal Text, feedback, the next Take, consent, deletion and payments.

## Security

Never ask for or reuse passwords, tokens or keys in chat. Keys go into environment settings. Every recording and every provider call goes through the processing-authorization path.
