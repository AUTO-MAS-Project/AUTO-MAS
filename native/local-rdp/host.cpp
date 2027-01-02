#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <windowsx.h>
#include <d3d11.h>
#include <dcomp.h>
#include <dxgi1_2.h>
#include <io.h>
#include <objbase.h>
#include <wrl/client.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <memory>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

#include <cjson/cJSON.h>
#include "ycn_rdp.h"

using Microsoft::WRL::ComPtr;

namespace {
constexpr UINT connection_event = WM_APP + 1;
constexpr UINT disconnect_event = WM_APP + 2;
constexpr UINT_PTR frame_timer = 1;
constexpr UINT32 max_dimension = 8192;
constexpr UINT32 min_desktop_width = 640;
constexpr UINT32 min_desktop_height = 480;
HANDLE protocol_output;

void emit(const char* state, const char* detail = nullptr) {
    std::unique_ptr<cJSON, decltype(&cJSON_Delete)> message(cJSON_CreateObject(), cJSON_Delete);
    if (!message) return;
    cJSON_AddStringToObject(message.get(), "state", state);
    if (detail) cJSON_AddStringToObject(message.get(), "detail", detail);
    char* text = cJSON_PrintUnformatted(message.get());
    if (!text) return;
    const std::string line = std::string(text) + "\n";
    cJSON_free(text);
    DWORD written = 0;
    WriteFile(protocol_output, line.data(), static_cast<DWORD>(line.size()), &written, nullptr);
}

bool set_protocol_output() {
    const HANDLE process = GetCurrentProcess();
    if (!DuplicateHandle(process, GetStdHandle(STD_OUTPUT_HANDLE), process, &protocol_output,
                         0, FALSE, DUPLICATE_SAME_ACCESS)) return false;
    SetStdHandle(STD_OUTPUT_HANDLE, GetStdHandle(STD_ERROR_HANDLE));
    return _dup2(_fileno(stderr), _fileno(stdout)) == 0;
}

struct ProcessHandleCloser {
    void operator()(void* handle) const { CloseHandle(handle); }
};
using ProcessHandle = std::unique_ptr<void, ProcessHandleCloser>;

ProcessHandle window_process(HWND window, DWORD expected_pid) {
    ProcessHandle process(OpenProcess(SYNCHRONIZE, FALSE, expected_pid));
    DWORD actual_pid = 0;
    GetWindowThreadProcessId(window, &actual_pid);
    if (!process || !actual_pid || actual_pid != expected_pid ||
        WaitForSingleObject(process.get(), 0) != WAIT_TIMEOUT) return {};
    return process;
}

struct Host {
    ProcessHandle attached_owner;
    HWND owner = nullptr;
    DWORD host_session = 0;
    std::string view_command;
    HWND window = nullptr;
    int session = 0;
    bool connected = false;
    bool manual_input = true;
    bool held_keys[512]{};
    uint32_t held_buttons = 0;
    uint16_t pointer_x = 0, pointer_y = 0;
    std::atomic<bool> dirty{false};
    std::atomic<bool> native_done{false};
    std::mutex disconnect_mutex;
    std::string disconnect_detail;
    void* direct = nullptr;
    ComPtr<IDCompositionDevice> composition;
    ComPtr<IDCompositionTarget> target;
    ComPtr<IDCompositionVisual> visual;
    ComPtr<IDXGISwapChain1> displayed;
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<IDXGISwapChain1> fallback;
    std::vector<uint8_t> pixels;
    UINT32 width = 0;
    UINT32 height = 0;
    UINT32 stride = 0;
    UINT32 fallback_width = 0;
    UINT32 fallback_height = 0;
    LONG client_width = 0;
    LONG client_height = 0;
    ULONGLONG diagnostic_tick = 0;
    bool direct_unavailable = false;

