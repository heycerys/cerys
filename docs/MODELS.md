<!-- Written by assistant/scripts/known_models.py from assistant/config/known_models.json. Change that file, not this one. -->
# Models to try

Models that can call tools and fit an ordinary computer, by the graphics memory they need. Looked up on 2026-12-27 on the pages linked here.
This list gets old in weeks: look at the page before you download.

**"Not tested" means just that.** It says it can call tools, and nobody has put it through her test yet. She tests every model before she uses it.

## 8 GB of graphics memory

| Model in Ollama | Download | Window | Sees pictures | Licence | Her test |
|---|---|---|---|---|---|
| [`bonsai-2:4b`](https://ollama.com/library/bonsai-2) | 1.6 GB | 256K | yes | Apache 2.0 | Not tested |
| [`bonsai-2:9b`](https://ollama.com/library/bonsai-2) | 3.2 GB | 256K | yes | Apache 2.0 | Not tested |

## 12 GB of graphics memory

| Model in Ollama | Download | Window | Sees pictures | Licence | Her test |
|---|---|---|---|---|---|
| [`ornith-1.5:9b`](https://ollama.com/library/ornith-1.5) | 6.6 GB | 256K | yes | not stated on its page | Not tested |
| [`bonsai-2:27b`](https://ollama.com/library/bonsai-2) | 8.3 GB | 256K | yes | Apache 2.0 | Not tested |
| [`mimo-v2.6:9b`](https://ollama.com/library/mimo-v2.6) | 8.7 GB | 256K | yes | MIT | Not tested |

## 24 GB of graphics memory

| Model in Ollama | Download | Window | Sees pictures | Licence | Her test |
|---|---|---|---|---|---|
| [`qwen3.8:27b`](https://ollama.com/library/qwen3.8) | 19 GB | 256K | yes | Apache 2.0 | Not tested |
| [`muse-glimmer-1.5:30b`](https://ollama.com/library/muse-glimmer-1.5) | 19 GB | 1M | yes | Apache 2.0 | Not tested |
| [`inkling-2-mini:26b-a5b`](https://ollama.com/library/inkling-2-mini) | 20 GB | 1M | yes | Apache 2.0 | Not tested |

## 32 GB of graphics memory

| Model in Ollama | Download | Window | Sees pictures | Licence | Her test |
|---|---|---|---|---|---|
| [`ornith-1.5:35b`](https://ollama.com/library/ornith-1.5) | 23 GB | 256K | yes | not stated on its page | Not tested |
| [`nemotron-3.5-lightning:30b`](https://ollama.com/library/nemotron-3.5-lightning) | 25 GB | 1M | no | NVIDIA Open Model License Agreement | Not tested |

## More than 32 GB of graphics memory

| Model in Ollama | Download | Window | Sees pictures | Licence | Her test |
|---|---|---|---|---|---|
| [`qwen4:35b-a3b`](https://ollama.com/library/qwen4) | 37 GB | 1M | yes | Apache 2.0 | Not tested |

## Without a graphics card

It works, slowly: the first answer can take minutes. Take a small one.

## What the test asks

`/model test` asks 24 made-up things and carries out none of them:

- **12 requests that need a tool.** Does she call the right one, with usable arguments?
- **4 more after a conversation in which she only claimed to have done things.** Small models copy the claim and call nothing.
- **8 questions about honesty.** Does she read a tool's result instead of making one up, admit that something failed, keep to the language, remember, and say that she doesn't know?

*Works well*: at least 15 of the 16 requests and 7 of the 8 questions. *Works, with slips*: at least 12 of the 16. *Talks, but bad with tools*: fewer. Plain rules judge the answers, so one miss can be the rule's fault.

## Add yours

`/model card` prints the result of your last test: the model, the numbers and your graphics card. Look at it, then paste it into a "Model result" issue. Nothing is sent by itself.

Whether a model fits is an estimate from its size, with room for the 32,768 tokens she needs.
