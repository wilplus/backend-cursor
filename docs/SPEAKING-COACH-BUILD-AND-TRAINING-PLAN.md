# Speaking Coach build and training plan

> **Label: Reference** · working build plan and data scientist handoff, updated 2026-12-01. Confirmed decisions are recorded as N727, N729, N730, N733 and N734 in the [decision log](SPEC-DECISIONS-LOG.md). Real Take review in the Waiting Room and audio-led appraisal practice are approved for implementation. The starter rubric, sample targets and release tests below are working proposals.

## Build plan

### Confirmed decisions

| Decision | Product behavior |
| --- | --- |
| Real Takes supply the examples | Start with ordinary Takes from early testers. The system proposes useful fragments from eligible recordings for the admin Waiting Room. A genuine retry can supply the human After. An optional demonstration can fill a gap in the Library. |
| The Waiting Room supports missed moments and exact boundaries | Open an eligible Take in the Waiting Room. Narrow a nominated clip or select a missed fragment from the original Take. Replay the selection and describe what you heard before seeing the machine's suggestion. Correct the coaching for those same words and time range. |
| Review is the source of labels | The founder reviews the exact Before and separately approves or edits the rephrase, the vocal direction and the appraisal coaching when each is appropriate. Keep the approved audio and any human better take in the Library. |
| Mistral Small 4 writes the coaching | Start with hosted inference and preserve the option to serve the same base and trained adapter on infrastructure we control. |
| Voxtral TTS 3 is the first choice for generated chat audio | Test that it follows the required delivery instructions and starts playing promptly in the same chat bubble. Keep the manual demonstration as a separate recording. Faithful conversion of that recording into the speaker's voice needs its own capability test. |
| Appraisal practice uses a spoken example | Demonstrate a way to deliver the selected fragment. Name a resource the speaker can draw on. Measure delivery on an exact retry and use the speaker's own account when discussing how the moment felt. |
| Threat and challenge guide appraisal (N733) | Use audible activation as an acoustic cue. Ground appraisal in the speaker's account of the demands and resources. Positive or negative valence is excluded from Picker matching, coaching decisions and success criteria. |
| Capture the voice reference in the background (N734) | Use measured speech from ordinary Takes and saved chat recordings. The chat and Take stay available while the reference builds. |
| Targeted voice feedback (N736) | The developer workbench can audition pace Sniper, pauses, relative loudness and pitch variation one at a time. The speaker-facing loop follows its existing release plan. |

### Build order

1. **Bring real fragments into the Waiting Room.** Reuse the Take's timestamped transcript, complete thoughts and exact audio boundaries. Record why a candidate was nominated. Start with up to three candidates per Take when enough usable speech exists. Surface a possible improvement, a possible strength and a sample from the rest. Keep the original Take-to-Ideal Text flow independent of the queue.
2. **Make the review two steps.** The reviewer first sees the clip and transcript and records an independent judgment under the blind-coach boundary. Then show the VV Suite and the proposed action in the admin review. Retain the blind decision separately from the approval or correction of a proposal. Allow the reviewer to nominate a better fragment from the same Take.
3. **Generate a candidate After.** Mistral receives the transcript, the speaker's aim or reported concern when available, and reliable evidence about that fragment. It returns an observation, an action and any needed rephrasing, vocal direction or appraisal text. Voxtral renders the current review version with the documented pace and emotion controls. The app keeps the spoken words, voice and guidance revision together.
4. **Preserve each review decision.** Accept the exact preview the founder heard. A wording edit, a change in direction or a human recording creates a new reviewable revision. Preserve a linked human better take and its source. Keep skip decisions and their reasons in the authorized dataset for ranking.
5. **Serve short examples in the chat.** Keep the corrected words and action available as the audio streams into the same bubble. For a finished line, try the streamed speech endpoint first so the browser can play audio before the whole file is ready. Test Polish and English on a fresh and a warm connection, with the same words and different directions. Measure elapsed time from the speaker's completed turn to playable audio and from the finished corrected line to the first playable chunk. The proposed playback target is within three seconds after the corrected line is ready. Record median and slow-case latency before choosing a release target.

