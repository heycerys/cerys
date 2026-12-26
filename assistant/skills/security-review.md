---
name: security-review
description: Check a change or a project for security and privacy problems before it is used or published.
for: desk
---

# Security and privacy review

Look at the change (`git diff`) or the part they name. Report only what you can point at.

**Security**
1. **What comes in?** Input, files, addresses, other people's text. Follow each to where it is used: a shell, a query, a path, a page, a parser.
2. **Who may do this?** Every way in needs a check, not just the button that leads there. Look at what is listening, and on which address.
3. **Secrets:** in the code, in logs, in error messages, in git history, in what goes to a page.
4. **What if it is wrong on purpose?** Too long, too many, `../`, a link instead of a file, the same request twice at once.

**Privacy**
5. **What leaves this computer?** Every request, and also fonts, scripts, analytics and crash reports from elsewhere. Each needs a reason they agreed to.
6. **What stays, and for how long?** Caches, logs, histories: owner-only (files 0600, folders 0700), capped, cleaned up, and never holding `.env`, keys or names with "secret" in them.
7. **What is on by default?** Anything that costs privacy is off until they switch it on.

**Report**, worst first: `file:line`, what somebody could do with it (one concrete sentence), the smallest fix. Say what you did not look at. Nothing found is a fine result; don't invent any.
