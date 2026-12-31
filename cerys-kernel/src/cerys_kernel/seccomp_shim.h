/*
 * seccomp_shim.h — the only seccomp entry point visible to Nim.
 *
 * Audited FFI surface #4. Nim declares exactly this zero-argument
 * function; the filter program and its `struct sock_fprog` pointer stay in
 * seccomp_shim.c and are never visible to Nim code.
 */

#ifndef SANDBOX_SECCOMP_SHIM_H
#define SANDBOX_SECCOMP_SHIM_H

/*
 * Install the sandbox's mandatory seccomp-BPF baseline in the calling process.
 * Returns 0 on success and -1 with errno set on failure. A failure is fatal
 * to the child. When `deny_signals` is nonzero (Landlock ABI < 6 cannot scope
 * signals), kill/tgkill/pidfd_send_signal are denied too.
 */
int sandbox_install_seccomp_baseline(int deny_signals);

#endif /* SANDBOX_SECCOMP_SHIM_H */
