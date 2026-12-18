Purpose: (the founder writes this line)

## What it does today, and for whom

A tutor opens willpowerlab.com and sees a demo of the chat their students would get (`src/app/page.tsx`, `src/app/example-drill/`). The words are in `src/app/example-drill/exampleDrillCopy.ts`: a Feedforward drill (a flat voice, then a charismatic one), an extra Voice feedback drill shown as an animation, and a place for the tutor's coach video. The same page stays at `/example-drill`. There is no sign-in and no call to action on that web page.

The iPhone app is a Capacitor shell. The server knows it by a user agent containing `WillpowerLabApp` (`src/lib/nativeAppAgent.ts`). That app still opens the invitation page (sign in, a link field, the waitlist), not the demo (`src/app/page.tsx`).

Someone with an invite opens `/c/<token>` (`src/app/c/[token]/page.tsx`). Sign-in is at `/login`. A signed-in person is sent to `/chat`. Privacy is at `/privacy` and terms at `/terms`.

The founder opens dev.willpowerlab.com. The panel opens on an empty Home, with Users and Rings in the menu and Project deletions as a page (`src/app/admin/`). The AI page and the CEO page are gone from the frontend; the backend still serves their routes (`routes/v2/ai_page.py`, `routes/v2/ceo.py`).

## What is charged today, and where

The demo does not charge. Token prices are off unless `TOKEN_PRICING_ENABLED` is set; the default in `config.py` is `0`. The Stripe webhook is `POST /v2/internal/stripe/webhook` (`routes/internal_webhooks.py`).

## Decided, and not built

- N827. A tutor's own panel: their students, their name, their domain, and a monthly price paid into their Stripe account. Step 1 is on main: the AI page and the CEO page are gone from the panel, which opens on an empty Home (frontend #1649). Step 2, a student belongs to one tutor, is open pull requests (backend #2293, frontend #1650).
- N828. A small policy, trained outside the app, chooses an intervention. Not built.
- N830 and N831. The tutor panel: one action per screen, phone first. The first time, four screens: name, price, Stripe, invite link. Then three tabs: Students, Money and You (N831 changes N830's top tabs). The tutor sets one price, the app per month (part of N827 step 5). Calls wait (N831). Not built.
- N812 and N813. Remove the speaker app and leave the admin and the chat. Not built. N826 keeps the demo and `/example-drill`.
- N832. The MVP is login, the chat frame, a recording and a trembling number. The chat answers once: the student can record and get a trembling result. The model stays wired and off. New chat and the microphone stay. Practise goes. The coach has login and the N831 panel. No mail. Privacy and terms stay. The detector is wired later. Not built.

## Hidden

Built, and off unless a flag or a ring is switched on. The boot flags are `services/gate_flags.py` (`GATE_FLAGS`). `TOKEN_PRICING_ENABLED` defaults off (`config.py`). Dev tasks default off (`DEV_TASKS_ENABLED`). Rings are rows the founder turns on (`services/rings.py`, `/admin/rings`).

## Retired in the log, still in the code

N812 and N813 retire the speaker app on willpowerlab.com except privacy, terms, and (by the later N826) the demo. The recording, the Ideal Text, the feedback walk and the chat are still in both repos. N827 is the later word for the panel, and it is not built on main.
