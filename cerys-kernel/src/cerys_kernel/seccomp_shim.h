/*
 * seccomp_shim.h — the only seccomp entry point visible to Nim (ADR-0007).
 *
 * Audited FFI surface #4 (ADR-0002). Nim declares exactly this zero-argument
 * function; the filter program and its `struct sock_fprog` pointer stay in
 * seccomp_shim.c and are never visible to Nim code.
 */

#ifndef SANDBOX_SECCOMP_SHIM_H
#define SANDBOX_SECCOMP_SHIM_H

/*
 * Install the sandbox's mandatory seccomp-BPF baseline in the calling process.
 * Returns 0 on success and -1 with errno set on failure. There is no way to
 * disable, relax, or parameterise the filter: a failure is fatal to the child.
 */
int sandbox_install_seccomp_baseline(void);

#endif /* SANDBOX_SECCOMP_SHIM_H */
