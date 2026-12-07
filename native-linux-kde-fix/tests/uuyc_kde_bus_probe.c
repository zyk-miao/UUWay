/* Run under LD_PRELOAD against an authorized desktop bus; reads only its own UID. */
#define _GNU_SOURCE
#include <dbus/dbus.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/syscall.h>
#include <unistd.h>

static atomic_int done, changed;
static uid_t initial_uid;

static void *observe_credentials(void *unused) {
    (void)unused;
    while (!atomic_load(&done)) {
        if ((uid_t)syscall(SYS_getuid) != initial_uid ||
            (uid_t)syscall(SYS_geteuid) != initial_uid) atomic_store(&changed, 1);
        sched_yield();
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 2 || !getenv("DBUS_SESSION_BUS_ADDRESS")) return 2;
    unsigned long expected = strtoul(argv[1], NULL, 10);
    initial_uid = getuid();
    pthread_t observer;
    dbus_threads_init_default();
    if (pthread_create(&observer, NULL, observe_credentials, NULL)) return 3;
    int result = 0;
    for (int attempt = 0; attempt < 20; attempt++) {
        DBusError error = DBUS_ERROR_INIT;
        DBusConnection *connection = dbus_connection_open_private(getenv("DBUS_SESSION_BUS_ADDRESS"), &error);
        if (!connection || !dbus_bus_register(connection, &error)) {
            fprintf(stderr, "desktop bus authentication failed: %s\n", error.message ? error.message : "unknown");
            if (connection) { dbus_connection_close(connection); dbus_connection_unref(connection); }
            dbus_error_free(&error);
            result = 4;
            break;
        }
        unsigned long uid = dbus_bus_get_unix_user(connection, dbus_bus_get_unique_name(connection), &error);
        if (dbus_error_is_set(&error) || uid != expected || getuid() != initial_uid || geteuid() != initial_uid)
            result = 5;
        dbus_connection_close(connection);
        dbus_connection_unref(connection);
        dbus_error_free(&error);
        if (result) break;
    }
    atomic_store(&done, 1);
    pthread_join(observer, NULL);
    if (atomic_load(&changed)) result = 6;
    if (!result) printf("20 desktop bus connections authenticated as uid=%lu; caller uid=%u and observer thread unchanged\n", expected, initial_uid);
    return result;
}
