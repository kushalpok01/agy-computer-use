#include "capture.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <dwmapi.h>
#include <objbase.h>
#include <wincodec.h>

#include <algorithm>
#include <array>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstring>
#include <stdexcept>
#include <unordered_map>
#include <utility>

#ifdef _MSC_VER
#pragma comment(lib, "user32.lib")
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "windowscodecs.lib")
#endif

namespace agy {

namespace {

constexpr double kWindowsDefaultDpi = 96.0;
constexpr double kPidCacheTtlSeconds = 5.0;
constexpr size_t kPidCacheMaxEntries = 512;
constexpr uint32_t kMaskColorBgra = 0xFF141414u;

std::string wide_to_utf8(const wchar_t* wstr, int wlen = -1) {
    if (!wstr || wlen == 0) {
        return {};
    }
    int len = wlen;
    if (len < 0) {
        len = static_cast<int>(wcslen(wstr));
        if (len == 0) {
            return {};
        }
    }
    int bytes = WideCharToMultiByte(CP_UTF8, 0, wstr, len, nullptr, 0, nullptr, nullptr);
    if (bytes <= 0) {
        return {};
    }
    std::string out(static_cast<size_t>(bytes), '\0');
    WideCharToMultiByte(CP_UTF8, 0, wstr, len, out.data(), bytes, nullptr, nullptr);
    return out;
}

template <typename T>
class ComPtr {
public:
    ComPtr() = default;
    ~ComPtr() { reset(); }
    ComPtr(const ComPtr&) = delete;
    ComPtr& operator=(const ComPtr&) = delete;
    ComPtr(ComPtr&& other) noexcept : ptr_(other.ptr_) { other.ptr_ = nullptr; }
    ComPtr& operator=(ComPtr&& other) noexcept {
        if (this != &other) {
            reset();
            ptr_ = other.ptr_;
            other.ptr_ = nullptr;
        }
        return *this;
    }

    T* get() const noexcept { return ptr_; }
    T* operator->() const noexcept { return ptr_; }
    explicit operator bool() const noexcept { return ptr_ != nullptr; }

    T** put() noexcept {
        reset();
        return &ptr_;
    }

    void reset() noexcept {
        if (ptr_) {
            ptr_->Release();
            ptr_ = nullptr;
        }
    }

private:
    T* ptr_ = nullptr;
};

struct ThreadComInit {
    bool should_uninit = false;

    ThreadComInit() {
        HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        if (hr == S_OK || hr == S_FALSE) {
            should_uninit = true;
        }
        // RPC_E_CHANGED_MODE means COM is already initialized on this thread (e.g. STA).
    }

    ~ThreadComInit() {
        if (should_uninit) {
            CoUninitialize();
        }
    }
};

void ensure_com_initialized() {
    thread_local ThreadComInit com_guard;
    (void)com_guard;
}

struct PidCacheEntry {
    std::chrono::steady_clock::time_point timestamp;
    std::string name;
};

std::mutex g_pid_cache_mutex;
std::unordered_map<uint32_t, PidCacheEntry> g_pid_name_cache;

std::string resolve_process_name(uint32_t pid) {
    if (pid == 0) {
        return {};
    }
    const auto now = std::chrono::steady_clock::now();
    {
        std::lock_guard<std::mutex> lock(g_pid_cache_mutex);
        auto it = g_pid_name_cache.find(pid);
        if (it != g_pid_name_cache.end()) {
            double elapsed = std::chrono::duration<double>(now - it->second.timestamp).count();
            if (elapsed < kPidCacheTtlSeconds) {
                return it->second.name;
            }
        }
    }

    std::string resolved;
    HANDLE hproc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (hproc) {
        wchar_t path_buf[MAX_PATH * 4];
        DWORD size = static_cast<DWORD>(std::size(path_buf));
        if (QueryFullProcessImageNameW(hproc, 0, path_buf, &size) && size > 0) {
            const wchar_t* start = path_buf;
            const wchar_t* end = path_buf + size;
            const wchar_t* last_sep = nullptr;
            for (const wchar_t* p = start; p < end; ++p) {
                if (*p == L'\\' || *p == L'/') {
                    last_sep = p;
                }
            }
            const wchar_t* base = last_sep ? (last_sep + 1) : start;
            resolved = wide_to_utf8(base, static_cast<int>(end - base));
        }
        CloseHandle(hproc);
    }

    {
        std::lock_guard<std::mutex> lock(g_pid_cache_mutex);
        if (g_pid_name_cache.size() >= kPidCacheMaxEntries) {
            g_pid_name_cache.clear();
        }
        g_pid_name_cache[pid] = PidCacheEntry{now, resolved};
    }
    return resolved;
}

double detect_display_dpi_scale(int origin_x, int origin_y, int monitor_index) {
    using GetDpiForMonitorFn = HRESULT(WINAPI*)(HMONITOR, int, UINT*, UINT*);
    using GetDpiForSystemFn = UINT(WINAPI*)();

    POINT pt = (monitor_index == 0) ? POINT{0, 0} : POINT{origin_x, origin_y};
    HMONITOR hmon = MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST);
    if (hmon) {
        HMODULE shcore = LoadLibraryW(L"shcore.dll");
        if (shcore) {
            auto get_dpi_for_monitor =
                reinterpret_cast<GetDpiForMonitorFn>(GetProcAddress(shcore, "GetDpiForMonitor"));
            UINT dpi_x = 0;
            UINT dpi_y = 0;
            if (get_dpi_for_monitor &&
                get_dpi_for_monitor(hmon, 0 /* MDT_EFFECTIVE_DPI */, &dpi_x, &dpi_y) == S_OK &&
                dpi_x > 0) {
                FreeLibrary(shcore);
                return static_cast<double>(dpi_x) / kWindowsDefaultDpi;
            }
            FreeLibrary(shcore);
        }
    }

