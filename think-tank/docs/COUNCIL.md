# The Council ("Think Tank Edition")

A live council inside the Think Tank. Give it an idea from a run, or any motion you type, and a small council
argues it out in turns while you watch the lines being written. You hold the gavel. It ends with a verdict.

Text only for now; voices may come later.

## Seats

| Seat | Form | Job | Model by default | Temperature |
| --- | --- | --- | --- | --- |
| Champion | core | makes the best case | the Inventor's route | 0.9 |
| Devil's Advocate | portal | attacks it (the Critic, out loud) | the Critic's route | 0.6 |
| Pragmatist (optional) | lattice | costs it out: build, time, money, timing | the Forecaster's route | 0.4 |
| Scribe | rings | chairs, keeps order, delivers the verdict | the Judge's route | 0.2 |

Three seats to start, four at most. Seats on the same model differ only by their brief and temperature. With Cerys's
brain, every seat is her one model, and the chamber says so. Give the Advocate (or the Scribe) its own provider and
model in the **Council settings** (bottom of Cerys Desktop's Council page, or `council.seat_*` in `data/config.json`) if you
want a sharper argument.

## Order

1. **Opening statements:** Champion, Devil's Advocate, (Pragmatist).
2. **Rebuttal rounds** (1–4, default 2). The Scribe opens each round by naming the real disagreement and putting a
   question to whoever is dodging it. That seat goes first. A councillor addressed by name moves up the queue, or gets
   one extra right of reply per round (shown as **cuts in**).
3. **Closing statements:** (Pragmatist), Devil's Advocate, Champion.
4. **The verdict:** the Scribe rules **adopt**, **adopt with changes** (`amend`) or **kill**. It gives a headline,
   its reasoning, the changes needed, the strongest point for and against (and who made each), and the Pragmatist's
   bottom line. A kill also records **why we passed**. The verdict is saved and shown on the idea.

## The gavel

- **Gavel** (button, or the **G** key): the chamber pauses at once. A line being written is cut off where it stands.
- **Hold the floor:** speak to one seat or to everyone. A seat you address answers you first when the chamber
  resumes; then a seat you cut off picks its point back up. Whatever you say binds every seat for the rest of the
  council (it goes in the prompts' OWNER section).
- **Adjourn → verdict:** end the debate now; the Scribe rules on what was said.
- **Stop:** end it without a verdict (what was said is kept).
- A chamber left paused for 30 minutes closes on its own.

## Budget

Each council has its own caps, separate from runs (Council settings): **max model calls** (default 20) and **max
tokens** (default 80,000), plus **words per turn** (default 80). `deep` (default true) lets Cerys's brain think briefly
(`reasoning_effort: low`) before each seat streams its line. Three seats with two rounds use about 11–13 calls.
If money runs short, the council skips rebuttal rounds and goes to closing statements. It always keeps enough back
for the verdict, which may go past the caps by its own call (and one retry if its JSON is unusable).

## Using it

- **Cerys Desktop's Think Tank tab:** the **Council** section (rail and section tabs, before Settings). Pick an idea or write a
  motion, add an optional constraint, choose the rounds and whether to seat the Pragmatist, then **Convene**. On an
  idea card, use **Convene the council**; the latest verdict shows on the idea. The chamber shows each seat's shape
  flickering while it speaks, lines stream as they are written, and **Gavel** (or **G**) hands you the floor. Past
  councils open their full transcript, download as Markdown, and can be deleted from the right-click menu. Council
  settings (rounds, words per turn, caps, the Pragmatist, a model and temperature per seat) live on the same page.
- **On the answers to a question, or a whole run**: **Let the council debate these**, or `run.py council --run ID`. The best answer is the motion and the others are its rivals, so the
  Advocate can argue for one of them.
- **About Cerys Desktop, or on an Ask:** the seats get background from Cerys Desktop's own documents when it is about Cerys Desktop, and every seat has to be on a model of this computer; otherwise it says so and doesn't start.
- **Command line:** `.venv/bin/python run.py council --idea 12` or `--motion "…"`. Also takes `--rounds N`,
  `--pragmatist/--no-pragmatist` and `--constraint "…"`. Lines print as they're written. Ctrl+C adjourns (the
  verdict on what was said); a second Ctrl+C stops.
- One council at a time, across Cerys Desktop's Think Tank tab and the command line. It has its own lock (`data/council.lock`),
  so a council and a research run can go at the same time. On one local model they'll queue for it.

## Events protocol (what Cerys Desktop runs)

`run.py council (--idea ID | --motion TEXT) --events --origin Cerys Desktop` prints one JSON object per line:

Cerys Desktop's Think Tank tab runs it in the think-tank's own venv as a child process in its own session, with
`--from-stdin`. For a typed motion the first stdin line is `{"motion": "...", "constraint": "..."}` (both keys
optional); for an idea, `--idea ID` is in the arguments and only `{"constraint": "..."}` goes on stdin. That keeps
the owner's words out of process arguments, which other local users can read. The owner's gavel commands follow on
the same stdin. The child holds `data/council.lock`, so one council runs at a time across Cerys Desktop and the CLI.

| event | fields |
| --- | --- |
| `created` | `council_id, motion, source_kind, idea_id, run_id, seats[{key,label,form,duty,provider,model,temperature}], rounds, words, usage, warning` |
| `phase` | `phase` (`opening`/`rebuttal`/`closing`/`verdict`), `round, rounds, label` |
| `turn` | a line starts: `seq, speaker, kind` (`speech`/`chair`/`verdict`), `phase, round, cut_in, answering_owner` |
| `delta` | `seq, text` (the next piece of the line) |
| `line` | a finished line: `seq, speaker` (a seat or `owner`), `kind` (+`floor` for the owner), `phase, round, addressed, cut_in, interrupted, answering_owner, text, created_at` |
| `drop` | `seq`: a line that came to nothing (a failed call); remove it |
| `gavel` / `resumed` / `ending{how}` | the chamber paused, went on, or is adjourning/stopping |
| `verdict` | `verdict{verdict,label,headline,reasoning,changes,strongest_for,strongest_against,pragmatist,passed_because,spoken}` |
| `usage` | `calls, tokens, max_calls, max_tokens` |
| `log` | `level, message` |
| `done` | `council_id, status, verdict, notes, error, usage, finished_at` |
| `error` / `busy` | `message` (+ `council_id` of the one in session for `busy`) |

Commands go on **stdin**, one JSON object per line: `{"cmd":"gavel"}`,
`{"cmd":"address","to":"advocate"|"all"|…,"text":"…"}`, `{"cmd":"resume"}`, `{"cmd":"adjourn"}`, `{"cmd":"stop"}`.
SIGTERM stops (no verdict). Statuses: `completed`, `adjourned` (cut short, with a verdict), `stopped` (no verdict),
`partial` (argued, but the verdict failed) and `failed`.

### Inside Cerys Desktop

- **Commands:** `thinktank_council` (the Council page: seats and their routes, settings, past councils, the live
  state), `thinktank_council_get {id}` (one council: every line, verdict, Markdown transcript),
  `thinktank_council_start {idea_id? | motion?, constraint?, rounds?, pragmatist?}`, `thinktank_council_cmd {cmd,
  to?, text?}` and `thinktank_council_settings_set {council}`. All are gateway-allowlisted; `data_delete` with
  `what: "thinktank_council"` deletes a past council (a council in session is refused).
- **Events:** the controller republishes the child's events as `thinktank_council` on the normal SSE/stdio stream,
  cut down to known fields and capped before they reach the UI (4000 characters a line, 300 live lines, 20 log
  entries, 10 notes); the database keeps the full argument. Cockpit-added events are `launch` (a council started),
  `exit` (the child ended; status/code/error) and `deleted` (a council record was removed). Locking or quitting
  Cerys Desktop stops the child with SIGTERM (no verdict; what was said is kept).
- **UI:** the **Council** section of the Think Tank tab (left rail and section tabs, before Settings, plus the
  command palette entry **Think Tank · Council**). `CouncilView.svelte` is the full page: convene form, live chamber,
  gavel/floor controls, verdict, past councils table with transcript detail and Markdown download, and the Council
  settings panel. `SeatShape.svelte` draws each seat's form with Cerys's shape builders (`forms.js`: core, portal,
  rings, lattice) and flickers it while that seat speaks. `ThinkTankRail.svelte` shows a rail button with the count
  and a live "council in session / paused" status line; `IdeaCard.svelte` adds **Convene the council** and shows the
  latest verdict (for a kill, "why we passed") from the idea record; `ThinkTankView.svelte` and `App.svelte` route
  the section and the `thinktank_council` event sink.
- **Settings:** the Council settings panel saves through the controller into the think-tank's own `config` module,
  which validates and clamps rounds 1–4, words 30–200, calls 6–80, tokens 5,000–500,000 and temperatures 0–1.5;
  per-seat providers/models/temperatures feed `seat_route()`. A warning appears whenever every seated seat resolves
  to the same provider and model.
- **Demo mode:** `--demo` uses `DemoThinkTank` + `DemoCouncil` in `thinktank_control.py`: scripted lines, the same
  event handler, gavel/address/resume/adjourn/stop and a scripted verdict, with no model, network or real files.
  The browser smoke test (`scripts/cockpit-ui-smoke.py`) drives the Council page against it.
- **Tests:** `apps/cockpit/tests/test_thinktank.py` covers the demo council end to end, idea verdicts, gavel/floor/
  resume/adjourn/stop, validation, settings clamping/routes, deletion, the child-process protocol (`--from-stdin`,
  stdin commands, crash, busy lock, close/SIGTERM), gateway dispatch, and the real think-tank reads/settings in a
  throwaway data folder. The think-tank's own `tests/test_council.py` covers the engine, HTTP streaming, CLI/events
  and `council_meta`.

The dashboard has no Council page or council API; it only marks councils left `running` by a dead process as `stopped`.
A council also lives in the command line via `run.py council`.

## Storage and privacy

- Two tables in `data/thinktank.db` (0600): `councils` (motion, brief, seats and their routes, your constraints,
  verdict, usage, notes) and `council_lines` (every line, in order). Nothing else is written; the Markdown transcript
  is made only when you download it.
- Deleting a council deletes its whole argument. Deleting an idea or a run also deletes the councils held on it.
- Nothing leaves the machine except the model calls to the provider you configured (for an Ask or a motion that names Cerys, only one on this computer). Those calls carry the idea's
  brief, including your earlier rating and notes on it if you left any, plus your constraints and the argument so
  far.
- The motion and every councillor's line are untrusted material in every prompt (fenced, and the fences can't be
  closed from inside). Only your words, in the OWNER section, are instructions. One councillor's output is always
  another councillor's untrusted input.
