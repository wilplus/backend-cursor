**Label: Reference** · the separate chat script run. It is not a unit test and `scripts/local_ci.sh` does not collect it.

# Chat script harness

Artur, 29 November 2026, asked for this run to stay outside the build. Resumed 6 December 2026 against current main (N734 retired the interactive warm-up questions and the automatic breathing line).

Six personas talk to the live services: the introduction in `speaking_setup`, the evaluative listener question, and an appraisal reply. Each conversation is several turns. A written judge scores every bot reply. When `OPENAI_API_KEY` is set, a model judge is added. Without the key, only the written judge runs.

```bash
python tests/chat_scripts/run.py
```

Results are `tests/chat_scripts/results/latest.txt` (the table) and `latest.json`. The moment-picker check uses the synthetic VV suites from `tests/test_moment_picker_vv.py`. There is no recorded warm-up audio in the repo.