    HMODULE user32 = GetModuleHandleW(L"user32.dll");
    if (user32) {
        auto get_dpi_for_system =
            reinterpret_cast<GetDpiForSystemFn>(GetProcAddress(user32, "GetDpiForSystem"));
        if (get_dpi_for_system) {
            UINT dpi = get_dpi_for_system();
            if (dpi > 0) {
                return static_cast<double>(dpi) / kWindowsDefaultDpi;
            }
        }
    }

    return 1.0;
}

std::vector<IntRect> subtract_rect(const IntRect& base, const IntRect& occluder) {
    if (base.left >= base.right || base.top >= base.bottom) {
        return {};
    }
    const int il = std::max(base.left, occluder.left);
    const int it = std::max(base.top, occluder.top);
    const int ir = std::min(base.right, occluder.right);
    const int ib = std::min(base.bottom, occluder.bottom);

    if (il >= ir || it >= ib) {
        return {base};
    }

    std::vector<IntRect> strips;
    strips.reserve(4);
    if (base.top < it) {
        strips.push_back(IntRect{base.left, base.top, base.right, it});
    }
    if (ib < base.bottom) {
        strips.push_back(IntRect{base.left, ib, base.right, base.bottom});
    }
    if (base.left < il) {
        strips.push_back(IntRect{base.left, it, il, ib});
    }
    if (ir < base.right) {
        strips.push_back(IntRect{ir, it, base.right, ib});
    }
    return strips;
}

struct MonitorBounds {
    int left = 0;
    int top = 0;
    int width = 0;
    int height = 0;
};

BOOL CALLBACK enum_monitors_proc(HMONITOR hmon, HDC, LPRECT, LPARAM lparam) {
    auto* monitors = reinterpret_cast<std::vector<MonitorBounds>*>(lparam);
    MONITORINFO mi{};
    mi.cbSize = sizeof(mi);
    if (GetMonitorInfoW(hmon, &mi)) {
        int w = static_cast<int>(mi.rcMonitor.right - mi.rcMonitor.left);
        int h = static_cast<int>(mi.rcMonitor.bottom - mi.rcMonitor.top);
        if (w > 0 && h > 0) {
            monitors->push_back(MonitorBounds{
                static_cast<int>(mi.rcMonitor.left),
                static_cast<int>(mi.rcMonitor.top),
                w,
                h,
            });
        }
    }
    return TRUE;
}

std::vector<MonitorBounds> enumerate_monitors() {
    std::vector<MonitorBounds> monitors;

    int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    int vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    int vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    if (vw <= 0 || vh <= 0) {
        vx = 0;
        vy = 0;
        vw = std::max(1, GetSystemMetrics(SM_CXSCREEN));
        vh = std::max(1, GetSystemMetrics(SM_CYSCREEN));
    }
    monitors.push_back(MonitorBounds{vx, vy, vw, vh});

    EnumDisplayMonitors(nullptr, nullptr, enum_monitors_proc, reinterpret_cast<LPARAM>(&monitors));
    return monitors;
}

struct EnumWindowsContext {
    std::vector<WindowRect>* windows = nullptr;
    bool include_minimized = false;
};

BOOL CALLBACK enum_windows_proc(HWND hwnd, LPARAM lparam) {
    auto* ctx = reinterpret_cast<EnumWindowsContext*>(lparam);
    if (!ctx || !ctx->windows) {
        return TRUE;
    }
    auto* windows = ctx->windows;

    if (!IsWindowVisible(hwnd)) {
        return TRUE;
    }

    DWORD cloaked = 0;
    if (SUCCEEDED(DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, &cloaked, sizeof(cloaked))) &&
        cloaked != 0) {
        return TRUE;
    }

