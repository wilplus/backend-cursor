Purpose: (the founder writes this line)

## What it does today, and for whom

A tutor opens willpowerlab.com and sees a demo of the chat their students would get (`src/app/page.tsx`, `src/app/example-drill/`). The words are in `src/app/example-drill/exampleDrillCopy.ts`: a Feedforward drill (a flat voice, then a charismatic one), an extra Voice feedback drill shown as an animation, and a place for the tutor's coach video. The same page stays at `/example-drill`. There is no sign-in and no call to action on that web page.

The iPhone app is a Capacitor shell. The server knows it by a user agent containing `WillpowerLabApp` (`src/lib/nativeAppAgent.ts`). That app opens the invitation page: sign in, a link field, and the waitlist.

Someone with an invite opens `/c/<token>` (`src/app/c/[token]/page.tsx`). Sign-in is at `/login`, including password reset and WhatsApp when it is on. A signed-in person is sent to `/chat`. Privacy is at `/privacy` and terms at `/terms`.

A signed-in person opens `/chat`. The chat keeps its list, New chat, the text box and the microphone on the right of the text box. A typed message gets one reply: "You can record, and you get a trembling result." A recording is stored. The trembling number appears in a normal grey bubble only when the detector returns one. Until then the bubble has no number. The menu keeps the name, the email, Settings, Privacy in the iPhone app, and Sign out. Settings keeps sign-in, delete account, and recording consent.

The founder opens dev.willpowerlab.com. The tutor panel is setup, Students, Money and You. The founder keeps Rings and Project deletions.

## What is charged today, and where

The demo does not charge. Tokens are not sold.

## Decided, and not built

The trembling detector is wired later. Until it returns a number, the recording is stored and no number is shown.

## Hidden

Mistral stays wired and off. Rings are rows the founder turns on (`services/rings.py`, `/admin/rings`).

## Gone

Transcript, Ideal Text, written feedback, Practise, tokens, About, Blog, bookings and product mail are gone. Privacy and terms stay as they are. The app sends no mail. Password reset stays with sign-in.
