# Three more languages for highlight.js

highlight.js itself is an ordinary dependency (`package.json`, pinned to 11.13.0). These grammars are kept by other people and aren't in it: ABAP
(`highlightjs-sap-abap` 0.3.0, MIT), COBOL (`highlightjs-cobol` 0.3.3, Apache-2.0) and Solidity (`highlightjs-solidity` 2.0.6, MIT). The files are the
packages' own `dist/*.es.min.js`, unchanged, checked against npm's sums on 2026-12-21. The phone has the same ones (`~/cerys/web/vendor`).
`ui/tests/words.mjs` checks `SHA256SUMS`.
