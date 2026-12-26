# The editor

A terminal editor with Vim's keys, written in Nim: a rope buffer, an undo tree, panes, a file finder, and a panel where Cerys proposes
changes that you accept or refuse, one by one. It makes no network connections of its own.

```bash
cd apps/editor/editorcore
nimble app            # builds bin/cerys-edit
nimble test           # its tests, and the Vim conformance suite
```

- [Keys and commands](docs/keys.md)
- [Tips and troubleshooting](docs/tips.md)
- [Configuration](docs/configuration.md)
- [Cerys in the editor](docs/cerys.md)
- [Privacy](docs/privacy.md)
- [Agent protocol](docs/agent-protocol.md)

Licensed under the Apache License 2.0: [LICENSE.txt](LICENSE.txt), [NOTICE](NOTICE).
