# Demo script (about 2 minutes)

For the demo video and the live demo. Plain steps, with what to say. Use the **practice** company
(add `?dataset=practice` to the app link) so nothing in the demo spends Final units or touches Final accusations.

**Before recording:** open the app, pick a finished practice run in the top bar, and have one suggested case open
in a second tab. Do not click *Start investigation*, *Request* or *Send* during the recording.

| Time | Show | Say |
| --- | --- | --- |
| 0:00 | Title / Investigation page | "A company with a hundred thousand ledger lines hides six people who cooked the books. Every document costs a unit and wrong accusations count against you. Fraudster Police finds them and proves it." |
| 0:15 | Company and Ledger tabs | "The whole ledger sits in ClickHouse. Thirty rules written in SQL sweep it in seconds, for free, and rank who to look at first. A high score means look here, not guilty." |
| 0:35 | Investigation page with a finished run | "One click starts an investigation. For each lead it requests the one entry that can settle it, reads the documents with Gemini and a rule-based reader, and never pays for the same entry twice." |
| 0:55 | A suggested case page: summary, the three questions | "Every case answers three questions: did they act, is the money tied to them, did they hide it. Each answer links to the document that shows it." Click one document to open it in the viewer. |
| 1:15 | For-and-against section | "Before a case is suggested it goes through a trial: one model argues guilt, one argues innocence, a judge decides. A broken control alone never passes." |
| 1:30 | Case chat: click the microphone and ask "Is this normal for their job?"; then click *Read aloud* | "The auditor can question the case by voice, powered by Gradium. Answers cite entries and documents, and you can open each one." |
| 1:50 | Accusation draft and Review register | "The tool never accuses anyone. It drafts the accusation with all cited entries; one teammate signs off and a different one sends." |
| 2:00 | Results line in the README | "On practice it found all six. Built with Gemini, ClickHouse, Gradium, Aikido and Cloud Run." |

Tips: record at 1280×720 or larger, zoom the browser to 110 %, and keep the mouse still while talking.
If voice is not switched on in the hosted app yet (it needs the Gradium key and a deploy after the Final),
type the question instead and say "typed or spoken".
