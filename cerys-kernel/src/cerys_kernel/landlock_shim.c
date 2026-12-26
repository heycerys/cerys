/*
 * landlock_shim.c — the sandbox's file and signal confinement (ADR-0038).
 *
 * Audited FFI surface #5 (ADR-0002). Applied in the child after the optional
 * network namespace and before the seccomp baseline. The kernel ABI is spelled
 * out here (it is stable) so that a build does not depend on how new the
 * installed headers are; rights an older kernel lacks are left out.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdint.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "landlock_shim.h"

#ifndef __NR_landlock_create_ruleset
#define __NR_landlock_create_ruleset 444
#define __NR_landlock_add_rule 445
#define __NR_landlock_restrict_self 446
#endif

struct ruleset_attr {
    uint64_t handled_access_fs;
    uint64_t handled_access_net;
    uint64_t scoped;
};

struct path_beneath_attr {
    uint64_t allowed_access;
    int32_t parent_fd;
} __attribute__((packed));

#define RULE_PATH_BENEATH 1
#define CREATE_VERSION 1U

#define FS_EXECUTE (1ULL << 0)
#define FS_WRITE_FILE (1ULL << 1)
#define FS_READ_FILE (1ULL << 2)
#define FS_READ_DIR (1ULL << 3)
#define FS_V1 ((1ULL << 13) - 1)      /* execute ... make_sym */
#define FS_REFER (1ULL << 13)         /* version 2 */
#define FS_TRUNCATE (1ULL << 14)      /* version 3 */
#define FS_IOCTL_DEV (1ULL << 15)     /* version 5 */
#define FS_RESOLVE_UNIX (1ULL << 16)  /* version 9 */
#define FS_ON_FILES (FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV)

#define SCOPE_ABSTRACT_UNIX (1ULL << 0) /* version 6 */
#define SCOPE_SIGNAL (1ULL << 1)        /* version 6 */

int sandbox_landlock_abi(void) {
    long abi = syscall(__NR_landlock_create_ruleset, NULL, 0, CREATE_VERSION);
    return abi > 0 ? (int)abi : 0;
}

static int add_rule(int ruleset, const char *path, uint64_t access) {
    struct stat st;
    struct path_beneath_attr rule;
    int fd = open(path, O_PATH | O_CLOEXEC | O_NOFOLLOW);
    int saved;

    if (fd < 0) {
        return 0; /* gone, or not ours to open: no rule means no access */
    }
    if (fstat(fd, &st) != 0 || S_ISLNK(st.st_mode)) {
        close(fd);
        return 0;
    }
    if (!S_ISDIR(st.st_mode)) {
        access &= FS_ON_FILES;
    }
    memset(&rule, 0, sizeof(rule));
    rule.allowed_access = access;
    rule.parent_fd = fd;
    if (syscall(__NR_landlock_add_rule, ruleset, RULE_PATH_BENEATH, &rule, 0) != 0) {
        saved = errno;
        close(fd);
        errno = saved;
        return -1;
    }
    close(fd);
    return 0;
}

int sandbox_apply_landlock(const char *rules) {
    struct ruleset_attr attr;
    uint64_t readable, writable;
    size_t size = sizeof(attr.handled_access_fs);
    int abi = sandbox_landlock_abi();
    int ruleset, saved;

    if (abi < 1) {
        return 0;
    }
    memset(&attr, 0, sizeof(attr));
    attr.handled_access_fs = FS_V1;
    if (abi >= 2) attr.handled_access_fs |= FS_REFER;
    if (abi >= 3) attr.handled_access_fs |= FS_TRUNCATE;
    if (abi >= 5) attr.handled_access_fs |= FS_IOCTL_DEV;
    writable = attr.handled_access_fs;
    readable = FS_EXECUTE | FS_READ_FILE | FS_READ_DIR;
    if (abi >= 9) attr.handled_access_fs |= FS_RESOLVE_UNIX; /* never granted */
    if (abi >= 6) {
        attr.scoped = SCOPE_ABSTRACT_UNIX | SCOPE_SIGNAL;
        size = sizeof(attr);
    }

    ruleset = (int)syscall(__NR_landlock_create_ruleset, &attr, size, 0);
    if (ruleset < 0) {
        return -1;
    }
    while (*rules != '\0') {
        char path[PATH_MAX];
        const char *end = strchrnul(rules, '\n');
        size_t length = (size_t)(end - rules);
        if (length > 2 && length - 2 < sizeof(path)) {
            memcpy(path, rules + 2, length - 2);
            path[length - 2] = '\0';
            if (add_rule(ruleset, path, rules[0] == 'w' ? writable : readable) != 0) {
                saved = errno;
                close(ruleset);
                errno = saved;
                return -1;
            }
        }
        rules = *end == '\n' ? end + 1 : end;
    }
    if (syscall(__NR_landlock_restrict_self, ruleset, 0) != 0) {
        saved = errno;
        close(ruleset);
        errno = saved;
        return -1;
    }
    close(ruleset);
    return 0;
}
