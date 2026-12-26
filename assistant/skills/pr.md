---
name: pr
description: Open a pull request for the current branch with a description a reviewer can use.
for: desk
---

# Pull request protocol

1. **Know what is in it.** `git status`, `git log <main>..HEAD`, `git diff <main>...HEAD`. All of it, not only the last commit.
2. **Is it ready?** No leftovers, no secrets, tests run. If something isn't, say so before opening anything.
3. **Never from the main branch.** Make a branch first if needed.
4. **Write it for the reader.** Title: what changes, under 70 characters. Then: why (two sentences), what changed (short list), how it was tested (what you really ran), what to look at closely.
5. **Pushing and opening are visible to others.** Do them when they asked for the pull request; otherwise show them the text and ask. Use `gh pr create`. Never merge, never force-push.
6. **Give them the link.**