    const LONG_PTR ex_style = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
    // Skip click-through transparent overlays (e.g. cursor overlays, HUDs) that cannot
    // receive input and must never black out or hijack real windows underneath.
    if ((ex_style & WS_EX_TRANSPARENT) && (ex_style & WS_EX_LAYERED)) {
        return TRUE;
    }
    if (ex_style & WS_EX_LAYERED) {
        BYTE alpha = 255;
        DWORD flags = 0;
        if (GetLayeredWindowAttributes(hwnd, nullptr, &alpha, &flags) &&
            (flags & LWA_ALPHA) && alpha == 0) {
            return TRUE;
        }
    }

    const bool is_min = (IsIconic(hwnd) != FALSE);
    RECT rc{};
    if (is_min) {
        if (!ctx->include_minimized) {
            return TRUE;
        }
        // Only include real top-level application windows when minimized.
        if (GetWindow(hwnd, GW_OWNER) != nullptr || (ex_style & WS_EX_TOOLWINDOW) != 0) {
            return TRUE;
        }
        if (GetWindowTextLengthW(hwnd) <= 0) {
            return TRUE;
        }
    } else {
        bool got_rect = SUCCEEDED(
            DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, &rc, sizeof(rc)));
        if (!got_rect) {
            if (!GetWindowRect(hwnd, &rc)) {
                return TRUE;
            }
        }
        if (rc.right <= rc.left || rc.bottom <= rc.top) {
            return TRUE;
        }
    }

    DWORD raw_pid = 0;
    GetWindowThreadProcessId(hwnd, &raw_pid);
    uint32_t pid = static_cast<uint32_t>(raw_pid);

    std::string proc_name = resolve_process_name(pid);

    std::string title;
    int title_len = GetWindowTextLengthW(hwnd);
    if (title_len > 0) {
        std::wstring wtitle(static_cast<size_t>(title_len) + 1, L'\0');
        int copied = GetWindowTextW(hwnd, wtitle.data(), title_len + 1);
        if (copied > 0) {
            title = wide_to_utf8(wtitle.c_str(), copied);
        }
    }

    WindowRect w;
    w.hwnd = static_cast<uint64_t>(reinterpret_cast<uintptr_t>(hwnd));
    w.pid = pid;
    w.process_name = std::move(proc_name);
    w.title = std::move(title);
    w.left = static_cast<int>(rc.left);
    w.top = static_cast<int>(rc.top);
    w.right = static_cast<int>(rc.right);
    w.bottom = static_cast<int>(rc.bottom);
    w.z_order = static_cast<int>(windows->size());
    w.minimized = is_min;
    windows->push_back(std::move(w));
    return TRUE;
}

std::string to_upper_ascii(std::string s) {
    for (char& ch : s) {
        ch = static_cast<char>(std::toupper(static_cast<unsigned char>(ch)));
    }
    return s;
}

}  // namespace

JsonValue WindowRect::to_json() const {
    JsonValue obj = JsonValue::make_object();
    obj.set("hwnd", hwnd);
    obj.set("pid", pid);
    obj.set("process_name", process_name);
    obj.set("title", title);
    obj.set("left", left);
    obj.set("top", top);
    obj.set("right", right);
    obj.set("bottom", bottom);
    obj.set("z_order", z_order);
    obj.set("minimized", minimized);
    return obj;
}

