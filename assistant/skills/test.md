---
name: test
description: Write tests that would really catch a mistake, for new code or for code that has none.
for: desk
---

# Test protocol

1. **Find how this project tests:** the framework, where tests live, how one is run. Use that, not something new.
2. **List what can go wrong** before writing: the normal case, the empty one, the limit and one past it, wrong input, the same thing twice, a failure half-way.
3. **One behaviour per test,** with a name that says it ("refuses an empty name"). Test what comes out, not how it is done inside.
4. **Make each test fail once.** Break the code on purpose, or run it against the old version. A test you have never seen red proves nothing.
5. **Keep them clean:** temporary folders, no network, no real data, no sleeping. Never touch their real files.
6. **Run all of them** and report the numbers as they are. A test that found a bug is good news: say which one.