    bool init_visual() {
        return SUCCEEDED(DCompositionCreateDevice(
                   nullptr, IID_PPV_ARGS(composition.ReleaseAndGetAddressOf()))) &&
               SUCCEEDED(composition->CreateTargetForHwnd(window, TRUE, target.GetAddressOf())) &&
               SUCCEEDED(composition->CreateVisual(visual.GetAddressOf())) &&
               SUCCEEDED(target->SetRoot(visual.Get())) && SUCCEEDED(composition->Commit());
    }

    bool drawable() const {
        return owner && client_width > 0 && client_height > 0 && IsWindowVisible(window)
            && !IsIconic(GetAncestor(owner, GA_ROOT));
    }

    struct Viewport {
        float left, top, width, height, scale;
    };

    Viewport viewport(bool gpu) const {
        const float scale = std::min(static_cast<float>(client_width) / width,
                                     static_cast<float>(client_height) / height);
        if (gpu) {
            const float w = width * scale, h = height * scale;
            return {(client_width - w) / 2, (client_height - h) / 2, w, h, scale};
        }
        // GDI rounds the destination rectangle to whole pixels.
        const double ratio = std::min(double(client_width) / width, double(client_height) / height);
        const int w = static_cast<int>(width * ratio), h = static_cast<int>(height * ratio);
        return {float((client_width - w) / 2), float((client_height - h) / 2),
                float(w), float(h), scale};
    }

    void fit() {
        if (!client_width || !client_height || !displayed || !width || !height || !visual) return;
        const auto area = viewport(true);
        const D2D_MATRIX_3X2_F transform = {
            area.scale, 0, 0, area.scale, area.left, area.top,
        };
        visual->SetTransform(transform);
        composition->Commit();
    }

    bool present_chain(IDXGISwapChain1* chain) {
        if (displayed.Get() == chain) return true;
        if (!visual || FAILED(visual->SetContent(chain))) return false;
        displayed = chain;
        fit();
        return true;
    }

    void clear_chain() {
        if (!visual || !displayed) return;
        visual->SetContent(nullptr);
        composition->Commit();
        displayed.Reset();
    }

    bool create_fallback() {
        if (!visual) return false;
        if (!device && FAILED(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr,
                D3D11_CREATE_DEVICE_BGRA_SUPPORT, nullptr, 0, D3D11_SDK_VERSION,
                device.GetAddressOf(), nullptr, context.GetAddressOf()))) return false;
        ComPtr<IDXGIDevice> dxgi;
        ComPtr<IDXGIAdapter> adapter;
        ComPtr<IDXGIFactory2> factory;
        if (FAILED(device.As(&dxgi)) || FAILED(dxgi->GetAdapter(adapter.GetAddressOf())) ||
            FAILED(adapter->GetParent(IID_PPV_ARGS(factory.GetAddressOf())))) return false;
        if (displayed.Get() == fallback.Get()) clear_chain();
        DXGI_SWAP_CHAIN_DESC1 description{};
        description.Width = width;
        description.Height = height;
        description.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        description.SampleDesc.Count = 1;
        description.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        description.BufferCount = 2;
        description.Scaling = DXGI_SCALING_STRETCH;
        description.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
        description.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
        if (FAILED(factory->CreateSwapChainForComposition(device.Get(), &description, nullptr,
                        fallback.ReleaseAndGetAddressOf()))) return false;
        fallback_width = width;
        fallback_height = height;
        return true;
    }

