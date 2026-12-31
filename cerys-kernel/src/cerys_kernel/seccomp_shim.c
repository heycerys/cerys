/*
 * seccomp_shim.c — the sandbox's mandatory seccomp-BPF baseline.
 *
 * Audited FFI surface #4. This file is the only place the BPF
 * program and the `struct sock_fprog` pointer exist. The sandbox installs this filter
 * in the child after rlimits, no-new-privs and the optional network namespace,
 * and before umask/chdir/exec. Failure to install is fatal (exit 125); there is
 * no unfiltered mode.
 *
 * Deny-list, not allow-list: everything not named here is allowed (execve,
 * network sockets, threads, openat2, prctl, and seccomp itself for tightening further).
 *
 * The program is x86_64 only. A foreign audited architecture is killed
 * (KILL_PROCESS) and x32 syscall numbers are refused with EPERM, so a
 * differently-shaped ABI can never slip past the number checks.
 *
 * Fail closed: non-x86_64 builds are a compile error rather than a silently
 * wrong filter. A second architecture needs its own reviewed syscall table.
 */

#include <errno.h>
#include <stddef.h>
#include <string.h>

#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>

#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "seccomp_shim.h"

#if !defined(__x86_64__)
#error "The sandbox's seccomp baseline targets x86_64 only"
#endif

/* x32 shares the x86_64 audit arch but sets bit 30 in every syscall number. */
#define SANDBOX_X32_SYSCALL_BIT 0x40000000U

/*
 * Any CLONE_NEW* flag means the child is trying to build a namespace, which
 * the baseline refuses. Threads and plain forks carry none of these bits.
 */
#define SANDBOX_CLONE_NAMESPACE_MASK                                         \
    (0x00000080U /* CLONE_NEWTIME   */ | 0x00020000U /* CLONE_NEWNS    */ | \
     0x02000000U /* CLONE_NEWCGROUP */ | 0x04000000U /* CLONE_NEWUTS   */ | \
     0x08000000U /* CLONE_NEWIPC   */ | 0x10000000U /* CLONE_NEWUSER  */ | \
     0x20000000U /* CLONE_NEWPID   */ | 0x40000000U /* CLONE_NEWNET   */)

#define RET_ERRNO(value)                                                   \
    BPF_STMT(BPF_RET | BPF_K,                                              \
             SECCOMP_RET_ERRNO | ((value)&SECCOMP_RET_DATA))

#define RET_EPERM RET_ERRNO(EPERM)

/*
 * Two instructions per denied syscall: if the number matches, fall into the
 * EPERM return; otherwise skip it and continue with the next check.
 */
#define DENY(syscall_number)                                               \
    BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (syscall_number), 0, 1), RET_EPERM

/* Never modified after startup: the kernel only reads this program. */
static struct sock_filter filter[] = {
    /*   0 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
                       offsetof(struct seccomp_data, arch)),
    /*   1 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
    /*   2 */ BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
    /*   3 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
                       offsetof(struct seccomp_data, nr)),
    /*   4 */ BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, SANDBOX_X32_SYSCALL_BIT, 0,
                       1),
    /*   5 */ RET_EPERM,

    /*
     * clone: allowed only without namespace flags. When the flags are clean the
     * check falls through to the rest of the program, where `clone` appears in
     * no deny rule; otherwise it returns EPERM here.
     */
    /*   6 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone, 0, 4),
    /*   7 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
                       offsetof(struct seccomp_data, args[0])),
    /*   8 */ BPF_STMT(BPF_ALU | BPF_AND | BPF_K,
                       SANDBOX_CLONE_NAMESPACE_MASK),
    /*   9 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, 0, 1, 0),
    /*  10 */ RET_EPERM,
    /*  11 */ BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
                       offsetof(struct seccomp_data, nr)),

    /*
     * clone3 hides its flags behind a pointer, so it is refused with ENOSYS:
     * libc then falls back to clone, where the flags are inspectable above.
     */
    /*  12 */ BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone3, 0, 1),
    /*  13 */ RET_ERRNO(ENOSYS),

    /*
     * socket(AF_UNIX): a network namespace does not cover sockets in the file
     * system, so D-Bus, a container engine or cerysd itself would be one connect
     * away. socketpair() is another syscall and stays: it only reaches a child.
     */
    BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_socket, 0, 4),
    BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
             offsetof(struct seccomp_data, args[0])),
    BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AF_UNIX, 0, 1),
    RET_EPERM,
    BPF_STMT(BPF_LD | BPF_W | BPF_ABS,
             offsetof(struct seccomp_data, nr)),

    /* Process introspection and kernel attack surface. */
    DENY(__NR_ptrace),
    DENY(__NR_process_vm_readv),
    DENY(__NR_process_vm_writev),
    DENY(__NR_kcmp),
    DENY(__NR_pidfd_getfd),
    DENY(__NR_perf_event_open),
    DENY(__NR_bpf),
    DENY(__NR_userfaultfd),

    /* Namespace and mount escape. */
    DENY(__NR_unshare),
    DENY(__NR_setns),
    DENY(__NR_mount),
    DENY(__NR_umount2),
    DENY(__NR_pivot_root),
    DENY(__NR_chroot),
    DENY(__NR_mknod),
    DENY(__NR_mknodat),
