---
name: handoff
description: Write down where the work stands so another session, or they themselves, can go on without asking. At the end of long work.
for: desk
---

# Handoff protocol

For somebody who knows the project but wasn't here.

1. **Collect from the facts, not from memory:** `git status`, `git log`, the plan, the test results. Run the tests again if you changed something since.
2. **Where it goes:** the project's own handoff file if it has one (add to it in its style), otherwise `HANDOFF.md`.
3. **Write, in this order:**
   - **State:** what works now, what is committed, what isn't, in three lines
   - **Next:** the first step, concrete enough to start with
   - **What changed and why,** with file names
   - **Decisions,** their and yours, and what was tried and didn't work
   - **Open:** questions, known faults, what was not tested
   - **How to check:** the exact commands and what they should say
4. **Honest over tidy.** "Not tested" is the most useful line in it.
5. No secrets, no private addresses.