    void present_pixels() {
        if (pixels.empty()) pixels.resize(4);
        UINT32 frame_width = 0, frame_height = 0, frame_stride = 0;
        auto copy = [&] {
            return ycn_rdp_copy_frame(session, pixels.data(), static_cast<UINT32>(pixels.size()),
                                      &frame_width, &frame_height, &frame_stride);
        };
        int result = copy();
        if (result == YCN_ERR_NO_MEMORY && frame_width && frame_height &&
            frame_width <= max_dimension && frame_height <= max_dimension &&
            frame_stride >= frame_width * 4 && frame_stride <= max_dimension * 4) {
            pixels.resize(static_cast<size_t>(frame_stride) * frame_height);
            result = copy();
        }
        if (result != YCN_OK) return;
        width = frame_width;
        height = frame_height;
        stride = frame_stride;
        if ((fallback && fallback_width == width && fallback_height == height) || create_fallback()) {
            ComPtr<ID3D11Texture2D> back_buffer;
            if (SUCCEEDED(fallback->GetBuffer(0, IID_PPV_ARGS(back_buffer.GetAddressOf())))) {
                context->UpdateSubresource(back_buffer.Get(), 0, nullptr, pixels.data(), stride, 0);
                if (SUCCEEDED(fallback->Present(0, DXGI_PRESENT_DO_NOT_WAIT)) &&
                    present_chain(fallback.Get())) return;
            }
            fallback.Reset();
        }
        clear_chain();
        InvalidateRect(window, nullptr, FALSE);
    }

    void present() {
        const bool ready = dirty.exchange(false);
        if (!direct_unavailable && visual && ycn_rdp_avc444_active_v1(session)) {
            UINT32 direct_width = 0, direct_height = 0;
            void* chain = nullptr;
            const int result = ycn_rdp_avc444_present_v1(session, &direct, &chain,
                                                         &direct_width, &direct_height);
            if (result > 0 && chain) {
                const bool resized = width != direct_width || height != direct_height;
                width = direct_width;
                height = direct_height;
                if (present_chain(static_cast<IDXGISwapChain1*>(chain))) {
                    if (resized) fit();
                    return;
                }
            } else if (result >= 0) {
                return;
            }
            direct_unavailable = true;
            ycn_rdp_avc444_disable_v1(session);
            clear_chain();
            ycn_rdp_avc444_release_v1(direct);
            direct = nullptr;
        }
        if (ready) present_pixels();
    }

    void resize() {
        if (!owner) return;
        RECT rect{};
        if (!GetClientRect(owner, &rect)) return;
        if (rect.right <= 0 || rect.bottom <= 0) {
            client_width = client_height = 0;
            return;
        }
        if (rect.right == client_width && rect.bottom == client_height) return;
        client_width = rect.right;
        client_height = rect.bottom;
        SetWindowPos(window, HWND_TOP, 0, 0, client_width, client_height, SWP_NOACTIVATE);
        fit();
        // The desktop may be static after reattachment. Repaint the latest snapshot.
        dirty.store(true);
    }

    // Minimize can swallow the physical key/button up. Do not leave a modifier
    // or drag active in the target when the view or manual control goes away.
    void release_input() {
        for (unsigned i = 0; i < 512; ++i) {
            if (!held_keys[i]) continue;
            held_keys[i] = false;
            ycn_rdp_send_key(session, false, i >> 8, static_cast<uint16_t>(i & 0xff));
        }
        for (uint32_t button = 0x1000; button <= 0x4000; button <<= 1) {
            if (held_buttons & button) ycn_rdp_send_mouse(session, button, pointer_x, pointer_y);
        }
        held_buttons = 0;
        if (GetCapture() == window) ReleaseCapture();
    }

    bool move_view(HWND next, DWORD expected_pid) {
        ProcessHandle next_owner;
        if (next) {
            next_owner = window_process(next, expected_pid);
            if (!next_owner) return false;
            DWORD actual_pid = 0;
            DWORD next_session = 0;
            GetWindowThreadProcessId(next, &actual_pid);
            if (!actual_pid || actual_pid != expected_pid ||
                !ProcessIdToSessionId(actual_pid, &next_session) ||
                next_session != host_session) return false;
        }
        release_input();
        ShowWindow(window, SW_HIDE);
        const auto old = GetWindowLongPtrW(window, GWL_STYLE);
        auto style = old & ~(WS_CHILD | WS_POPUP);
        style |= next ? WS_CHILD : WS_POPUP;
        SetLastError(0);
        if (!SetWindowLongPtrW(window, GWL_STYLE, style) && GetLastError()) return false;
        SetLastError(0);
        if (!SetParent(window, next) && GetLastError()) {
            SetWindowLongPtrW(window, GWL_STYLE, old);
            return false;
        }
        owner = next;
        attached_owner = std::move(next_owner);
        client_width = 0;
        client_height = 0;
        if (next) {
            resize();
            ShowWindow(window, SW_SHOWNA);
        }
        return true;
    }