#ifdef __NR_open_tree
    DENY(__NR_open_tree),
#endif
#ifdef __NR_move_mount
    DENY(__NR_move_mount),
#endif
#ifdef __NR_mount_setattr
    DENY(__NR_mount_setattr),
#endif
#ifdef __NR_fsopen
    DENY(__NR_fsopen),
#endif
#ifdef __NR_fsconfig
    DENY(__NR_fsconfig),
#endif
#ifdef __NR_fsmount
    DENY(__NR_fsmount),
#endif
#ifdef __NR_fspick
    DENY(__NR_fspick),
#endif

    /* Kernel modules, kexec, reboot, swap, time, and host identity. */
    DENY(__NR_init_module),
    DENY(__NR_finit_module),
    DENY(__NR_delete_module),
    DENY(__NR_kexec_load),
#ifdef __NR_kexec_file_load
    DENY(__NR_kexec_file_load),
#endif
    DENY(__NR_reboot),
    DENY(__NR_swapon),
    DENY(__NR_swapoff),
    DENY(__NR_acct),
    DENY(__NR_quotactl),
#ifdef __NR_quotactl_fd
    DENY(__NR_quotactl_fd),
#endif
    DENY(__NR_syslog),
    DENY(__NR_settimeofday),
    DENY(__NR_clock_settime),
    DENY(__NR_adjtimex),
#ifdef __NR_clock_adjtime
    DENY(__NR_clock_adjtime),
#endif
    DENY(__NR_sethostname),
    DENY(__NR_setdomainname),
    DENY(__NR_iopl),
    DENY(__NR_ioperm),
    DENY(__NR_vhangup),
    DENY(__NR_lookup_dcookie),
    DENY(__NR_uselib),
#ifdef __NR_fanotify_init
    DENY(__NR_fanotify_init),
#endif

    /* Credentials and file handles: no keyring or handle-based reopen. */
    DENY(__NR_add_key),
    DENY(__NR_request_key),
    DENY(__NR_keyctl),
#ifdef __NR_name_to_handle_at
    DENY(__NR_name_to_handle_at),
#endif
#ifdef __NR_open_by_handle_at
    DENY(__NR_open_by_handle_at),
#endif

    /* Process-group escape: killpg on the child's group stays authoritative. */
    DENY(__NR_setsid),
    DENY(__NR_setpgid),

    /* Asynchronous I/O that would bypass the sandbox's own supervision. */
#ifdef __NR_io_uring_setup
    DENY(__NR_io_uring_setup),
#endif
#ifdef __NR_io_uring_enter
    DENY(__NR_io_uring_enter),
#endif
#ifdef __NR_io_uring_register
    DENY(__NR_io_uring_register),
#endif

    /* Everything else is allowed. */
    BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
};

static struct sock_filter signal_filter[] = {
    DENY(__NR_kill),
    DENY(__NR_tgkill),
#ifdef __NR_pidfd_send_signal
    DENY(__NR_pidfd_send_signal),
#endif
};

int sandbox_install_seccomp_baseline(int deny_signals) {
    struct sock_fprog program;
    struct sock_filter combined[sizeof(filter) / sizeof(filter[0]) +
                                sizeof(signal_filter) / sizeof(signal_filter[0])];
    size_t base = sizeof(filter) / sizeof(filter[0]) - 1; /* without final ALLOW */
    size_t count = base;

    memcpy(combined, filter, base * sizeof(filter[0]));
    if (deny_signals) {
        size_t extra = sizeof(signal_filter) / sizeof(signal_filter[0]);
        memcpy(&combined[count], signal_filter, extra * sizeof(filter[0]));
        count += extra;
    }
    combined[count++] = (struct sock_filter)BPF_STMT(BPF_RET | BPF_K,
                                                     SECCOMP_RET_ALLOW);

    program.len = (unsigned short)count;
    program.filter = combined;

    /*
     * PR_SET_NO_NEW_PRIVS is already set by the sandbox; setting the filter requires
     * it. Do not set it here: the caller must have done so first, and a
     * silent fallback would hide an ordering bug.
     */
    if (prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program, 0, 0) != 0) {
        return -1;
    }

    return 0;
}
