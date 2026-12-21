# Third-party licences

Founder change order, 21 December 2026. Licences checked on that day.

| Component | Use | Licence | OK for commercial use? |
|---|---|---|---|
| OpenVoice V2 converter, official MyShell checkpoint `myshell-ai/OpenVoiceV2` | re-voicing before and after | MIT. Hugging Face model card: since April 2024, V1 and V2 are MIT, free for commercial use. Licence text: `voice/openvoice/LICENSE`. | Yes |
| Montreal Forced Aligner | alignment | MIT | Yes |
| MFA `english_us_arpa` acoustic model | alignment model | CC BY 4.0. Commercial use needs attribution. | Yes, with attribution |
| CMU pronouncing dictionary | expected stress | BSD-style, Carnegie Mellon University | Yes |
| Praat / Parselmouth | measuring, steering | GPL-3.0 | Yes when run on our own server and not distributed. The founder confirms with a lawyer before white-labelling. |
| SpeechBrain ECAPA `spkrec-ecapa-voxceleb` | speaker check | Apache-2.0, model card | Yes |
| ffmpeg | audio conversion | LGPL/GPL, build-dependent | Yes as a separate binary. Do not link a GPL build into our code. |

Not used: Seed-VC, RVC forks marked non-commercial, XTTS v2, F5-TTS weights.
