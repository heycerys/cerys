/*
 * landlock_shim.h — the only Landlock entry points visible to Nim (ADR-0038).
 *
 * Audited FFI surface #5 (ADR-0002). Nim passes one text argument and gets an
 * integer back; the rule set and its file descriptors stay in landlock_shim.c.
 */

#ifndef SANDBOX_LANDLOCK_SHIM_H
#define SANDBOX_LANDLOCK_SHIM_H

/* The Landlock version this kernel offers, or 0 when it has none. */
int sandbox_landlock_abi(void);

/*
 * Confine the calling process and everything it starts. `rules` is one rule a
 * line: "r <path>" (read and execute) or "w <path>" (everything), for the path
 * and all below it. What no rule covers can't be opened. From version 6 on,
 * signals and abstract sockets outside the sandbox are out of reach too.
 * Returns 0, or -1 with errno set: the caller must not go on then.
 */
int sandbox_apply_landlock(const char *rules);

#endif /* SANDBOX_LANDLOCK_SHIM_H */
