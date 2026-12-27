# highlight/: highlight.js 11.13.0

The colours of code blocks in the chat, used the way highlight.js is meant to be on a page without a build step: the core with its 36 common
languages (`highlight.min.js`), and an own file for every other language that registers itself when it is loaded (`languages/`). `web/chat-words.js` loads the
core at the first code block and a language when a block names it; `files.js` says which file has it.

| From npm | Licence |
|---|---|
| `@highlightjs/cdn-assets` 11.13.0 | BSD-3-Clause |
| `highlightjs-sap-abap` 0.3.0 (ABAP) | MIT |
| `highlightjs-cobol` 0.3.3 (COBOL) | Apache-2.0 |
| `highlightjs-solidity` 2.0.6 (Solidity, Yul) | MIT |

Downloaded on 2026-12-21, each package checked against npm's own sum, files unchanged. They are kept here so that the phone never asks a stranger's server
for them (that would report each use). `SHA256SUMS` lists every file; `scripts/test_words.mjs` checks them. To update: `scripts/update_highlight.mjs`.
The app gets the same version from its `package.json`.
