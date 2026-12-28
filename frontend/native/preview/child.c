#define WIN32_LEAN_AND_MEAN
#define NAPI_VERSION 8
#include <windows.h>
#include <node_api.h>

// Electron is renamed when packaged. Resolve Node-API on the current executable
// rather than depending on a node.exe import library.
#define NODE_FUNCTIONS(F) \
    F(napi_get_cb_info) F(napi_get_value_bigint_uint64) F(napi_create_bigint_uint64) \
    F(napi_get_value_int32) F(napi_throw_error) F(napi_define_properties)
#define DECLARE(name) static __typeof__(&name) api_##name;
NODE_FUNCTIONS(DECLARE)

static napi_value fail(napi_env env) {
    api_napi_throw_error(env, NULL, "local_preview_window_invalid");
    return NULL;
}

static HWND read_window(napi_env env, napi_value arg) {
    uint64_t raw;
    bool lossless;
    if (api_napi_get_value_bigint_uint64(env, arg, &raw, &lossless) != napi_ok || !lossless)
        return NULL;
    HWND window = (HWND)(uintptr_t)raw;
    DWORD pid = 0;
    if (!window || GetWindowThreadProcessId(window, &pid) != GetCurrentThreadId() ||
        pid != GetCurrentProcessId()) return NULL;
    return window;
}

static napi_value create(napi_env env, napi_callback_info info) {
    napi_value arg, result;
    size_t count = 1;
    if (api_napi_get_cb_info(env, info, &count, &arg, NULL, NULL) != napi_ok || count != 1)
        return fail(env);
    HWND shell = read_window(env, arg);
    RECT rc;
    if (!shell || !GetClientRect(shell, &rc)) return fail(env);
    // Always a hidden child, even during connection. RDP attaches its own HWND
    // below this one. Windows destroys the whole subtree with the preview.
    HWND child = CreateWindowExW(0, L"STATIC", L"", WS_CHILD | WS_CLIPSIBLINGS |
        WS_CLIPCHILDREN | SS_BLACKRECT | SS_NOTIFY, 0, 0, rc.right, rc.bottom,
        shell, NULL, GetModuleHandleW(NULL), NULL);
    if (!child) return fail(env);
    if (api_napi_create_bigint_uint64(env, (uintptr_t)child, &result) != napi_ok) {
        DestroyWindow(child);
        return fail(env);
    }
    return result;
}

static napi_value layout(napi_env env, napi_callback_info info) {
    napi_value args[8];
    size_t count = 8;
    if (api_napi_get_cb_info(env, info, &count, args, NULL, NULL) != napi_ok ||
        (count != 2 && count != 8)) return fail(env);
    HWND shell = read_window(env, args[0]), child = read_window(env, args[1]);
    if (!shell || !child || GetParent(child) != shell ||
        !(GetWindowLongW(child, GWL_STYLE) & WS_CHILD)) return fail(env);
    if (count == 2) {
        ShowWindow(child, SW_HIDE);
        return args[1];
    }
    // Scale both edges against the real client rectangle, including fractional DPI.
    int v[6];
    for (int i = 0; i < 6; ++i) {
        if (api_napi_get_value_int32(env, args[i+2], &v[i]) != napi_ok || v[i] < 0)
            return fail(env);
    }
    RECT rc;
    if (!v[2] || !v[3] || v[0] > v[4]-v[2] || v[1] > v[5]-v[3] ||
        !GetClientRect(shell, &rc)) return fail(env);
    int x = MulDiv(v[0], rc.right, v[4]), y = MulDiv(v[1], rc.bottom, v[5]);
    int right = MulDiv(v[0]+v[2], rc.right, v[4]);
    int bottom = MulDiv(v[1]+v[3], rc.bottom, v[5]);
    if (!SetWindowPos(child, HWND_TOP, x, y, right-x, bottom-y, SWP_NOACTIVATE | SWP_SHOWWINDOW))
        return fail(env);
    return args[1];
}

NAPI_MODULE_INIT() {
    HMODULE host = GetModuleHandleW(NULL);
#define LOAD(name) api_##name = (__typeof__(&name))(void *)GetProcAddress(host, #name); \
    if (!api_##name) return NULL;
    NODE_FUNCTIONS(LOAD)
    napi_property_descriptor methods[] = {
        { "create", NULL, create, NULL, NULL, NULL, napi_default, NULL },
        { "layout", NULL, layout, NULL, NULL, NULL, napi_default, NULL },
    };
    if (api_napi_define_properties(env, exports, 2, methods) != napi_ok) return fail(env);
    return exports;
}
