# Ask

Ask the think tank anything, however niche, or describe a situation to get out of or win. It doesn't have to be about products or money. In Cerys Desktop: Think Tank → **Ask**. In a
terminal: `.venv/bin/python run.py ask -q "..."` (`--kind scenario`, `--constraint "no money"`, `--about-app`).

## What it does

1. **Understand:** what you really want, what winning looks like, your limits, the answers everybody would give (set aside), niche viewpoints, and what decides a good answer to *this* question.
2. **Search,** only if the web would help, and only what you approve.
3. **Think:** six ways of thinking, each from its own viewpoint. Each one sees what is taken, and may only use things that really exist.
4. **Attack:** the critic gives the strongest reason that each answer fails, what is wrong in it, and whether it breaks one of your limits.
5. When few survive, it **thinks again** with what the critic said.
6. **Improve:** the survivors answer their critic, and the two best are joined into one more.
7. **Judge:** twice, the second time in reverse order, because a judge favours what it reads first. Originality always counts.
8. **Answer:** what it would do, in which order, plan B, what to avoid, and what to find out.

It takes some minutes on Cerys's model. **Let the council debate these** puts the best answers against each other in the Council.

## What stays here

- **An Ask never runs on a model somewhere else.** If a role in Settings uses an outside API, another computer or Ollama's cloud, it says so and doesn't start. The same goes for a
  council on an Ask, or on a motion that names Cerys.
- **You see every search first,** word for word, and can change it, untick it or refuse all of them. Names from your question and sums of money are marked and start unticked. Searches that
  name Cerys aren't even proposed. The search client itself refuses words you didn't approve, and opens only pages that an approved search found (`thinktank/privacy.py`).
- Research runs ask first too. `search.ask_first: false` in `data/config.json` turns that off for them, never for an Ask.
- What a search engine still gets: the approved words, and this computer's internet address. The pages it opens see that address too.
- Your question and the answers are in `data/thinktank.db`, `data/runs/` and `reports/` (only you can read them), until you delete the run.

## What it knows about Cerys Desktop and itself

When a question mentions Cerys or the think tank (or you say so), it reads the parts of Cerys Desktop's and Cerys's own documents that fit the question: the READMEs, the roadmap, features
and privacy (`thinktank/knowledge.py` has the list). `LOCAL.md`, `*.local.md`, keys and anything with "secret" in its name are never read, and neither is a link that leads out of those folders.
Nothing of it is copied: the run only keeps which documents were read.

## Settings

`data/config.json` → `ask`: `keep` (answers to keep, 5), `deep` (let Cerys's model think before it answers; slower and much better), `max_llm_calls` (40), `max_tokens` (260000).
