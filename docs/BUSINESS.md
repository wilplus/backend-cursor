Purpose: (the founder writes this line)

## What it does today, and for whom

A tutor opens willpowerlab.com and sees a demo of the chat their students would get (`src/app/page.tsx`, `src/app/example-drill/`). The words are in `src/app/example-drill/exampleDrillCopy.ts`: a Feedforward drill (a flat voice, then a charismatic one), an extra Voice feedback drill shown as an animation, and a place for the tutor's coach video. The same page stays at `/example-drill`. There is no sign-in and no call to action on that web page.

The iPhone app is a Capacitor shell. The server knows it by a user agent containing `WillpowerLabApp` (`src/lib/nativeAppAgent.ts`). That app opens the invitation page: sign in, a link field, and the waitlist.

Someone with an invite opens `/c/<token>` (`src/app/c/[token]/page.tsx`). Sign-in is at `/login`, including password reset and WhatsApp when it is on. A signed-in person is sent to `/chat`. Privacy is at `/privacy` and terms at `/terms`.

A coach sells practice between lessons. The coach shares one link. A student joins, records what the coach asks, and gets back one thing to fix with the coach's own video. The student tries again and hears before and after. The coach answers with one tap, and records each video once. The same loop works for accent, public speaking, business and life coaches; only the lists change. The coach page is `/coach`.

Everyone else who signs in opens `/chat`. The chat frame stays. Inside it, the person records. This app stores the recording and asks the separate AI app for a simple bubble and the generated speech. The chat shows the bubble and plays the clip only when the AI app returns them. The menu keeps the name, the email, Settings, Privacy in the iPhone app, and Sign out. Settings keeps sign-in, delete account, and recording consent.

The old tutor panel, Rings and Project deletions are gone.

## What is charged today, and where

The app takes no payment. The founder switches a coach on or off (`coach_users.is_active`) and invoices them outside the app. The coach charges their own students. The demo does not charge. Tokens are not sold.

## Decided, and not built

The separate AI app is connected later, at `AI_APP_URL`. Until it returns a bubble and a clip, the recording is stored and the chat shows neither. Speech generation, the writer, labeling, and tuning live in that other app.

## Hidden

Nothing from the old panel is shown.

## Gone

Transcript, Ideal Text, written feedback, Practise, tokens, About, Blog, bookings and product mail are gone. Privacy and terms stay as they are. The app sends no mail. Password reset stays with sign-in.
