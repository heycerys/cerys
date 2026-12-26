---
name: init
description: Write the instructions file for a project (AGENTS.md), so every later session starts knowing how it works.
for: desk
---

# Init protocol

1. **Look around:** the README, the build and package files, the test setup, the folder structure, the last twenty commits, an existing AGENTS.md, CERYS.md or CLAUDE.md. Update what exists; never write a second one beside it.
2. **Try the commands** you are going to write down: build, test, run one single test, lint. Only write what worked.
3. **Write `AGENTS.md`** in the project's top folder, under 100 lines:
   - what this is, in two sentences
   - the commands, exactly as they are typed
   - how it is put together: the parts and what talks to what, not a list of every file
   - rules somebody new would break: conventions, things that must stay in step, what never to touch
4. **Leave out** what anybody sees from the code, general advice, and anything private (addresses, names, tokens).
5. **Show it to them** in a few lines, and what you weren't sure about.
