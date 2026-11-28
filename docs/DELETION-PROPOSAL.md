# Deletion proposal

**Label: Reference** · how something works today; where it differs from the In force docs, they win.

Artur deletes a row only by saying yes (N716, 28 November 2026, 20:54 Warsaw). The slide-scoring row is the exception: he approved it on 28 November 2026 at 21:02 Warsaw, and that code is removed (N717).

The current flow, and the only feature until it has been tried with users (N715):

1. A take is transcribed, turned into the Ideal Text, and every moment gets a VV suite.
2. The chat picks the moment that best fits one of the user's named errors, or comes close, using the N710 picker against the error and right-way pairs, and says which error and where.
3. The chat shows that error's right way, and an approved generated version when one is stored.
4. The user tries it on the chat mic. The attempt gets a VV suite.
5. The movement from the error toward the right way is stored as a number. The reply says closer, further, or about the same.

Already removed from the take job, because Artur named them: memorable-moment scoring (stickiness), feedback-moment suggestions, the walk's marks (`bake_after_ready`), and the say-it-stronger cards. Those modules are still on disk. They are in the table. Slide scoring is gone from the code as well (N717).

| Piece | What it does | In the flow? | Recommendation |
| --- | --- | --- | --- |
| `recording_transcription.transcribe_recording` | Turns the take into words | Yes, step 1 | Keep |
| `ideal_text_block.maybe_assemble_ideal_text` | Builds the Ideal Text from those words | Yes, step 1 | Keep |
| `recording_feedback_scoring.score_recording_feedback` | Measures a VV suite on every moment | Yes, step 1 | Keep |
| `vv_suite.measure` / `for_clip` | The vocal and verbal cues of one moment | Yes, steps 1 and 4 | Keep |
| `take_error_match.announce` | Posts the closest error and the right way into the chat | Yes, steps 2 and 3 | Keep |
| `moment_picker_vv.for_recording` / `suggest` | Matches moments to error signatures | Yes, step 2 | Keep |
| `acted_examples.listing` | The user's named error and right-way pairs | Yes, steps 2 and 3 | Keep |
| `intervention_review.evidence` | Approved generated interventions | Yes, step 3 | Keep |
| `chat_voice_attempt.analyze` | Measures a chat recording, including a VV suite on a try | Yes, step 4 | Keep |
| `take_error_match.movement` | Stores how far the try moved; the words say closer or further | Yes, step 5 | Keep |
| `audio_metrics.analyze_pcm_window` | Pace and pitch on each moment. Voice confidence and the old pace check still read them | Not a step. Still read | Keep until those readers go |
| `lab_send` coach email | Tells the coach a take arrived | No | Keep. A standing promise: every moment reaches a coach |
| `snippet_stickiness.score_snippets_stickiness` and `_score_stickiness` | Memorable-moment score. The take no longer calls it | No | Delete the leftover, when you say yes |
| Slide scoring (`slide_alignment.py`, the claim prompts, `SPEC_SLIDE_CLAIMS`, `SPEC_SLIDE_ENTAILMENT`, the coach coverage route) | On-slide score and the coverage ledger | No | Removed. Artur, 28 November 2026, 21:02 Warsaw. The tap timeline (`slide_advances`) stays, because the Ideal Text still cuts moments by the slide that was on screen |
| `moment_suggestions.generate_for_session` | Feedback-moment suggestions. The take no longer calls it. `MOMENT_SUGGESTIONS_ENABLED` still switches the verbal read's rewrites | No | Delete the leftover and the flag, when you say yes |
| `ideal_text_feedback_bake.bake_after_ready` / `bake_now` / `hold_for_bake` | Builds the walk's marks. The job no longer calls it. The chat's pace offer still reads a stored bake and offers nothing when there is none | No | Delete the leftover, when you say yes |
| `say_it_stronger.dispatch_say_it_stronger` / `wait_for_cards` | Rewrite cards. The job no longer calls them. The coach route `PUT …/say-it-stronger` can still save one | No | Delete the leftover, the route, and the flag, when you say yes |
| `verbal_read.start` / `finish` | A read whose clearer versions were kept for the walk's bake | No. It still runs for up to 5 seconds after ready | Delete from the take job, when you say yes |
| `part_acoustics.fold_session` and `swap_detector.offer_for_take` | Acoustic KPI and a swap offer, before ready | No | Delete from the take job, when you say yes |
| Feedback walk screens (`FeedbackWalk`, the "Feedback walk" chat button) | The mark-by-mark walk. New takes no longer make marks. Older takes can still open one | No | Delete the screen, when you say yes. Until then it stays for history |
| `useDocumentSettle` mark wait | Used to hold the screen for the walk's marks | Was the wait. Now it opens when the Ideal Text is served | Keep the shorter wait. The old mark wait is already not called |
| Corpus **Measure**, Act it, Training review | How the error and right-way pairs, and an approved intervention, get made | Yes, they feed steps 2 and 3. Not the take itself | Keep |

No doc file was deleted. History pages that describe the walk's marks or say-it-stronger as the live path are out of date. They stay until you name one to remove.