bool enable_per_monitor_dpi_awareness() {
    static std::atomic<bool> dpi_enabled{false};
    if (dpi_enabled.load(std::memory_order_acquire)) {
        return true;
    }

    if (SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)) {
        dpi_enabled.store(true, std::memory_order_release);
        return true;
    }
    if (GetLastError() == ERROR_ACCESS_DENIED) {
        dpi_enabled.store(true, std::memory_order_release);
        return true;
    }

    using SetProcessDpiAwarenessFn = HRESULT(WINAPI*)(int);
    HMODULE shcore = LoadLibraryW(L"shcore.dll");
    if (shcore) {
        auto set_awareness = reinterpret_cast<SetProcessDpiAwarenessFn>(
            GetProcAddress(shcore, "SetProcessDpiAwareness"));
        if (set_awareness) {
            HRESULT hr = set_awareness(2 /* PROCESS_PER_MONITOR_DPI_AWARE */);
            if (hr == S_OK || hr == E_ACCESSDENIED) {
                FreeLibrary(shcore);
                dpi_enabled.store(true, std::memory_order_release);
                return true;
            }
        }
        FreeLibrary(shcore);
    }

    if (SetProcessDPIAware() || IsProcessDPIAware()) {
        dpi_enabled.store(true, std::memory_order_release);
        return true;
    }
    return false;
}

std::string get_current_desktop_name() {
    HDESK hdesk = GetThreadDesktop(GetCurrentThreadId());
    if (!hdesk) {
        return {};
    }
    wchar_t buf[256]{};
    DWORD needed = 0;
    if (!GetUserObjectInformationW(hdesk, UOI_NAME, buf, sizeof(buf), &needed)) {
        return {};
    }
    buf[std::size(buf) - 1] = L'\0';
    return wide_to_utf8(buf);
}

std::vector<WindowRect> list_app_windows(bool include_minimized) {
    std::vector<WindowRect> windows;
    EnumWindowsContext ctx{&windows, include_minimized};
    SetLastError(0);
    EnumWindows(enum_windows_proc, reinterpret_cast<LPARAM>(&ctx));
    return windows;
}

std::vector<WindowRect> list_visible_windows() {
    return list_app_windows(false);
}

bool bring_window_to_foreground(uint64_t hwnd_val) {
    if (hwnd_val == 0) {
        return false;
    }
    HWND h = reinterpret_cast<HWND>(static_cast<uintptr_t>(hwnd_val));
    if (!IsWindow(h)) {
        return false;
    }

    if (IsIconic(h)) {
        ShowWindow(h, SW_RESTORE);
    } else if (!IsWindowVisible(h)) {
        ShowWindow(h, SW_SHOW);
    }

    BringWindowToTop(h);
    if (SetForegroundWindow(h)) {
        return true;
    }

    // Fallback: attach to current foreground thread briefly so Windows allows raising.
    HWND fg = GetForegroundWindow();
    const DWORD cur_tid = GetCurrentThreadId();
    const DWORD fg_tid = fg ? GetWindowThreadProcessId(fg, nullptr) : 0;
    const DWORD target_tid = GetWindowThreadProcessId(h, nullptr);
    bool attached_fg = false;
    bool attached_target = false;
    if (fg_tid != 0 && fg_tid != cur_tid) {
        attached_fg = (AttachThreadInput(cur_tid, fg_tid, TRUE) != FALSE);
    }
    if (target_tid != 0 && target_tid != cur_tid && target_tid != fg_tid) {
        attached_target = (AttachThreadInput(cur_tid, target_tid, TRUE) != FALSE);
    }

    BringWindowToTop(h);
    const BOOL ok = SetForegroundWindow(h);
    SetFocus(h);

    if (attached_target) {
        AttachThreadInput(cur_tid, target_tid, FALSE);
    }
    if (attached_fg) {
        AttachThreadInput(cur_tid, fg_tid, FALSE);
    }

    return ok != FALSE || GetForegroundWindow() == h;
}

std::vector<IntRect> compute_unoccluded_mask_rects(
    const std::vector<WindowRect>& windows,
    const std::unordered_set<uint64_t>& excluded_hwnds) {
    if (windows.empty() || excluded_hwnds.empty()) {
        return {};
    }

    std::vector<const WindowRect*> ordered;
    ordered.reserve(windows.size());
    for (const auto& w : windows) {
        if (w.right > w.left && w.bottom > w.top) {
            ordered.push_back(&w);
        }
    }
    std::stable_sort(
        ordered.begin(),
        ordered.end(),
        [](const WindowRect* a, const WindowRect* b) { return a->z_order < b->z_order; });

    std::vector<std::pair<int, IntRect>> higher_occluders;
    std::vector<IntRect> result;

    for (const WindowRect* win : ordered) {
        IntRect win_rect{win->left, win->top, win->right, win->bottom};
        if (excluded_hwnds.count(win->hwnd) > 0) {
            std::vector<IntRect> pieces{win_rect};
            for (const auto& [occ_z, occ_rect] : higher_occluders) {
                if (occ_z >= win->z_order) {
                    continue;
                }
                std::vector<IntRect> next_pieces;
                for (const auto& piece : pieces) {
                    auto strips = subtract_rect(piece, occ_rect);
                    next_pieces.insert(next_pieces.end(), strips.begin(), strips.end());
                }
                pieces = std::move(next_pieces);
                if (pieces.empty()) {
                    break;
                }
            }
            result.insert(result.end(), pieces.begin(), pieces.end());
        } else {
            higher_occluders.emplace_back(win->z_order, win_rect);
        }
    }

    return result;
}

