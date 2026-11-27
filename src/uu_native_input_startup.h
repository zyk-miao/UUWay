/* Windows types and the bounded settle/attach helpers are supplied by the
 * bootstrap translation unit; the deterministic probe uses a virtual clock. */
#ifndef UU_NATIVE_INPUT_STARTUP_H
#define UU_NATIVE_INPUT_STARTUP_H

#define INPUT_ATTACH_TIMEOUT_MS 35000
#define INPUT_DIAGNOSTIC_TIMEOUT_MS 20000
#define INPUT_HOOK_BUDGET_MS 70000
#define INPUT_HOOK_RETRY_MS 3000

static DWORD hook_server_input(const WCHAR *folder, DWORD target, HANDLE target_process, HANDLE stop)
{
    ULONGLONG hook_deadline = GetTickCount64() + INPUT_HOOK_BUDGET_MS;
    DWORD status = settle_server(target_process, stop, 20000);
    if (status) return status;
    status = ERROR_TIMEOUT;
    /* A successful grace period must still run the first injection. Retry
     * failures only while the same process lives, within the total budget. */
    for (unsigned attempt = 0; attempt < 5; ++attempt) {
        ULONGLONG now = GetTickCount64();
        if (now >= hook_deadline) break;
        DWORD remaining = (DWORD)(hook_deadline - now);
        DWORD delay = attempt ? (remaining < INPUT_HOOK_RETRY_MS ? remaining : INPUT_HOOK_RETRY_MS) : 0;
        if (attempt) event("native_input_hook_retry", status);
        DWORD waited = settle_server(target_process, stop, delay);
        if (waited) return waited;
        now = GetTickCount64();
        if (now >= hook_deadline) break;
        remaining = (DWORD)(hook_deadline - now);
        {
            /* A PID captured before the grace period can be stale: UU's
             * server restarts during startup. Re-resolve it and record both
             * values so a mismatch is visible instead of silent. */
            DWORD current = server_pid();
            WCHAR diag[32768], line[256];
            swprintf(diag, 32768, L"%lsinjector.log", folder);
            HANDLE d = CreateFileW(diag, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                   NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
            if (d != INVALID_HANDLE_VALUE) {
                int n = swprintf(line, 256, L"attempt=%u target=%lu current=%lu\n", attempt, target, current);
                DWORD written = 0;
                WriteFile(d, line, (DWORD)(n * sizeof(WCHAR)), &written, NULL);
                CloseHandle(d);
            }
            if (current && current != target) target = current;
        }
        status = attach_input(folder, target,
                              remaining < INPUT_ATTACH_TIMEOUT_MS ? remaining : INPUT_ATTACH_TIMEOUT_MS);
        if (!status) break;
    }
    return status;
}
#endif
