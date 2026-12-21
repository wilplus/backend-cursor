# Decisions

> **Label: In force**

19 December 2026 is the cleanup day. From this day, everything in the code needs a reason. The older numbered decisions are gone.

## Kept from before

These were already in the app, and they stay.

- **Chat.** A signed-in person uses the chat frame. Inside it, the person records, then sees a simple bubble and plays the generated speech. Speech generation lives in a separate AI app. This app stores the recording and shows what that app returns.
- **Signup.** A person can sign up and sign in, including password reset. WhatsApp sign-in stays when it is on.
- **Server and Supabase.** The Flask server, Railway, and Supabase stay the setup that runs the app and holds the accounts.
- **Coach page.** The tutor panel stays: setup, Students, Money and You.

## Also kept, because the app still needs them

These were not in the short list. The app still uses them.

- Recording. The microphone stores the audio. The bubble and the generated clip are shown only when the AI app returns them.
- Privacy and terms.
- Settings: sign-in, delete account, and recording consent.
- The invite link.
- The demo landing and `/example-drill`.
- The founder's Rings and Project deletions.
- Processing authorization. Every recording goes through it.

## 21 December 2026

- Release the voice chat to the founder only. OpenVoice V2 replaces ElevenLabs in that chat. The consent screen is a placeholder: audio is processed only on our servers. Allowlisted emails may see draft sentences. Everyone else keeps today's chat. No rules page.
- The voice chat looks like a Grok bot: a plain speaking screen, with the coding look dropped. The 6 enrollment sentences stay on one screen. No rules page.
- The founder voice chat uses Grok voice. The screen stays raw. The person reads the enrollment lines, the analysis runs, and Grok voice works one spotted accent pattern at a time. After a take, the person hears their own recording and the generated line side by side. OpenVoice is no longer the voice in that chat. The Grok call goes through processing authorization. No rules page.
- `/accent` drops the section "What do I get as a tutor?". The landing and `/example-drill` keep that section. The rules: frontend `docs/DEV.md`.
- ElevenLabs makes one clone of the speaker, once, at enrollment, from the 6 enrollment lines. That clone reads one clean reference file. The person never hears ElevenLabs. An open voice model, such as OpenVoice, clones the voice from that reference file and makes every clip, because open models clone a clean file better than a phone recording. ElevenLabs costs too much for trials and daily practice. An imperfect clone is close enough. Praat does not edit or generate the audio. This replaces Grok voice in the founder voice chat. Fixing sounds comes later. No rules page.

## Today

- The chat has no list, no New chat, and no typed reply. The person records, then sees the bubble and plays the generated clip.
- All AI and algorithms live in a separate app: speech generation, the writer, evaluation, the moment picker, the intervention picker, labeling, and tuning. This app calls that app and shows what it returns.
- The first step is speech generation, shown with a simple bubble. The bubble words need the founder's OK. Copying the clip, voice feedback, and the coach video wait.
- The app sends no mail. Password reset stays with sign-in.
- Transcript, Ideal Text, written feedback, Practise, tokens, About, Blog, bookings, and the unused archives are gone.
- No remaining function stays over cyclomatic complexity 10.
- Privacy and terms stay as they are.

The rules: `docs/BUSINESS.md`, `docs/DEV.md`, `CLAUDE.md`.
