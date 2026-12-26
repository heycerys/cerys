---
name: feature
description: Add a new feature to an existing project from start to finish: understand, plan, build in small steps, prove it works.
for: desk
---

# Feature protocol

1. **Say it back.** What should be possible afterwards that isn't now, in a sentence or two. If two readings lead to different work, ask one question. Otherwise go on.
2. **Read before writing.** Find the nearest feature like it and follow it from the entry point to the storage and the tests. Note the names, the patterns and where the tests are. Reuse beats new code.
3. **Plan small steps** with update_plan, each one leaving the project working. Say which files change.
4. **Build in that order.** Match the style around it. No extras they didn't ask for, no new dependency without saying so.
5. **Test the behaviour,** not the code: what it should do, the edge (empty, huge, wrong type, twice), and what must still work as before. Run the project's own checks.
6. **Use it once for real,** the way they would: call it, open it, look at it.
7. **Report:** what it does now, where it is, what you ran, what you left out.
