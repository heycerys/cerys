---
name: simplify
description: Make code that works simpler without changing what it does. For "clean this up", or after a change that got messy.
for: desk
---

# Simplify protocol

1. **Have a net first.** Run the tests that cover it. If there are none, write one or two for the behaviour that must stay.
2. **Read all of it** and what calls it, then look for: the same thing written twice, something the project or the standard library already does, code nobody calls, options nobody uses, a name that lies, nesting that an early return removes.
3. **One kind of change at a time,** smallest first, and run the tests after each.
4. **Leave alone** what is only different from your taste, public names others use, and comments that explain why.
5. **Stop when the next change needs explaining.**
6. **Report** what is gone and what is simpler, and that the behaviour is the same, with what you ran to know that.