[Voxtral streaming](https://docs.mistral.ai/studio/audio/text-to-speech/stream-speech) · [Emotion and pace controls](https://docs.mistral.ai/studio/audio/text-to-speech/emotion-tags)

### Waiting Room review of real Takes

N740 gives eligible chat Takes the developer Waiting Room. Recorded and imported examples open under **Experiments → Recorded examples**. The Waiting Room counts a Take as reviewed after its first saved judgment other than **Unsure**. Its first Picker collection counter counts each exact fragment once, with a starting target of 200 reviewed fragments. A separately held-out dataset and the eligibility checks still apply before training.

1. Once an eligible Take is ready, put its proposed clips in the Waiting Room. From the same screen the reviewer can open the original Take, even when it has no Picker nomination.
2. Let the reviewer select a start and end on the original timeline or narrow a candidate. Play those bounds and show the corresponding transcript. Save the original Take, the exact selection, where the candidate came from, and the original nomination when it exists. Keep the recording itself intact.
3. Before showing any machine suggestion or measurements, save the reviewer's decision and their own description of what they heard. For example, select the last four words and write “The key phrase speeds up and gets hard to follow.” The reviewer can also say the clip needs no correction.
4. Open the coaching proposal for the selected fragment when available. Let the reviewer approve, correct, or supply the relevant wording, vocal guidance, or appraisal. Use the existing Before and After review and Library for accepted examples. Keep the independent observation, original proposal and exact approved outputs linked to the selection.
5. In the first end-to-end check, verify a nominated clip, a narrower correction inside it, and a missed fragment added directly from the Take. Confirm the saved review and replay still refer to the same words after reload, and that an ineligible Take cannot enter this flow.

N736 fills the review with one exercise, words to rehearse, a retry instruction and a delivery aim after the independent observation. The Picker’s highest contributing supported cue and the direction of its signed deviation select the starting exercise. A narrowed, unmatched or unsupported clip starts with a simple rehearsal of its own words. The coach can replace the type, direction, words and guidance, or choose no exercise. The live preview measures one axis on the coach’s microphone locally. It serves as an audition, and the pace view shows the existing cadence signal.

For the N727 Mistral instruction, the workbench sends the selected transcript, practice line, assigned exercise and direction, marked pause boundary, language and rule-based cue through the recording owner’s provider authorization. Mistral writes the instruction as reviewable text. Generation runs on submission of a new blind observation, and unavailable or unusable drafts use the rule-based instruction. Reopening or retrying a saved review reads the original. The original proposal stores the instruction with its provider, model and prompt version. The approved revision stores the coach’s edited instruction. For later fine-tuning, join the original and approved instructions by review and exact fragment. When a coach changes the exercise or target, that is a separate Picker correction, and the approved instruction belongs to the new target.

The coach can generate an audio preview for an eligible short, exact fragment with a supported adjustment to its original delivery. A rewrite or an unavailable preview can use a coach-recorded example. A textual example can stand on its own. The original proposal and each decision remain in the review history. Library shows the latest approved version and replays its exact retained audio. A rejected revision is available in the Take’s history. An authorized later Take can still be linked.

Track coach corrections and speaker outcomes independently. Coach corrections label the intervention that fits the moment. The speaker’s retry can provide delivery evidence from comparable recordings, and the speaker can report manageability and relief independently. Those records can be evaluated together using the exact offered intervention and retry as the link. A coach approval is a suitability decision. The workbench records it before any later evaluation or training update.

Frozen purges from the exact predecessor can resume when the catalog differs only by the review table and their sealed scope contains no reviews. New writes cannot enter such a scope, and new seals include the review table.

### Appraisal practice in the chat

When a speaker types about preparing for an upcoming talk, help them rehearse and offer the existing first recording action in the selected chat. Ask about timing if it is still open. Delivery observations require evidence from the exact recording they describe.

Prioritize the last 15 minutes before a speech, call, or public appearance. If the feared moment is unclear, ask one brief question to identify it. Reframe that specific moment using a resource the speaker can draw on, play a short feedforward example where available, and invite the speaker to talk through the challenge in their own words. The coach can continue while optional measurements run.

1. Use the existing exact-clip reference and the speaker's stated goal or concern. Name one concrete resource from the conversation or recorded words, such as a clear example they already know how to explain. Demonstrate the selected line with one audible delivery change in a playable AI Audio bubble. Mistral writes the line and the internal delivery direction. Voxtral renders the example when the provider is set up. A normal appraisal reply rarely needs a spoken instruction about pace, pitch or volume.
2. Link one small-mic retry to the source recording, exact fragment and offered example. Compare attempts only for the same speaking point and a predefined delivery aim. Handle a missing player or unusable retry without promising audio or claiming improvement. Keep the Take flow independent of the audio generation and measurement.
3. Compare supported audible cues on authorized versions of the same fragment, with comparable recording conditions. Keep the source, quality and delivery aim with the comparison. The voice reference describes delivery. Ask the speaker about the demands and resources of the moment when that distinction is unclear.
4. Record appraisal separately from delivery. Threat is the speaker's sense that the demands exceed their available resources. Challenge is the sense that they have the resources to meet the demands. Use what the speaker says about those demands and resources, or leave the appraisal open. Reuse an optional question about how manageable the same speaking point felt, or ask which resource helped. Save the speaker's report with the retry. Feeling better equipped is evidence of a reframe even when nerves remain or delivery still needs work. Let the next delivery issue wait unless it still blocks their goal or they ask for more.
5. Test a retry that meets its audible goal, a fast but intentional transition, a noisy clip, and a speaker who feels more equipped while delivery still needs work. Ask one focused clarification only when the answer would change the next action. Use the speaker’s own words and offer a concrete action without a canned breathing or pacing tip.

### Calendar15

Calendar15 sets up a short solo rehearsal with WillpowerLab just before a real speaking event. The speaker sets one deadline in the relevant chat and can use it independently of the multi-Take practice plan. Reuse the standalone date picker (N739) and add time and time zone. The calendar invitation is for the solo rehearsal. The earlier Plan, live coach booking and booking calendar are retired under N739. The General Design workstream owns the rehearsal presentation and final copy. This section is the mechanics proposal and test plan.

#### Setup and editing

1. In a new chat, offer the deadline once the speaker identifies an upcoming talk, call or public appearance. Use any date and time they already gave and confirm the resolved local time. If they only know the day, save it and leave Calendar15 unscheduled until they add the start time. A short action in the same chat also opens setup on demand. Chat, upload and recording stay available throughout.
2. Show the saved deadline and proposed rehearsal interval together. When the speaker schedules a rehearsal, ask “Which email should I send the rehearsal invite to?” The first field starts empty. For every later rehearsal, ask again and show the last confirmed address as the editable suggestion. The confirmation shows the exact address and rehearsal time. One deliberate **Send invite** confirms both. Typing an address, accepting an earlier invite or opening the app does not authorize a new send. Retain the last confirmed address privately for the next suggestion.
3. Offer the connected-calendar or single-event file path as an alternative to an emailed invite. Let the speaker choose Google Calendar, Outlook or Microsoft 365, or Proton Calendar and remember the choice for subsequent offers. Returning from provider consent restores the pending action and preview. Create the event after the speaker confirms the destination and block. Use one delivery path for the same calendar to prevent duplicate events and reminders.
4. Give the saved card one way to edit the talk date, time or zone and to adjust or remove the rehearsal block. Default timing follows edits to the deadline. Keep a custom time while it still leaves time to rehearse and transition. If the custom time falls after the new deadline, show the replacement slot and ask the speaker to confirm it. Cancel the rehearsal separately from clearing the speaking deadline. Keep the actual meeting's calendar entry under its original owner.
5. The dashboard for this work is the chat card. A save is acknowledged when the new time is durable in WillpowerLab. Show calendar write and email send status separately. An invite sent to the confirmed address may still need the speaker to accept it in their email app. If delivery fails, keep the time and offer retry or edit address. When permission is blocked, the speaker can export the event or start from chat. Never report that a file download was a calendar save.

#### Timing and entry

For a talk at **13:00 Europe/Warsaw**, suggest **12:45–12:50** with one calendar notification at **12:45**. Target **two to three minutes** of activity and leave the rest of the block for opening the link or settling in. Reserve **12:50–13:00** for the speaker to switch devices, get on stage or join the call. Offer a different slot when the speaker is busy then. The default applies to the actual start time of the speaking moment.

| Time available | What opens |
| --- | --- |
| Earlier than the last 15 minutes | The saved time and an option to rehearse now. On-demand rehearsal also works without a deadline. |
| 5–15 minutes before | One cue or resource-based reframe, one short example when ready, and one optional spoken try. The line stays available to carry into the talk. |
| 2–5 minutes before | The cue and one optional repetition, about 30–60 seconds. |
| Under 2 minutes before | Show the cue immediately and let the speaker return to their event. |
| At or after the scheduled start | Show that the scheduled slot has passed, with a way to edit the time if the event moved. Keep ordinary chat available. |

The 15-minute lead and the rehearsal length are product defaults. Brooks tested a short reappraisal immediately before a prepared speech. Jamieson and colleagues tested reframing arousal as useful during a stressful task. Research on pre-performance routines in sports supports the general idea of a short repeatable routine, with limited transfer to public speaking. The reviewed research does not establish an optimal minute or duration for this app. Test the default with real speaking events. [Brooks](https://www.apa.org/pubs/journals/releases/xge-a0035325.pdf) · [Jamieson et al.](https://pubmed.ncbi.nlm.nih.gov/PMC3410434/) · [Rupprecht et al.](https://doi.org/10.1080/1750984X.2021.1944271)

Use the protected transition time and user-adjustable slot seen in Outlook meeting breaks, Calendly buffers and Reclaim's preparation blocks. Their examples inform the scheduling interaction. [Outlook](https://support.microsoft.com/en-us/outlook/calendar/end-meetings-early-or-start-late) · [Calendly](https://calendly.com/help/scheduling-faq) · [Reclaim](https://reclaim.ai/features/buffer-time)

PowerPoint's Speaker Coach makes the start of private rehearsal deliberate. Toastmasters suggests briefly revisiting the opening and closing before speaking. For Calendar15, show one relevant line first and let the speaker start the mic themselves. [PowerPoint Speaker Coach](https://support.microsoft.com/en-us/powerpoint/rehearse-your-slide-show-with-speaker-coach) · [Toastmasters](https://www.toastmasters.org/magazine/articles/for-the-novice-six-simple-steps-to-writing-a-fantastic-speech)

#### Calendar event and link

- Proposed event title **Calendar15 · Quick rehearsal**. Proposed event body **Open WillpowerLab for a short rehearsal before your talk.** Include a direct HTTPS link, for example `https://www.willpowerlab.com/chat?calendar15=<opaque-id>`. The same page provides rehearsal entry and time editing. Keep the event free of a conferencing link, talk title, notes or recording data. Mark the event private and reserve the five-minute slot where the provider supports those fields. Use one reminder at block start and suppress competing WillpowerLab notifications unless the speaker deliberately chooses a replacement reminder.
- **Email invitation.** Use the existing calendar mail plumbing with a separate rehearsal payload and the speaker's confirmed address as the sole recipient. A schedule edit sends an update for the same invitation UID with an increased sequence. A cancellation targets that same invitation. Changing the recipient requires confirmation of the new address. Handle retirement of the old invitation separately so the new invite is never sent to the old address. Deduplicate sends by rehearsal, confirmed recipient, and revision, including double clicks and lost acknowledgments. A direct calendar event has no invitees. Verify email invitation and update handling in Google, Outlook and Proton Mail as well as file import.
- **Google Calendar** uses incremental consent when the speaker chooses to connect. Use the least scope for the chosen calendar. For the speaker's owned calendar, start by validating `calendar.events.owned`. Create one app-managed event and update or delete that event by its provider ID. [Google scopes](https://developers.google.com/workspace/calendar/api/auth) · [Event fields](https://developers.google.com/workspace/calendar/api/v3/reference/events/insert)
- **Outlook and Microsoft 365** use the same Microsoft Graph integration with personal and work or school accounts. Use delegated `Calendars.ReadWrite`, request only the speaker's account, and use a `transactionId` for safe creation retries. Some work tenants require administrator approval. Offer the file path when connection is blocked. [Microsoft create event](https://learn.microsoft.com/en-us/graph/api/user-post-events?view=graph-rest-1.0) · [Event fields](https://learn.microsoft.com/en-us/graph/api/resources/event?view=graph-rest-1.0)
- **Proton Mail / Proton Calendar** use a single-event `.ics` import. Support the documented Proton web import and Android handoff. Verify the iPhone handoff in device QA and provide the web import steps if the client cannot open the file. Offer a fresh export with the same event UID and incremented sequence when edited. The speaker imports the update or edits the entry in Proton. Show the updated time inside WillpowerLab immediately. Use an end-to-end import test for reminders before describing them as automatic. Proton's external subscription is read-only and can refresh on a multi-hour cadence, so an imported event is the launch path. [Proton import](https://proton.me/support/how-to-import-calendar-to-proton-calendar) · [Proton subscriptions](https://proton.me/support/subscribe-to-external-calendar) · [iCalendar format](https://www.rfc-editor.org/rfc/rfc5545)
- **Phone and web.** Reuse the already-associated `/chat` path and native link handler. When a supported calendar client hands the URL to iOS and the app is installed, a tap should open the exact chat and rehearsal. The same link works on the web if the app is absent, outdated or the calendar client keeps links in its own browser. Preserve the target across sign-in, offer app opening where supported, and honor the existing protection for unsaved Takes. Apply verified Android App Links when there is a supported Android build. Treat cold start, warm start and logged-out return as separate device checks. [Apple Universal Links](https://developer.apple.com/documentation/xcode/supporting-universal-links-in-your-app) · [Android App Links](https://developer.android.com/training/app-links/verify-applinks)

#### Build order and release checks

1. **Deadline and entry.** Reuse the existing month grid and deadline edit affordance. Store a chat-scoped date-only deadline or an exact speaking instant with its IANA time zone, a revision and a stable opaque rehearsal ID. Preserve both the talk zone and an optional viewer-local time. Resolve the 15-minute offset on the confirmed instant, and ask again for a nonexistent or ambiguous daylight-saving time. Own all schedule changes on the server. Authorize the calendar URL against the current account and its chat on every open. Set up and rehearse independently of the coach meeting and calendar-slot services.
2. **Calendar delivery.** Build the confirmed recipient and email invite flow alongside single-event export. Test Proton through both inbox and file. Build separate provider adapters for Google and Microsoft. Keep token grants encrypted on the server and store only identifiers, revisions and delivery state needed to maintain the app's rehearsal block. Keep the remembered email in private account settings so the speaker can replace or clear it. The create, edit and cancellation worker uses one latest desired revision per rehearsal. Retries and lost acknowledgments converge to one event. Detect a removed or externally edited rehearsal entry before overwriting it, and let the speaker re-add it or confirm the replacement. Disconnection and chat deletion cancel future app activity and clean up connected records where still authorized. The first release schedules from the time the speaker sets. Selecting and following an existing work-calendar meeting is a separate, explicitly authorized extension.
3. **Rehearsal handoff.** Pass the confirmed chat, deadline, time remaining and one eligible intervention to the General Design surface. Give the speaker their intended phrase or actionable cue right away. Use a recent exact fragment or a resource from the speaker's own words when available. Precompute optional audio when authorized and use text immediately if it is unavailable. Reuse the optional small-mic retry and stop after one rep. A new user or a quiet office can use the cue without recording. Access also remains available when the calendar provider is down.
4. **Before release.** Walk through a new speaker, an existing speaker, a date-only answer, on-demand practice, a changed deadline during provider retry, a cancelled and a moved event, daylight-saving and travel time zones, a denied work account, repeated exports, and a forwarded or expired link. Verify a first blank invite field, a remembered address confirmed for a new rehearsal, a changed address, a dismissed confirmation, a double-tap send, and an update/cancellation of the original invite. Use Google Workspace and personal Google, Microsoft 365 and personal Outlook, and Proton web/iOS/Android. Test the actual reminder and link on a phone, including the browser fallback, sign-in return, active unsaved Take and late mode. Run English and Polish content checks. In a small pilot compare 10- and 15-minute lead times while holding the exercise constant. Check whether people opened it in time, finished before they needed to join, and had a phrase or resource they could use. Collect any readiness or usefulness reflection after the event or away from the countdown.

## Starter coaching rules for founder approval

The rules begin with the speaker's intended audience and goal, the recording and transcript, and repeatable behaviors a reviewer can hear. A measurement can suggest a clip. The reviewer decides whether it matters. “Rushed” is meaningful when a listener might miss the point, and a quick transition can serve the speaker's purpose. Practice rules are hypotheses until retries and later Takes show that they help.

| Rule | Evidence on this clip | First suggestion |
| --- | --- | --- |
| 1. Main point is rushed | The sentence containing the takeaway speeds up or runs into the next thought | Keep the words if they work. Offer a short AI Audio example that lands the key phrase with a clear break, then invite a retry. |
| 2. Point is buried or wording is hard to follow | The main idea arrives late, a phrase is crowded, or listeners need a clearer connection | Offer one shorter line or lead with the existing main point. Preserve the facts and ask the speaker to say it once. |
| 3. Ending fades | The level drops at the important ending and the recording is consistent enough to judge that change | Show an example that carries the key words through the end. Ask the speaker to repeat the line. |
| 4. Meaning needs emphasis or a different delivery | A key word or contrast is hard to hear, or the speaker asks for a specific delivery | Keep the words and demonstrate one audible change, such as a more energetic opening or emphasis on the contrast. |
| 5. Speaker reports fear of the audience or of going blank | The speaker describes the concern and enough context is known | Acknowledge the concern and point to a resource they already have. For an eligible fragment, play one example of how to say it and invite a retry. |
| 6. Speaker is unsure what to say | The speaker says they lack a fact, example or clear argument | Prepare the missing content together, then rehearse one sentence that uses it. |
| 7. A strength worth repeating | The clip contains an observable move that serves the listener | Name the move and suggest where to repeat it. Include the replay when the evidence is audible. |
| 8. No useful correction or unclear evidence | The clip suits the goal, the proposed fix adds little, or recording quality prevents a delivery judgment | Leave the clip alone or ask for one missing detail when the speaker is seeking help. |

[A pause-placement experiment](https://doi.org/10.1017/S0142716417000534) · [Arousal reappraisal during evaluated speaking](https://pubmed.ncbi.nlm.nih.gov/21942377/)

## Data scientist training handoff

The founder workbench is under **AI** at `dev.willpowerlab.com/admin/ai` (N731). Use Waiting Room and Library for collection and approval, Experiments for review and calibration, and Evals for served Picker agreement and comparisons of completed runs. The workbench uses the existing training authorization. Saving a review keeps it for a separately evaluated improvement.

To export the synthetic Polish and English Coach replies regression set, run the existing runner with the provider configured in the eval environment:

```sh
python tests/evals/run_prompt_evals.py --surface speaking_coach \
  --workbench-report coach-replies.json --workbench-version model-and-commit
```

Select one completed report per version in Evals. Each report identifies the suite, evaluation cohort, dataset digest, model revision and a verdict for every case in that set. A Picker comparison can use the same report format with `moment_picker` or `intervention_picker` as its suite. Use `held_out` only for a separately held-out dataset. The synthetic coach export is `golden`. Mark cases without a verdict `unscored`; their results do not count as improvement.

### First reviews

Start with 20–30 clips across several speakers. Include good delivery, plausible errors and ordinary clips. For each clip, capture the Take and exact fragment, the language, the primary listener-relevant observation in the reviewer's own words, and a Keep, Improve or Skip decision. When a reviewer prefers a different fragment, record that choice. After the blind judgment is saved, capture the proposed and final rephrase, delivery direction and appraisal text separately. Mark each reviewed output as accepted or edited. If a repeat exists, link the exact retry and record which behavior improved, stayed the same or remained unclear.

**Example staff review.** On a 12-second clip from a real Take, mark Improve and write “The last sentence rushed the main point.” Keep the original wording, approve the direction to land the key phrase with a short break, and listen before accepting the render. Leave the appraisal field empty if the speaker has given no concern to address. If the retry exists, link it so a reviewer can check that the change occurred.

One review means one annotated selection. A single clip can also supply one approved rewrite and one delivery example if both outputs were reviewed. Record whether the Picker nominated the selection, picked an overlapping window, or missed it entirely. A reviewer-nominated fragment the Picker missed is a positive example for candidate coverage. A rejected nomination is evidence for ranking, and a narrower human selection is evidence for window boundaries. Judge coverage on reviewed Takes before judging how well the Picker ranks the candidates it found. Keep relative times on the original recording and compute features on the final selection when its bounds change. Candidate labels and approved text have different training purposes.

### When each run begins

| Component | Input and target | Practical starting point |
| --- | --- | --- |
| Picker | Ranked candidates from the same Take, reviewer choices, rejected candidates and whole Takes where the reviewer would skip. Learn which fragment deserved attention and how useful a retrieved Library reference was. | Run the rules now. Fit a small ranker at roughly 200–300 eligible training candidates plus a separate test set. At 40 usable training candidates per week that is about 5–8 weeks. |
| Mistral Small 4 | An eligible original passage, the relevant context and one founder-approved target output. Begin with a narrow rewrite task and include cases where the right answer is to keep the wording. | Collect roughly 100–200 usable rewrite examples plus held-out evaluation cases. At 20 training examples per week that is about 5–10 weeks. Add vocal direction and appraisal in separate evaluations as their cases mature. |
| Voxtral | The exact words, approved delivery direction and playable render, with a human example when available. Rate the audible change, intelligibility, and faithfulness to the words. | Test before the first chat release. Improve how written instructions map to speech controls from these judgments. |

Budget roughly 10–15 hours of review for 300 candidates at two to three minutes each. Timed rerenders and new recordings can take longer. A reviewed candidate counts toward the rewrite dataset only if the wording decision was actually reviewed and meets that dataset’s criteria.

These counts are pilot estimates. Count reviewed, eligible training items after reserving the evaluation data. Report distinct speakers and contexts with the item count. Held-out speakers and all fragments from their Takes remain together in the test split.

### Private voice reference (N734)

Measure usable speech from the speaker’s normal recordings. The saved chat audio contributes acoustic cues through the existing attachment and erasure path. The Take analysis already maintains a reference across eligible recorded Takes. Both references stay private. Ordinary chat and the first Take are available during collection. The separate questionnaire and Odyssey runner are retired.

### Improvements before GPU training

1. Add approved Before and After examples to the Library. Where an eligible match exists, the Picker can retrieve the reviewed example and the coach can reuse its approved guidance. An updated Library can improve coverage as soon as the retrieval path uses it.
2. Use reviews to update candidate rules, version the coaching prompt, and fit or recalibrate the small Picker model on CPU. Compare each update with the current version on held-out reviews before using it. Save new judgments for these updates and evaluation. Individual reviews leave model weights unchanged.
3. Consider a GPU run only if a repeated gap survives the Library, prompt and CPU Picker updates. A Mistral adapter is for recurring coaching-output errors. Hosted text and audio generation still have runtime costs.

### Run and review a first fine-tune

1. Export a versioned set of eligible inputs and approved outputs, with speaker groups assigned to training, development and test. Freeze the prompts and the base comparison.
2. Run a small compatibility and timing check on the pinned Mistral Small 4 weights and rented infrastructure. Fit a portable adapter against the approved targets. Estimate the full job from measured GPU-hours and the provider’s current hourly rate. The budget should cover separate evaluation runs, storage and setup time. For scale, 32 GPU-hours at 4.39 USD per GPU-hour come to about 140 USD in compute. The hardware and run length come from the compatibility check.
3. Compare the adapter and the base model on the same held-out items. Have the reviewer compare outputs blind to which model wrote them. Check fidelity to meaning, usefulness and when a rewrite should be skipped.
4. Keep the exact checkpoint, adapter, tokenizer, prompt, dataset manifest, evaluation results and estimated run cost together. Use approved-versus-rejected preference pairs for a later preference run when multiple substantive alternatives exist for the same input.
5. Record speaker outcomes separately. On a new Take, did the delivery change carry over, and does the speaker report feeling better equipped for the moment?

The learning work uses the existing training authorization and export checks, including eligible source permissions and withdrawal handling. The normal processing grant supports playback and coaching within its own scope. Review stays asynchronous and private, and the staff view keeps machine measurements out of blind decisions. An experiment or model release follows its own authorization.

[Training corpus and consent](SPEC-training-corpus-and-project-purge.md) · [Mistral Small 4 weights](https://mistral.ai/news/mistral-small-4/) · [GPU rental pricing](https://www.runpod.io/pricing) · [DPO paper](https://arxiv.org/abs/2305.18290)

## Update this plan

Record new founder decisions in the decisions log and update the applicable row or rule here. Keep the review rubric marked proposed until the founder approves its rules. After each training batch, log the usable counts, held-out results, cost and next decision in the run record.
