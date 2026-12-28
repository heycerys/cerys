# Other people's work

Cerys stands on a lot of it. What is **in this repository** and was written by others:

| What | Where | Licence |
|---|---|---|
| highlight.js 11.13.0 | `assistant/web/vendor/highlight/` | [BSD-3-Clause](assistant/web/vendor/highlight/LICENSE) |
| highlightjs-sap-abap | `assistant/web/vendor/highlight/`, `apps/cockpit/ui/src/vendor/highlight/` | [MIT](assistant/web/vendor/highlight/LICENSE.highlightjs-sap-abap) |
| highlightjs-cobol | the same | [Apache-2.0](assistant/web/vendor/highlight/LICENSE.highlightjs-cobol) |
| highlightjs-solidity | the same | [MIT](assistant/web/vendor/highlight/LICENSE.highlightjs-solidity) |
| Gradle wrapper | `assistant/android/gradle/wrapper/`, `gradlew` | Apache-2.0 |

What it **uses**, and gets from its own place when you install it, with the exact versions in `assistant/uv.lock`, `think-tank/uv.lock`, `apps/cockpit/ui/package-lock.json` and `apps/cockpit/src-tauri/Cargo.lock`. Among them:

- **Her brain:** FastAPI, Uvicorn, httpx, faster-whisper, Kokoro, ONNX Runtime, Silero VAD, trafilatura, Pillow, pywebpush
- **Her desk:** Rich, prompt_toolkit, Textual, Chroma, sentence-transformers, lxml
- **The Think Tank:** FastAPI, Uvicorn, httpx, Beautiful Soup, Pydantic
- **The app:** Svelte, Vite, Tauri, CodeMirror, xterm.js
- **The kernel and the editor:** Nim, SQLite, libsodium, nim-regex, parsetoml
- **Beside it:** SearXNG, Ollama, Tailscale, bubblewrap, ripgrep, tmux, ffmpeg

Every package with its version and licence, and which of them ask for more than a mention: [docs/LICENCES.md](docs/LICENCES.md).

Names of other products belong to their owners. This project has no connection with them.
