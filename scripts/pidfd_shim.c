/*
 * Android 10 seccomp pidfd_open shim for Chromium (Termux).
 *
 * Android 10's app seccomp filter traps syscall 434 (pidfd_open) with SIGSYS
 * instead of letting the kernel return ENOSYS. Newer Chromium probes
 * pidfd_open for child-process tracking when it creates renderer/browser
 * helper processes. The trap kills Chromium with:
 *
 *   Fatal signal 31 (SIGSYS), code 1 (SYS_SECCOMP) ... system call 434
 *
 * Older kernels return ENOSYS for unknown syscalls and Chromium falls back to
 * its traditional process tracking. This LD_PRELOAD library emulates that by
 * answering ENOSYS for pidfd_open while forwarding all other syscall() calls
 * through a raw system-call instruction (so the interposed libc syscall()
 * never recurses).
 *
 * Load it only into Android/Bionic processes (for example Chromium launched
 * by the Termux launcher), never into glibc processes from a proot distro.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stdarg.h>
#include <sys/syscall.h>
#include <unistd.h>

#ifndef __NR_pidfd_open
#define __NR_pidfd_open 434
#endif

#if defined(__aarch64__)
static long raw_syscall6(long n, long a0, long a1, long a2, long a3, long a4, long a5) {
    register long x8 __asm__("x8") = n;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    register long x2 __asm__("x2") = a2;
    register long x3 __asm__("x3") = a3;
    register long x4 __asm__("x4") = a4;
    register long x5 __asm__("x5") = a5;
    __asm__ volatile("svc #0"
                     : "+r"(x0)
                     : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5)
                     : "memory", "cc");
    return x0;
}
#elif defined(__x86_64__)
static long raw_syscall6(long n, long a0, long a1, long a2, long a3, long a4, long a5) {
    register long rax __asm__("rax") = n;
    register long rdi __asm__("rdi") = a0;
    register long rsi __asm__("rsi") = a1;
    register long rdx __asm__("rdx") = a2;
    register long r10 __asm__("r10") = a3;
    register long r8 __asm__("r8") = a4;
    register long r9 __asm__("r9") = a5;
    __asm__ volatile("syscall"
                     : "+r"(rax)
                     : "r"(rdi), "r"(rsi), "r"(rdx), "r"(r10), "r"(r8), "r"(r9)
                     : "rcx", "r11", "memory", "cc");
    return rax;
}
#elif defined(__arm__)
static long raw_syscall6(long n, long a0, long a1, long a2, long a3, long a4, long a5) {
    register long r7 __asm__("r7") = n;
    register long r0 __asm__("r0") = a0;
    register long r1 __asm__("r1") = a1;
    register long r2 __asm__("r2") = a2;
    register long r3 __asm__("r3") = a3;
    register long r4 __asm__("r4") = a4;
    register long r5 __asm__("r5") = a5;
    __asm__ volatile("svc #0"
                     : "+r"(r0)
                     : "r"(r7), "r"(r1), "r"(r2), "r"(r3), "r"(r4), "r"(r5)
                     : "memory", "cc");
    return r0;
}
#else
#error "pidfd_shim.c: unsupported architecture; add a raw syscall path for this ABI"
#endif

long syscall(long number, ...) {
    va_list ap;
    va_start(ap, number);
    long a0 = va_arg(ap, long);
    long a1 = va_arg(ap, long);
    long a2 = va_arg(ap, long);
    long a3 = va_arg(ap, long);
    long a4 = va_arg(ap, long);
    long a5 = va_arg(ap, long);
    va_end(ap);

    if (number == __NR_pidfd_open) {
        errno = ENOSYS;
        return -1;
    }
    long r = raw_syscall6(number, a0, a1, a2, a3, a4, a5);
    if (r < 0 && r >= -4095) {
        errno = (int)-r;
        return -1;
    }
    return r;
}
