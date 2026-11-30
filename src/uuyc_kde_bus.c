/* Match the native streamer's private session-bus connection to its desktop UID. */
#define _GNU_SOURCE
#include <dbus/dbus.h>
#include <dlfcn.h>
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

struct pending_connection {
    DBusConnection *connection;
    uid_t uid;
};

static pthread_mutex_t pending_lock = PTHREAD_MUTEX_INITIALIZER;
static struct pending_connection pending[64];

static uid_t desktop_uid(const char *address) {
    if (getuid() != 0 || geteuid() != 0 || !address) return 0;
    const char *type = getenv("XDG_SESSION_TYPE");
    const char *configured = getenv("DBUS_SESSION_BUS_ADDRESS");
    if (!type || strcmp(type, "wayland") || !configured || strcmp(address, configured)) return 0;
    const char *prefix = "unix:path=/run/user/";
    if (strncmp(address, prefix, strlen(prefix))) return 0;
    const char *number = address + strlen(prefix);
    if (*number < '1' || *number > '9') return 0;
    char *end;
    errno = 0;
    unsigned long uid = strtoul(number, &end, 10);
    if (errno || uid >= UINT_MAX || strcmp(end, "/bus")) return 0;
    struct stat bus;
    if (lstat(address + strlen("unix:path="), &bus) || !S_ISSOCK(bus.st_mode) || bus.st_uid != uid) return 0;
    return (uid_t)uid;
}

static int enter_desktop(uid_t uid) {
    /* libc's setresuid wrapper changes every thread; this syscall affects only
     * the calling thread during connection/authentication. Saved UID stays 0. */
    return syscall(SYS_setresuid, uid, uid, 0);
}

static void restore_root(int saved_errno) {
    if (syscall(SYS_setresuid, 0, 0, 0)) {
        static const char message[] = "uuyc-kde: failed to restore bus caller credentials\n";
        (void)write(STDERR_FILENO, message, sizeof(message) - 1);
        _exit(126);
    }
    errno = saved_errno;
}

DBusConnection *dbus_connection_open_private(const char *address, DBusError *error) {
    typedef DBusConnection *(*function)(const char *, DBusError *);
    static _Atomic(function) original;
    function call = atomic_load(&original);
    if (!call) {
        call = (function)dlsym(RTLD_NEXT, "dbus_connection_open_private");
        atomic_store(&original, call);
    }
    uid_t uid = desktop_uid(address);
    if (!uid) return call(address, error);
    /* Reserve a slot before connecting; exhaustion falls back to native
     * behavior rather than leaving an unauthenticated impersonated socket. */
    pthread_mutex_lock(&pending_lock);
    size_t slot;
    for (slot = 0; slot < sizeof(pending) / sizeof(pending[0]); slot++)
        if (!pending[slot].uid) break;
    if (slot == sizeof(pending) / sizeof(pending[0])) {
        pthread_mutex_unlock(&pending_lock);
        return call(address, error);
    }
    pending[slot].uid = uid;
    pthread_mutex_unlock(&pending_lock);
    DBusConnection *connection = NULL;
    if (!enter_desktop(uid)) {
        connection = call(address, error);
        restore_root(errno);
    }
    pthread_mutex_lock(&pending_lock);
    pending[slot].connection = connection;
    if (!connection) pending[slot].uid = 0;
    pthread_mutex_unlock(&pending_lock);
    return connection;
}

dbus_bool_t dbus_bus_register(DBusConnection *connection, DBusError *error) {
    typedef dbus_bool_t (*function)(DBusConnection *, DBusError *);
    static _Atomic(function) original;
    function call = atomic_load(&original);
    if (!call) {
        call = (function)dlsym(RTLD_NEXT, "dbus_bus_register");
        atomic_store(&original, call);
    }
    uid_t uid = 0;
    pthread_mutex_lock(&pending_lock);
    for (size_t slot = 0; slot < sizeof(pending) / sizeof(pending[0]); slot++) {
        if (pending[slot].connection == connection && pending[slot].uid) {
            uid = pending[slot].uid;
            pending[slot] = (struct pending_connection){0};
            break;
        }
    }
    pthread_mutex_unlock(&pending_lock);
    if (!uid) return call(connection, error);
    if (enter_desktop(uid)) return FALSE;
    dbus_bool_t result = call(connection, error);
    restore_root(errno);
    return result;
}

void *dlopen(const char *filename, int flags) {
    typedef void *(*function)(const char *, int);
    static _Atomic(function) original;
    function call = atomic_load(&original);
    if (!call) {
        call = (function)dlsym(RTLD_NEXT, "dlopen");
        atomic_store(&original, call);
    }
    if (filename && !strcmp(filename, "libdbus-1.so.3")) {
        Dl_info caller, self;
        if (dladdr(__builtin_return_address(0), &caller) && caller.dli_fname &&
            !strcmp(caller.dli_fname, "/opt/uuyc/lib/libstreamer.so") &&
            dladdr((void *)dbus_connection_open_private, &self) && self.dli_fname) {
            /* The streamer uses dlsym on an explicit handle. Return this
             * module, whose libdbus dependency supplies the other symbols. */
            return call(self.dli_fname, flags);
        }
    }
    return call(filename, flags);
}

int execve(const char *path, char *const argv[], char *const environment[]) {
    typedef int (*function)(const char *, char *const[], char *const[]);
    static _Atomic(function) original;
    function call = atomic_load(&original);
    if (!call) {
        call = (function)dlsym(RTLD_NEXT, "execve");
        atomic_store(&original, call);
    }
    const char *preload = getenv("LD_PRELOAD");
    if (strcmp(path, "/opt/uuyc/bin/uuyc_server") || !preload || !*preload)
        return call(path, argv, environment);
    size_t count = 0;
    while (environment[count]) count++;
    char **replacement = calloc(count + 3, sizeof(char *));
    char *entry = NULL;
    char proxy[PATH_MAX];
    const char *runtime = NULL;
    for (size_t index = 0; index < count; index++)
        if (!strncmp(environment[index], "XDG_RUNTIME_DIR=", 16)) runtime = environment[index] + 16;
    struct stat endpoint;
    int use_proxy = runtime && snprintf(proxy, sizeof(proxy), "%s/uuyc-kde-wayland", runtime) < (int)sizeof(proxy)
        && !lstat(proxy, &endpoint) && S_ISSOCK(endpoint.st_mode) && endpoint.st_uid != 0;
    if (!replacement || asprintf(&entry, "LD_PRELOAD=%s", preload) < 0) {
        free(replacement);
        errno = ENOMEM;
        return -1;
    }
    size_t used = 0;
    for (size_t index = 0; index < count; index++) {
        if (!strncmp(environment[index], "LD_PRELOAD=", 11)) continue;
        if (use_proxy && !strncmp(environment[index], "WAYLAND_DISPLAY=", 16)) continue;
        replacement[used++] = environment[index];
    }
    replacement[used++] = entry;
    if (use_proxy) replacement[used++] = "WAYLAND_DISPLAY=uuyc-kde-wayland";
    int result = call(path, argv, replacement);
    int saved_errno = errno;
    free(entry);
    free(replacement);
    errno = saved_errno;
    return result;
}
