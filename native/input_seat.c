#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

struct libseat;
struct libseat_seat_listener;

static int seat_gate = -1;

static void host_time(const char *stage)
{
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now) == 0)
        dprintf(STDERR_FILENO, "[startup-host] stage=%s boot_ms=%lld\n", stage,
                (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000);
}

/* Only the prepared labwc receives the read end. Its children must not
 * inherit it on exec, including helpers launched before the seat is opened. */
__attribute__((constructor)) static void take_seat_gate(void)
{
    const char *value = getenv("KIMI_REMOTE_SEAT_FD");
    if (!value)
        return;
    char *end;
    long fd = strtol(value, &end, 10);
    if (!*value || *end || fd < 3 || fd > INT_MAX || fcntl((int)fd, F_SETFD, FD_CLOEXEC) < 0)
        _exit(EXIT_FAILURE);
    unsetenv("KIMI_REMOTE_SEAT_FD");
    seat_gate = (int)fd;
    host_time("host_loaded");
}

struct libseat *libseat_open_seat(const struct libseat_seat_listener *listener, void *data)
{
    bool prepared = seat_gate >= 0;
    if (prepared) {
        char token = 0;
        ssize_t count;
        host_time("seat_wait");
        do {
            count = read(seat_gate, &token, 1);
        } while (count < 0 && errno == EINTR);
        close(seat_gate);
        seat_gate = -1;
        /* A closed supervisor pipe cancels this entire startup attempt. */
        if (count != 1 || token != 'G')
            _exit(EXIT_FAILURE);
        host_time("seat_released");
    }
    struct libseat *(*original)(const struct libseat_seat_listener *, void *) =
        dlsym(RTLD_NEXT, "libseat_open_seat");
    if (!original) {
        errno = ENOSYS;
        return NULL;
    }
    struct libseat *seat = original(listener, data);
    if (prepared && seat)
        host_time("seat_open");
    return seat;
}

/* The builtin seatd server always calls its session "seat0". The Cardputer
 * image deliberately puts its matrix keyboard on a separate udev seat, away
 * from the remote desktop. Change only the name wlroots uses for enumeration;
 * device access still goes through libseat with the current user's permissions.
 * This library is preloaded only in this app's compositor process tree.
 */
const char *libseat_seat_name(struct libseat *seat)
{
    const char *name = getenv("KIMI_REMOTE_INPUT_SEAT");
    if (name && *name)
        return name;
    const char *(*original)(struct libseat *) = dlsym(RTLD_NEXT, "libseat_seat_name");
    return original ? original(seat) : NULL;
}
