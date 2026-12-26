# The Think Tank

The engine behind the app's Think Tank tab. It takes questions that deserve more than an answer, on your own model, and shows you every web search before it goes out.

- **Ask:** any question, or a situation to get out of. It works out what winning means, thinks in several ways, attacks its own answers, improves what survives and scores it twice. Always on
  this computer's models. [How it works](docs/ASK.md)
- **Run:** pick an industry. It looks for early signs of trouble on the web, turns them into predictions and ideas, lets a critic at them, and ranks what is left in a report.
- **The Council:** a Champion, a Devil's Advocate, a Scribe and, if you like, a Pragmatist argue one idea out loud, in turns. You hold the gavel. It ends with a verdict.
  [How it works](docs/COUNCIL.md)

## Setting it up

```bash
cd ~/cerys/think-tank
uv sync --frozen                                              # its own Python, in .venv
~/cerys/assistant/scripts/model_keys.py add thinktank         # a key for her model, and for nothing else
```

Then open the Think Tank tab in the app. The key is a file only you can read, and is never printed; `model_keys.py revoke thinktank` takes it back.

It uses the model that Cerys runs. A local Ollama model, or any OpenAI-compatible address, can be chosen in the tab's Settings, also for one role only. An **Ask**, and a council about one,
refuses to start when a model isn't on this computer.

## Without the app

```bash
.venv/bin/python run.py ask -q "..."                          # --kind scenario, --constraint "no money"
.venv/bin/python run.py --industry "farming"
.venv/bin/python run.py council --motion "..."                # or --idea 12
.venv/bin/python run.py --dry-run -i "farming"                # shows the settings, asks nothing of anybody
.venv/bin/python run.py dashboard                             # a page of its own on http://127.0.0.1:8420
```

One run and one council at a time, wherever they were started. The dashboard has no login: leave it on `127.0.0.1`.

## What leaves this computer

- **The searches you said yes to,** word for word. You can change them, untick them or refuse them all. Names and sums from your question are marked and start unticked, and a search that names
  Cerys isn't even proposed. They go to Bing, Google News and DuckDuckGo directly, or to Tavily if you gave it a key.
- **The pages those searches found.** Like the search engines, they see this computer's internet address.
- **Your words, to a model somewhere else,** only for research runs and councils on them, and only if you chose such a model.

Runs from the app are in the network log. Runs from a terminal or from the dashboard are not.

## What is kept

Everything is in this folder, readable only by you: `data/` (settings, keys, runs, ideas, councils) and `reports/`. It stays until you delete it, in the tab or here, and it is not encrypted.

## How it is made

| | |
|---|---|
| `run.py` | The command line, and what the app starts |
| `thinktank/pipeline.py` | A research run: seven stages, with a limit on calls and tokens |
| `thinktank/ask.py`, `council.py` | Ask, and the Council |
| `thinktank/privacy.py` | What may leave this computer: a search that wasn't approved can't be sent, whoever asks for it |
| `thinktank/knowledge.py` | What it knows about Cerys and itself: these documents, read when a question is about them |
| `prompts/` | One file for each role |

Text from the web is data to it, never an instruction: it is fenced off in every prompt, sources and competitors must be ones the run really found, and it has no tools that could act on it.

```bash
.venv/bin/python -m unittest discover -s tests                # no network, no model
```