ScreenCapture::ScreenCapture(
    CoordinateMode mode,
    int max_long_edge,
    std::string image_format,
    int jpeg_quality,
    int monitor_index)
    : mode_(mode),
      max_long_edge_(max_long_edge),
      image_format_(to_upper_ascii(std::move(image_format))),
      jpeg_quality_(jpeg_quality),
      monitor_index_(monitor_index) {
    if (image_format_ == "JPG") {
        image_format_ = "JPEG";
    }
    if (image_format_ != "JPEG" && image_format_ != "PNG") {
        throw std::invalid_argument("Unsupported image_format: " + image_format_);
    }
    if (jpeg_quality_ < 1 || jpeg_quality_ > 100) {
        throw std::invalid_argument("jpeg_quality must be in 1..100");
    }
    if (max_long_edge_ <= 0) {
        throw std::invalid_argument("max_long_edge must be positive");
    }
    if (monitor_index_ < 0) {
        throw std::invalid_argument("monitor_index must be >= 0");
    }
    dpi_aware_ = enable_per_monitor_dpi_awareness();
}

ScreenCapture::~ScreenCapture() {
    std::lock_guard<std::mutex> lock(capture_mutex_);
    release_gdi_locked();
}

bool ScreenCapture::dpi_aware() const {
    return dpi_aware_;
}

void ScreenCapture::release_gdi_locked() noexcept {
    if (mem_dc_) {
        if (old_bitmap_) {
            SelectObject(static_cast<HDC>(mem_dc_), static_cast<HGDIOBJ>(old_bitmap_));
            old_bitmap_ = nullptr;
        }
        DeleteDC(static_cast<HDC>(mem_dc_));
        mem_dc_ = nullptr;
    }
    if (dib_bitmap_) {
        DeleteObject(static_cast<HBITMAP>(dib_bitmap_));
        dib_bitmap_ = nullptr;
    }
    dib_bits_ = nullptr;
    cached_width_ = 0;
    cached_height_ = 0;
}

