---
name: design
description: Build or improve a page, app screen or component so it looks intentional, not like a template. Use before writing new interface code.
for: desk
---

# Design protocol

1. **Know the job.** Who opens this, on what, to do what? One sentence. The most important thing on the screen is the one that serves it.
2. **Keep to what is there.** If the project has colours, fonts, spacing or components, use exactly those. Read two existing screens before writing a new one.
3. **If there is nothing yet, decide first** and write it at the top of the CSS as variables: one background, two text colours, one accent, a scale of spaces (4, 8, 12, 16, 24, 40), two or three text sizes, one corner radius. Then use nothing else.
4. **Order before decoration.** Group what belongs together, line edges up, give the main thing the most room. No gradients, shadows or icons that don't say anything.
5. **Real words.** Real labels and realistic content, including the long name, the empty list, the error and the loading state.
6. **For everybody.** Text at least 4.5:1 against its background, targets at least 44px on a phone, everything reachable with the keyboard, visible focus, no information in colour alone.
7. **No outside pieces.** No fonts, scripts or pictures from other people's servers unless they ask: they tell strangers about every visit.
8. **Look at it** (the `look` skill), on a desktop and a phone, and fix what you see. Do this at least twice.
