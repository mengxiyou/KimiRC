#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdlib.h>

struct libseat;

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
