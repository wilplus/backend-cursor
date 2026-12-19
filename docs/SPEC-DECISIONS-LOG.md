# Decisions

> **Label: In force**

19 December 2026 is the cleanup day. From this day, everything in the code needs a reason. The older numbered decisions are gone.

## Kept from before

These were already in the app, and they stay.

- **Chat.** A signed-in person uses the chat frame: the list, New chat, the text box, and the microphone on the right of the text box.
- **Signup.** A person can sign up and sign in, including password reset. WhatsApp sign-in stays when it is on.
- **Server and Supabase.** The Flask server, Railway, and Supabase stay the setup that runs the app and holds the accounts.
- **Coach page.** The tutor panel stays: setup, Students, Money and You.

## Also kept, because the app still needs them

These were not in the short list. The app still uses them.

- Recording. The microphone stores the audio. The trembling number is shown only when the detector returns one.
- Privacy and terms.
- Settings: sign-in, delete account, and recording consent.
- The invite link.
- The demo landing and `/example-drill`.
- The founder's Rings and Project deletions.
- Processing authorization. Every recording goes through it.

## Today

- A typed message gets one reply: "You can record, and you get a trembling result." The model stays wired and off.
- The app sends no mail. Password reset stays with sign-in.
- Transcript, Ideal Text, written feedback, Practise, tokens, About, Blog, bookings, and the unused archives are gone.
- No remaining function stays over cyclomatic complexity 10.
- Privacy and terms stay as they are.

The rules: `docs/BUSINESS.md`, `docs/DEV.md`, `CLAUDE.md`.