    bool consume(char byte) {
        if (!view_command.empty()) {
            if (byte != '\n') {
                if (view_command.size() >= 40) return false;
                view_command.push_back(byte);
                return true;
            }
            auto command = std::move(view_command);
            view_command.clear();
            const auto delimiter = command.find(',');
            if (delimiter == std::string::npos || delimiter < 2 ||
                command.find_first_not_of("0123456789", 1) != delimiter ||
                command.find_first_not_of("0123456789", delimiter + 1) != std::string::npos ||
                delimiter + 1 == command.size()) return false;
            char* end = nullptr;
            const auto hwnd = std::strtoull(command.c_str() + 1, &end, 10);
            const auto pid = std::strtoull(command.c_str() + delimiter + 1, &end, 10);
            const bool moved = hwnd && pid && pid <= 0xffffffffULL &&
                move_view(reinterpret_cast<HWND>(hwnd), static_cast<DWORD>(pid));
            emit("view", moved ? "attached" : "error");
            return true;
        }
        if (byte == 'A') {
            view_command = "A";
            return true;
        }
        if (byte == 'D') {
            emit("view", move_view(nullptr, 0) ? "detached" : "error");
            return true;
        }
        if (byte != 'M' && byte != 'R') return false;
        if (byte == 'R') release_input();
        manual_input = byte == 'M';
        EnableWindow(window, manual_input);
        emit("control", manual_input ? "manual" : "mas");
        return true;
    }

    void pointer(UINT message, WPARAM keys, LPARAM position) {
        if (!connected || !width || !height || !client_width || !client_height) return;
        POINT point{GET_X_LPARAM(position), GET_Y_LPARAM(position)};
        if (message == WM_MOUSEWHEEL) ScreenToClient(window, &point);
        const auto area = viewport(displayed != nullptr);
        const float px = point.x + 0.5f - area.left, py = point.y + 0.5f - area.top;
        const bool inside = px >= 0 && px < area.width && py >= 0 && py < area.height;
        uint32_t flags = 0x0800; // Pointer move.
        switch (message) {
            case WM_LBUTTONDOWN: case WM_LBUTTONUP: flags = 0x1000; break;
            case WM_RBUTTONDOWN: case WM_RBUTTONUP: flags = 0x2000; break;
            case WM_MBUTTONDOWN: case WM_MBUTTONUP: flags = 0x4000; break;
            case WM_MOUSEWHEEL: flags = 0x0200 | (GET_WHEEL_DELTA_WPARAM(keys) & 0x1ff); break;
        }
        const bool up = message == WM_LBUTTONUP || message == WM_RBUTTONUP || message == WM_MBUTTONUP;
        // Ignore letterbox input, including a release whose press was outside.
        // A drag ending outside still owes the target a release at its last valid point.
        if (up && !(held_buttons & flags)) return;
        if (!inside && !up) return;
        if (inside) {
            pointer_x = static_cast<uint16_t>(std::min(px * width / area.width, float(width - 1)));
            pointer_y = static_cast<uint16_t>(std::min(py * height / area.height, float(height - 1)));
        }
        if (message == WM_LBUTTONDOWN || message == WM_RBUTTONDOWN || message == WM_MBUTTONDOWN) {
            SetFocus(window);
            SetCapture(window);
            held_buttons |= flags;
            flags |= 0x8000;
        } else if (up) {
            held_buttons &= ~flags;
            if (!held_buttons) ReleaseCapture();
        }
        ycn_rdp_send_mouse(session, flags, pointer_x, pointer_y);
    }