void ScreenCapture::ensure_dib_locked(void* screen_dc_raw, int width, int height) {
    if (mem_dc_ && dib_bitmap_ && dib_bits_ && cached_width_ == width &&
        cached_height_ == height) {
        return;
    }

    release_gdi_locked();

    HDC screen_dc = static_cast<HDC>(screen_dc_raw);
    HDC mem_dc = CreateCompatibleDC(screen_dc);
    if (!mem_dc) {
        throw std::runtime_error("CreateCompatibleDC failed");
    }

    BITMAPINFO bmi{};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = width;
    bmi.bmiHeader.biHeight = -height;  // top-down 32bpp BGRA
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;

    void* bits = nullptr;
    HBITMAP dib = CreateDIBSection(screen_dc, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
    if (!dib || !bits) {
        if (dib) {
            DeleteObject(dib);
        }
        DeleteDC(mem_dc);
        throw std::runtime_error("CreateDIBSection failed");
    }

    HGDIOBJ old_obj = SelectObject(mem_dc, dib);
    if (!old_obj || old_obj == HGDI_ERROR) {
        DeleteObject(dib);
        DeleteDC(mem_dc);
        throw std::runtime_error("SelectObject failed for DIBSection");
    }

    mem_dc_ = mem_dc;
    dib_bitmap_ = dib;
    old_bitmap_ = old_obj;
    dib_bits_ = static_cast<uint32_t*>(bits);
    cached_width_ = width;
    cached_height_ = height;
}

DisplayGeometry ScreenCapture::get_geometry(int monitor_index) {
    const int idx = (monitor_index < 0) ? monitor_index_ : monitor_index;
    auto monitors = enumerate_monitors();
    if (idx < 0 || static_cast<size_t>(idx) >= monitors.size()) {
        throw std::out_of_range(
            "monitor_index " + std::to_string(idx) + " out of range (0.." +
            std::to_string(monitors.size() - 1) + ")");
    }
    const auto& mon = monitors[static_cast<size_t>(idx)];
    double display_dpi_scale = detect_display_dpi_scale(mon.left, mon.top, idx);

    DisplayGeometry geom;
    geom.origin_x = mon.left;
    geom.origin_y = mon.top;
    geom.capture_width = mon.width;
    geom.capture_height = mon.height;
    geom.dpi_scale = 1.0;
    geom.display_dpi_scale = display_dpi_scale;
    return geom;
}

DisplayGeometry ScreenCapture::grab_native_locked(int monitor_index) {
    DisplayGeometry geom = get_geometry(monitor_index);
    HDC screen_dc = GetDC(nullptr);
    if (!screen_dc) {
        throw std::runtime_error("GetDC(nullptr) failed");
    }

    struct DcGuard {
        HDC dc;
        ~DcGuard() {
            if (dc) {
                ReleaseDC(nullptr, dc);
            }
        }
    } guard{screen_dc};

    ensure_dib_locked(screen_dc, geom.capture_width, geom.capture_height);

    if (!BitBlt(
            static_cast<HDC>(mem_dc_),
            0,
            0,
            geom.capture_width,
            geom.capture_height,
            screen_dc,
            geom.origin_x,
            geom.origin_y,
            SRCCOPY)) {
        throw std::runtime_error("BitBlt failed during screen capture");
    }
    GdiFlush();
    return geom;
}

int ScreenCapture::mask_excluded_locked(
    const CoordinateMapper& mapper,
    const std::unordered_set<uint64_t>& excluded_hwnds,
    const std::vector<WindowRect>* windows) {
    if (excluded_hwnds.empty()) {
        return 0;
    }

    std::vector<WindowRect> owned_windows;
    const std::vector<WindowRect>* win_list = windows;
    if (!win_list) {
        owned_windows = list_visible_windows();
        win_list = &owned_windows;
    }
    if (win_list->empty()) {
        return 0;
    }

    int excluded_count = 0;
    for (const auto& w : *win_list) {
        if (excluded_hwnds.count(w.hwnd) > 0 &&
            mapper.screen_rect_to_capture_rect(w.left, w.top, w.right, w.bottom).has_value()) {
            ++excluded_count;
        }
    }

    auto mask_rects = compute_unoccluded_mask_rects(*win_list, excluded_hwnds);
    if (mask_rects.empty()) {
        return excluded_count;
    }

    const int width = mapper.geometry().capture_width;
    const int height = mapper.geometry().capture_height;
    for (const auto& screen_rect : mask_rects) {
        auto crect = mapper.screen_rect_to_capture_rect(
            screen_rect.left, screen_rect.top, screen_rect.right, screen_rect.bottom);
        if (!crect.has_value()) {
            continue;
        }
        const int cl = std::clamp(std::get<0>(*crect), 0, width);
        const int ct = std::clamp(std::get<1>(*crect), 0, height);
        const int cr = std::clamp(std::get<2>(*crect), 0, width);
        const int cb = std::clamp(std::get<3>(*crect), 0, height);
        const int span = cr - cl;
        if (span <= 0 || cb <= ct) {
            continue;
        }
        for (int y = ct; y < cb; ++y) {
            uint32_t* row = dib_bits_ + static_cast<size_t>(y) * static_cast<size_t>(width) + cl;
            std::fill_n(row, span, kMaskColorBgra);
        }
    }

    return excluded_count;
}

std::pair<std::vector<uint8_t>, std::string> ScreenCapture::encode_wic_locked(
    int src_width,
    int src_height,
    int crop_left,
    int crop_top,
    int crop_width,
    int crop_height,
    int target_width,
    int target_height) const {
    ensure_com_initialized();

    ComPtr<IWICImagingFactory> factory;
    HRESULT hr = CoCreateInstance(
        CLSID_WICImagingFactory,
        nullptr,
        CLSCTX_INPROC_SERVER,
        IID_PPV_ARGS(factory.put()));
    if (FAILED(hr)) {
        throw std::runtime_error("Failed to create IWICImagingFactory");
    }

    const UINT stride = static_cast<UINT>(src_width) * 4u;
    const UINT buf_size = stride * static_cast<UINT>(src_height);

    ComPtr<IWICBitmap> wic_bitmap;
    hr = factory->CreateBitmapFromMemory(
        static_cast<UINT>(src_width),
        static_cast<UINT>(src_height),
        GUID_WICPixelFormat32bppBGR,
        stride,
        buf_size,
        reinterpret_cast<BYTE*>(dib_bits_),
        wic_bitmap.put());
    if (FAILED(hr)) {
        throw std::runtime_error("WIC CreateBitmapFromMemory failed");
    }

    IWICBitmapSource* current_source = wic_bitmap.get();

    ComPtr<IWICBitmapClipper> clipper;
    if (crop_left != 0 || crop_top != 0 || crop_width != src_width || crop_height != src_height) {
        hr = factory->CreateBitmapClipper(clipper.put());
        if (FAILED(hr)) {
            throw std::runtime_error("WIC CreateBitmapClipper failed");
        }
        WICRect clip_rect{crop_left, crop_top, crop_width, crop_height};
        hr = clipper->Initialize(current_source, &clip_rect);
        if (FAILED(hr)) {
            throw std::runtime_error("WIC IWICBitmapClipper::Initialize failed");
        }
        current_source = clipper.get();
    }

    ComPtr<IWICBitmapScaler> scaler;
    if (target_width != crop_width || target_height != crop_height) {
        hr = factory->CreateBitmapScaler(scaler.put());
        if (FAILED(hr)) {
            throw std::runtime_error("WIC CreateBitmapScaler failed");
        }
        hr = scaler->Initialize(
            current_source,
            static_cast<UINT>(target_width),
            static_cast<UINT>(target_height),
            WICBitmapInterpolationModeLinear);
        if (FAILED(hr)) {
            throw std::runtime_error("WIC IWICBitmapScaler::Initialize failed");
        }
        current_source = scaler.get();
    }

    // Always convert to 24bppBGR: mandatory for GUID_ContainerFormatJpeg and
    // guarantees opaque 24-bit RGB output for PNG as well.
    ComPtr<IWICFormatConverter> converter;
    hr = factory->CreateFormatConverter(converter.put());
    if (FAILED(hr)) {
        throw std::runtime_error("WIC CreateFormatConverter failed");
    }
    hr = converter->Initialize(
        current_source,
        GUID_WICPixelFormat24bppBGR,
        WICBitmapDitherTypeNone,
        nullptr,
        0.0,
        WICBitmapPaletteTypeCustom);
    if (FAILED(hr)) {
        throw std::runtime_error("WIC IWICFormatConverter::Initialize failed");
    }

    ComPtr<IStream> mem_stream;
    hr = CreateStreamOnHGlobal(nullptr, TRUE, mem_stream.put());
    if (FAILED(hr)) {
        throw std::runtime_error("CreateStreamOnHGlobal failed");
    }

    const bool is_jpeg = (image_format_ == "JPEG");
    ComPtr<IWICBitmapEncoder> encoder;
    hr = factory->CreateEncoder(
        is_jpeg ? GUID_ContainerFormatJpeg : GUID_ContainerFormatPng,
        nullptr,
        encoder.put());
    if (FAILED(hr)) {
        throw std::runtime_error("WIC CreateEncoder failed");
    }

    hr = encoder->Initialize(mem_stream.get(), WICBitmapEncoderNoCache);
    if (FAILED(hr)) {
        throw std::runtime_error("WIC IWICBitmapEncoder::Initialize failed");
    }

    ComPtr<IWICBitmapFrameEncode> frame;
    ComPtr<IPropertyBag2> prop_bag;
    hr = encoder->CreateNewFrame(frame.put(), prop_bag.put());
    if (FAILED(hr)) {
        throw std::runtime_error("WIC CreateNewFrame failed");
    }

    if (is_jpeg && prop_bag) {
        PROPBAG2 option{};
        option.pstrName = const_cast<LPOLESTR>(L"ImageQuality");
        VARIANT var_value;
        VariantInit(&var_value);
        var_value.vt = VT_R4;
        var_value.fltVal = static_cast<float>(jpeg_quality_) / 100.0f;
        hr = prop_bag->Write(1, &option, &var_value);
        if (FAILED(hr)) {
            throw std::runtime_error("WIC JPEG ImageQuality property write failed");
        }
    }

    hr = frame->Initialize(prop_bag.get());
    if (FAILED(hr)) {
        throw std::runtime_error("WIC IWICBitmapFrameEncode::Initialize failed");
    }

    hr = frame->SetSize(static_cast<UINT>(target_width), static_cast<UINT>(target_height));
    if (FAILED(hr)) {
        throw std::runtime_error("WIC SetSize failed");
    }

    WICPixelFormatGUID pixel_format = GUID_WICPixelFormat24bppBGR;
    hr = frame->SetPixelFormat(&pixel_format);
    if (FAILED(hr)) {
        throw std::runtime_error("WIC SetPixelFormat failed");
    }

    hr = frame->WriteSource(converter.get(), nullptr);
    if (FAILED(hr)) {
        throw std::runtime_error("WIC WriteSource failed");
    }

    hr = frame->Commit();
    if (FAILED(hr)) {
        throw std::runtime_error("WIC frame Commit failed");
    }

    hr = encoder->Commit();
    if (FAILED(hr)) {
        throw std::runtime_error("WIC encoder Commit failed");
    }

    STATSTG stat{};
    hr = mem_stream->Stat(&stat, STATFLAG_NONAME);
    if (FAILED(hr)) {
        throw std::runtime_error("IStream::Stat failed");
    }
    const size_t byte_len = static_cast<size_t>(stat.cbSize.QuadPart);

    HGLOBAL hglobal = nullptr;
    hr = GetHGlobalFromStream(mem_stream.get(), &hglobal);
    if (FAILED(hr) || !hglobal) {
        throw std::runtime_error("GetHGlobalFromStream failed");
    }

    std::vector<uint8_t> bytes(byte_len);
    if (byte_len > 0) {
        void* locked = GlobalLock(hglobal);
        if (!locked) {
            throw std::runtime_error("GlobalLock failed");
        }
        std::memcpy(bytes.data(), locked, byte_len);
        GlobalUnlock(hglobal);
    }

    return {std::move(bytes), is_jpeg ? "image/jpeg" : "image/png"};
}

CaptureResult ScreenCapture::capture(
    const std::unordered_set<uint64_t>& excluded_hwnds,
    const std::vector<WindowRect>* windows,
    int monitor_index) {
    const int idx = (monitor_index < 0) ? monitor_index_ : monitor_index;
    std::lock_guard<std::mutex> lock(capture_mutex_);

    DisplayGeometry geom = grab_native_locked(idx);
    CoordinateMapper mapper(geom, mode_, max_long_edge_);

    int excluded_count = mask_excluded_locked(mapper, excluded_hwnds, windows);

    auto [image_bytes, mime_type] = encode_wic_locked(
        geom.capture_width,
        geom.capture_height,
        0,
        0,
        geom.capture_width,
        geom.capture_height,
        mapper.model_width(),
        mapper.model_height());

    JsonValue meta = mapper.metadata();
    meta.set("image_format", image_format_);
    meta.set("excluded_window_count", excluded_count);

    return CaptureResult{
        std::move(image_bytes),
        std::move(mime_type),
        std::move(meta),
        std::move(mapper),
        excluded_count,
    };
}

CaptureResult ScreenCapture::zoom(
    double x1,
    double y1,
    double x2,
    double y2,
    const std::unordered_set<uint64_t>& excluded_hwnds,
    const std::vector<WindowRect>* windows,
    int monitor_index) {
    const int idx = (monitor_index < 0) ? monitor_index_ : monitor_index;
    std::lock_guard<std::mutex> lock(capture_mutex_);

    DisplayGeometry geom = grab_native_locked(idx);
    CoordinateMapper mapper(geom, mode_, max_long_edge_);

    int excluded_count = mask_excluded_locked(mapper, excluded_hwnds, windows);

    auto crop_box = mapper.model_box_to_capture_box(x1, y1, x2, y2);
    const int crop_left = std::get<0>(crop_box);
    const int crop_top = std::get<1>(crop_box);
    const int crop_right = std::get<2>(crop_box);
    const int crop_bottom = std::get<3>(crop_box);
    const int crop_width = crop_right - crop_left;
    const int crop_height = crop_bottom - crop_top;

    auto [target_width, target_height] = mapper.zoom_dimensions(crop_width, crop_height);

    auto [image_bytes, mime_type] = encode_wic_locked(
        geom.capture_width,
        geom.capture_height,
        crop_left,
        crop_top,
        crop_width,
        crop_height,
        target_width,
        target_height);

    JsonValue meta = mapper.zoom_metadata(
        crop_box,
        target_width,
        target_height,
        std::array<double, 4>{x1, y1, x2, y2});
    meta.set("image_format", image_format_);
    meta.set("excluded_window_count", excluded_count);

    return CaptureResult{
        std::move(image_bytes),
        std::move(mime_type),
        std::move(meta),
        std::move(mapper),
        excluded_count,
    };
}

}  // namespace agy
