# Decisions

> **Label: In force**

19 December 2026 is the cleanup day. From this day, everything in the code needs a reason. The older numbered decisions are gone.

## Kept from before

These were already in the app, and they stay.

- **Chat.** A signed-in person uses the chat frame. Inside it, the person records, then sees a simple bubble and plays the generated speech. Speech generation lives in a separate AI app. This app stores the recording and shows what that app returns.
- **Signup.** A person can sign up and sign in, including password reset. WhatsApp sign-in stays when it is on.
- **Server and Supabase.** The Flask server, Railway, and Supabase stay the setup that runs the app and holds the accounts.
- **Coach page.** A coach has a page. The old tutor panel (setup, Students, Money and You) is gone; the page is `/coach` since 22 December 2026.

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
- The voice chat opens to every signed-in person, not only the founder: the founder is the only tester, and we show our mistakes openly. Each new voice costs one ElevenLabs clone. The 6 enrollment lines must be approved before anyone off the allowlist can start, and draft words are shown only to the allowlist. This replaces "Release the voice chat to the founder only". The rules: `docs/DEV.md`.
- The voice chat lists the person's chats on the left, like Grok, with a New chat button. A new chat goes on from the person's place on the ladder. The chat stays microphone only, with no typed reply. This replaces "no list, no New chat" for the voice chat. The rules: `docs/DEV.md`.
- The ladder: after a take with one thing to work on, the coach gives one tip and the person tries once more. A clean take, and every retry, opens the next sentence. A reading voice (Kokoro) says each sentence the native way, and the open model makes it sound like the person. Each sentence is made once per person and reused. The rules: `docs/DEV.md`.
- The falling-end check compares the last part of the sentence with the speaker's usual pitch, as the Polish rules say, not the first pitch with the last. The old check flagged good, falling takes. The rules: `docs/DEV.md`.
- The founder approved the 6 enrollment lines and the coach tips (`content/enrollment.json`, `content/tips.json`), and the screen-reader names "New chat", "Chats" and "Close". The voice chat now opens to every signed-in person. No rules page.

## 22 December 2026

- Build one simple product that can be sold to the first clients, coaches, without constant upkeep. Start with accent coaches, then public speaking, life and business coaches. For the coach it is a new way to earn; it must be simple for them to use and for the founder to manage. The rules: `docs/BUSINESS.md`, `docs/DEV.md`.
- The founder approved the words of the coach page and the student's practice screen (frontend `src/components/practice/words.ts`) and the starter lists (`content/coach_starters.json`). No rules page.
- The migration of the coach page was released without the outside review, on the founder's word. This one time. No rules page.
- The January MVP is the drill: the person says a known sentence and hears it in their own voice with one pattern fixed at a time, then tries again. At most 3 patterns, the clearest first, never a hard fail, always a way on. No list of mistakes per native language and no native-language choice. Everything else goes away once the drill works. The rules: `docs/DEV.md`.
- In the drill the person learns one sound at a time: they hear their own word, then the whole word said right in their own voice, and then they say it. No syllable is cut out or repeated (it was, until 23 December 2026; those cuts may be why the founder heard jumps) and nothing is stressed. Their own word is always played whole and clean, never as a single sound and without the word before it. All words of a sentence are about equally loud, the first ones too, in their own recording and in the voice said right (founder, 23 December 2026: the first words were louder than the rest); the volume never moves inside a word, so the voice does not sound processed. Their own voice and the voice said right are equally loud. The founder named the voice said right Native You (23 December 2026); at the end the person hears before, after and Native You. A recording ends only when the person clicks, never by itself. A name never stops a sentence and is never corrected. There is one voice per user: a new person is a new user, and there is no button to change the voice (founder, 23 December 2026). While a clip plays, the letters follow it, with the pronunciation in grey below. After the last sound they hear and say the whole sentence. The rules: `docs/DEV.md`.
- The drill is built and tuned on the founder's own computer first, at no cost. After that it runs on Google Cloud Run with an L4 GPU that sleeps when nobody uses it, and wakes when the page opens (`GET /warm`). No GPU runs all day. The rules: `docs/DEV.md`.
- ElevenLabs is out (23 December 2026): it costs money every month and is not needed. In the voice chat the open model learns the voice straight from the 6 readings. Measured with two speakers, that sounds as much like them as with the ElevenLabs file. This replaces "ElevenLabs makes one clone of the speaker". The drill never used it. The rules: `docs/DEV.md`.

## Ideas for after the MVP

The founder's, from 23 December 2026. None of them is decided or built. First the drill goes to 3 people.

- A drawing of the mouth: black and white, very plain, showing for each sound where the tongue and the teeth go. Smallest form: one still picture and one short line for the sounds people get wrong most. Studies are mixed on whether people can copy a tongue from a picture, so it is tested as a picture before anyone animates it. An English teacher checks every drawing.
- How you sound, not only the accent: first a flat voice (a teacher asked for this for people with a Slavic accent, to use between lessons), later a choice such as confident, calm or charismatic. The open voice copies the colour of a voice, not its melody, so this needs its own way to say what is right.
- One language group at a time (Polish, German, Spanish, Italian, Russian, Chinese, Vietnamese). Smallest form: other practice sentences for each group, no change in the code. A list of mistakes per language would replace the decision of 22 December 2026 that there is none.
- A guide who answers questions. The drill already leads the person with fixed lines, one at each step (`docs/DEV.md`); the founder said OK to their words on 23 December 2026. Later a language model (Mistral) could answer when the person types a question. Today only its empty settings exist, it is not connected.

## Today

- The chat has no list, no New chat, and no typed reply. The person records, then sees the bubble and plays the generated clip.
- All AI and algorithms live in a separate app: speech generation, the writer, evaluation, the moment picker, the intervention picker, labeling, and tuning. This app calls that app and shows what it returns.
- The first step is speech generation, shown with a simple bubble. The bubble words need the founder's OK. Copying the clip, voice feedback, and the coach video wait.
- The app sends no mail. Password reset stays with sign-in.
- Transcript, Ideal Text, written feedback, Practise, tokens, About, Blog, bookings, and the unused archives are gone.
- No remaining function stays over cyclomatic complexity 10.
- Privacy and terms stay as they are.

The rules: `docs/BUSINESS.md`, `docs/DEV.md`, `CLAUDE.md`.