    void paint() const {
        PAINTSTRUCT paint{};
        HDC dc = BeginPaint(window, &paint);
        FillRect(dc, &paint.rcPaint, static_cast<HBRUSH>(GetStockObject(BLACK_BRUSH)));
        if (drawable() && !displayed && !pixels.empty() && stride == width * 4 && width && height) {
            BITMAPINFO bitmap{};
            bitmap.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
            bitmap.bmiHeader.biWidth = static_cast<LONG>(width);
            bitmap.bmiHeader.biHeight = -static_cast<LONG>(height);
            bitmap.bmiHeader.biPlanes = 1;
            bitmap.bmiHeader.biBitCount = 32;
            const auto area = viewport(false);
            StretchDIBits(dc, static_cast<int>(area.left), static_cast<int>(area.top),
                          static_cast<int>(area.width), static_cast<int>(area.height),
                          0, 0, width, height, pixels.data(),
                          &bitmap, DIB_RGB_COLORS, SRCCOPY);
        }
        EndPaint(window, &paint);
    }
};

LRESULT CALLBACK window_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message == WM_NCCREATE) {
        const auto create = reinterpret_cast<CREATESTRUCTW*>(lparam);
        SetWindowLongPtrW(window, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(create->lpCreateParams));
        return TRUE;
    }
    auto host = reinterpret_cast<Host*>(GetWindowLongPtrW(window, GWLP_USERDATA));
    if (!host) return DefWindowProcW(window, message, wparam, lparam);
    switch (message) {
        case WM_TIMER: {
            DWORD available = 0;
            if ((host->attached_owner && WaitForSingleObject(host->attached_owner.get(), 0) != WAIT_TIMEOUT) ||
                (host->owner && !IsWindow(host->owner)) ||
                !PeekNamedPipe(GetStdHandle(STD_INPUT_HANDLE), nullptr, 0,
                               nullptr, &available, nullptr)) {
                PostQuitMessage(0);
                break;
            }
            for (DWORD i = 0; i < std::min<DWORD>(available, 64); ++i) {
                char byte = 0;
                DWORD read = 0;
                if (!ReadFile(GetStdHandle(STD_INPUT_HANDLE), &byte, 1, &read, nullptr) ||
                    read != 1 || !host->consume(byte)) {
                    PostQuitMessage(0);
                    break;
                }
            }
            host->resize();
            if (!host->connected) break;
            // use_gfx=1 keeps FreeRDP automatic ACKs and the latest decoded frame.
            // A hidden carrier needs neither a swap-chain present nor CPU readback.
            if (host->drawable()) host->present();
            const ULONGLONG now = GetTickCount64();
            if (now - host->diagnostic_tick >= 2500) {
                char diagnostic[8192]{};
                ycn_rdp_diag(host->session, diagnostic, sizeof(diagnostic));
                emit("diagnostics", diagnostic);
                host->diagnostic_tick = now;
            }
            break;
        }
        case connection_event:
            host->connected = true;
            emit("connected");
            break;
        case disconnect_event:
            if (!host->connected || wparam == YCN_DISCONNECT_ERROR) {
                const std::lock_guard lock(host->disconnect_mutex);
                emit("error", host->disconnect_detail.empty()
                    ? "FreeRDP 连接结束，请检查 RDP 环境、账户和凭据"
                    : host->disconnect_detail.c_str());
            } else {
                emit("disconnected");
            }
            PostQuitMessage(0);
            break;
        case WM_PAINT:
            host->paint();
            break;
        case WM_GETDLGCODE:
            return DLGC_WANTALLKEYS;
        case WM_KEYDOWN: case WM_SYSKEYDOWN: case WM_KEYUP: case WM_SYSKEYUP:
            if (host->connected && host->manual_input && host->drawable()) {
                const bool down = message == WM_KEYDOWN || message == WM_SYSKEYDOWN;
                const auto key = static_cast<uint16_t>((lparam >> 16) & 0x1ff);
                host->held_keys[key] = down;
                ycn_rdp_send_key(host->session, down, key >> 8, key & 0xff);
            }
            break;
        case WM_SETFOCUS:
            if (host->connected && host->manual_input && host->drawable()) {
                uint32_t locks = 0;
                if (GetKeyState(VK_SCROLL) & 1) locks |= YCN_KBD_SYNC_SCROLL_LOCK;
                if (GetKeyState(VK_NUMLOCK) & 1) locks |= YCN_KBD_SYNC_NUM_LOCK;
                if (GetKeyState(VK_CAPITAL) & 1) locks |= YCN_KBD_SYNC_CAPS_LOCK;
                ycn_rdp_send_keyboard_sync(host->session, locks);
            }
            break;
        case WM_MOUSEMOVE: case WM_MOUSEWHEEL: case WM_LBUTTONDOWN: case WM_LBUTTONUP:
        case WM_RBUTTONDOWN: case WM_RBUTTONUP: case WM_MBUTTONDOWN: case WM_MBUTTONUP:
            if (host->manual_input && host->drawable()) host->pointer(message, wparam, lparam);
            break;
        case WM_CLOSE: case WM_DESTROY:
            PostQuitMessage(0);
            break;
        default:
            return DefWindowProcW(window, message, wparam, lparam);
    }
    return 0;
}

const char* string_field(const cJSON* request, const char* key) {
    return cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(request, key));
}

int int_field(const cJSON* request, const char* key) {
    const auto field = cJSON_GetObjectItemCaseSensitive(request, key);
    return cJSON_IsNumber(field) ? field->valueint : 0;
}

int run() {
    std::string input;
    if (!std::getline(std::cin, input) || input.size() > 4096) return 1;
    std::unique_ptr<cJSON, decltype(&cJSON_Delete)> request(cJSON_Parse(input.c_str()), cJSON_Delete);
    SecureZeroMemory(input.data(), input.size());
    const auto hwnd = string_field(request.get(), "hwnd");
    const auto host_name = string_field(request.get(), "host");
    const auto account = string_field(request.get(), "username");
    auto password = cJSON_GetStringValue(cJSON_GetObjectItemCaseSensitive(request.get(), "password"));
    const auto port = int_field(request.get(), "port");
    const DWORD parent_pid = int_field(request.get(), "parentPid");
    auto host_storage = std::make_unique<Host>();
    auto& host = *host_storage;
    char* end = nullptr;
    host.owner = hwnd ? reinterpret_cast<HWND>(std::strtoull(hwnd, &end, 10)) : nullptr;
    DWORD owner_pid = 0;
    DWORD owner_session = 0;
    if (host.owner) GetWindowThreadProcessId(host.owner, &owner_pid);
    if (!ProcessIdToSessionId(GetCurrentProcessId(), &host.host_session) ||
        !hwnd || !end || *end ||
        (host.owner
            ? !owner_pid || owner_pid != parent_pid ||
              !ProcessIdToSessionId(owner_pid, &owner_session) || owner_session != host.host_session
            : std::string(hwnd) != "0" || parent_pid != 0) ||
        !host_name || std::string(host_name) != "127.0.0.2" || !account || !*account ||
        !password || !*password || port <= 0 || port > 65535) {
        emit("error", "本地 FreeRDP 连接参数无效");
        return 1;
    }

    if (host.owner) {
        host.attached_owner = window_process(host.owner, parent_pid);
        if (!host.attached_owner) {
            emit("error", "预览所属进程已退出");
            return 1;
        }
    }
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    const auto instance = GetModuleHandleW(nullptr);
    WNDCLASSW klass{};
    klass.lpfnWndProc = window_proc;
    klass.lpszClassName = L"AutoMasLocalRdp";
    klass.hInstance = instance;
    klass.hCursor = LoadCursor(nullptr, IDC_ARROW);
    RegisterClassW(&klass);
    const DWORD style = host.owner ? WS_CHILD | WS_VISIBLE | WS_CLIPSIBLINGS : WS_POPUP;
    host.window = CreateWindowExW(0, klass.lpszClassName, L"", style,
                                 0, 0, 1, 1, host.owner, nullptr, instance, &host);
    if (!host.window) {
        emit("error", "无法创建 FreeRDP 内嵌窗口");
        return 1;
    }
    host.resize();
    const bool has_composition = host.init_visual();
    if (!has_composition) {
        host.visual.Reset();
        host.target.Reset();
        host.composition.Reset();
    }
    const auto capabilities = ycn_rdp_decode_capabilities();
    const auto graphics = has_composition && (capabilities & YCN_DECODE_CAP_AVC444_DIRECT)
        ? YCN_GFX_OPTION_AVC444_DIRECT : 0;
    ycn_rdp_params params{};
    params.host = host_name;
    params.port = static_cast<uint16_t>(port);
    params.username = account;
    char machine[MAX_COMPUTERNAME_LENGTH + 1]{};
    DWORD machine_length = sizeof(machine);
    if (!strchr(account, '\\') && GetComputerNameA(machine, &machine_length)) params.domain = machine;
    params.password = password;
    params.desktop_width = std::clamp(int_field(request.get(), "width"), int(min_desktop_width), 4096);
    params.desktop_height = std::clamp(int_field(request.get(), "height"), int(min_desktop_height), 4096);
    params.color_depth = 32;
    // Match Yomori's negotiation for local listeners that require Standard RDP Security.
    params.use_nla = -1;
    params.allow_selfsigned = 1; // The native host enforces the loopback-only endpoint above.
    params.use_gfx = 1;
    ycn_rdp_callbacks callbacks{};
    callbacks.on_connected = [](void* user, int, uint32_t, uint32_t) {
        PostMessageW(static_cast<Host*>(user)->window, connection_event, 0, 0);
    };
    callbacks.on_frame_ready = [](void* user, int, uint32_t, uint32_t, uint32_t) {
        static_cast<Host*>(user)->dirty.store(true);
    };
    callbacks.on_disconnected = [](void* user, int, int reason, const char* detail) {
        const auto host = static_cast<Host*>(user);
        {
            const std::lock_guard lock(host->disconnect_mutex);
            if (detail) host->disconnect_detail = detail;
        }
        PostMessageW(host->window, disconnect_event, reason, 0);
        host->native_done.store(true);
    };
    emit("connecting");
    host.session = ycn_rdp_connect_ex2(&params, &callbacks, &host, YCN_DECODE_POLICY_AUTO_HW, graphics);
    SecureZeroMemory(password, strlen(password));
    request.reset();
    if (host.session <= 0) {
        emit("error", "无法启动 FreeRDP 会话");
        DestroyWindow(host.window);
        return 1;
    }
    SetTimer(host.window, frame_timer, 16, nullptr);
    MSG message{};
    while (GetMessageW(&message, nullptr, 0, 0) > 0) {
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    KillTimer(host.window, frame_timer);
    host.clear_chain();
    if (host.direct) ycn_rdp_avc444_release_v1(host.direct);
    ycn_rdp_disconnect(host.session);
    if (IsWindow(host.window)) DestroyWindow(host.window);
    // The C ABI can return after its five-second timeout. Keep callback storage
    // alive until this single-session process exits if native is still stopping.
    if (!host.native_done.load()) host_storage.release();
    return 0;
}
} // namespace

int main() {
    if (!set_protocol_output()) return 1;
    const HRESULT initialized = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    if (FAILED(initialized)) return 1;
    const int status = run();
    CoUninitialize();
    CloseHandle(protocol_output);
    return status;
}
