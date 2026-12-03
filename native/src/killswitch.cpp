#include "killswitch.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <utility>

namespace agy {

namespace {

std::atomic<KillSwitch*> g_active_killswitch{nullptr};

std::string to_lower_trim(std::string_view sv) {
    size_t start = 0;
    while (start < sv.size() && std::isspace(static_cast<unsigned char>(sv[start]))) {
        ++start;
    }
    size_t end = sv.size();
    while (end > start && std::isspace(static_cast<unsigned char>(sv[end - 1]))) {
        --end;
    }
    std::string out;
    out.reserve(end - start);
    for (size_t i = start; i < end; ++i) {
        out.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(sv[i]))));
    }
    return out;
}

bool is_vk_down_async(int vk) noexcept {
    return (GetAsyncKeyState(vk) & 0x8000) != 0;
}

LRESULT CALLBACK low_level_keyboard_proc(int nCode, WPARAM wParam, LPARAM lParam) {
    if (nCode == HC_ACTION && (wParam == WM_KEYDOWN || wParam == WM_SYSKEYDOWN)) {
        const auto* kbd = reinterpret_cast<const KBDLLHOOKSTRUCT*>(lParam);
        if (kbd != nullptr) {
            KillSwitch* ks = g_active_killswitch.load(std::memory_order_acquire);
            if (ks != nullptr) {
                ks->handle_vk_down(static_cast<uint32_t>(kbd->vkCode));
            }
        }
    }
    // Observe-only: ALWAYS pass through to the next hook.
    return CallNextHookEx(nullptr, nCode, wParam, lParam);
}

} // namespace

// ============================================================================
// AbortState
// ============================================================================

std::string AbortState::reason() const {
    std::lock_guard<std::mutex> lk(mu_);
    return reason_;
}

std::string AbortState::triggered_at() const {
    std::lock_guard<std::mutex> lk(mu_);
    return triggered_at_;
}

void AbortState::trigger(std::string_view reason) {
    std::vector<std::function<void()>> callbacks;
    {
        std::lock_guard<std::mutex> lk(mu_);
        if (aborted_.load(std::memory_order_relaxed)) {
            return;
        }
        reason_ = std::string(reason);
        triggered_at_ = utc_iso8601_now();
        aborted_.store(true, std::memory_order_release);
        callbacks = release_callbacks_;
    }

    cv_.notify_all();

    for (auto& cb : callbacks) {
        if (!cb) {
            continue;
        }
        try {
            cb();
        } catch (...) {
            // Best-effort release: never let a callback prevent other callbacks.
        }
    }
}

bool AbortState::wait_abortable(double seconds) {
    if (aborted_.load(std::memory_order_acquire)) {
        return true;
    }
    if (seconds <= 0.0) {
        return aborted_.load(std::memory_order_acquire);
    }

    auto duration = std::chrono::duration_cast<std::chrono::steady_clock::duration>(
        std::chrono::duration<double>(seconds));
    std::unique_lock<std::mutex> lk(mu_);
    return cv_.wait_for(lk, duration, [this]() {
        return aborted_.load(std::memory_order_acquire);
    });
}

void AbortState::register_release_callback(std::function<void()> cb) {
    if (!cb) {
        return;
    }
    std::lock_guard<std::mutex> lk(mu_);
    release_callbacks_.push_back(std::move(cb));
}

JsonValue AbortState::aborted_result() const {
    std::string r;
    std::string ts;
    {
        std::lock_guard<std::mutex> lk(mu_);
        r = reason_;
        ts = triggered_at_;
    }
    JsonValue obj = JsonValue::make_object();
    obj.set("status", "aborted_by_user");
    obj.set("reason", std::move(r));
    obj.set("triggered_at", std::move(ts));
    obj.set("error", "Session aborted by user kill switch. Restart the MCP server to resume.");
    return obj;
}

// ============================================================================
// Hardware input release helper
// ============================================================================

void release_depressed_hardware_inputs() {
    std::vector<INPUT> inputs;
    inputs.reserve(12);

    struct MouseCheck {
        int vk;
        DWORD up_flag;
    };
    constexpr MouseCheck kMouseButtons[] = {
        {VK_LBUTTON, MOUSEEVENTF_LEFTUP},
        {VK_RBUTTON, MOUSEEVENTF_RIGHTUP},
        {VK_MBUTTON, MOUSEEVENTF_MIDDLEUP},
    };
    for (const auto& mb : kMouseButtons) {
        if (is_vk_down_async(mb.vk)) {
            INPUT in{};
            in.type = INPUT_MOUSE;
            in.mi.dwFlags = mb.up_flag;
            inputs.push_back(in);
        }
    }

    struct ModCheck {
        int vk;
        DWORD extra_flags;
    };
    constexpr ModCheck kModifiers[] = {
        {VK_CONTROL, 0},
        {VK_LCONTROL, 0},
        {VK_RCONTROL, KEYEVENTF_EXTENDEDKEY},
        {VK_SHIFT, 0},
        {VK_LSHIFT, 0},
        {VK_RSHIFT, 0},
        {VK_MENU, 0},
        {VK_LMENU, 0},
        {VK_RMENU, KEYEVENTF_EXTENDEDKEY},
        {VK_LWIN, KEYEVENTF_EXTENDEDKEY},
        {VK_RWIN, KEYEVENTF_EXTENDEDKEY},
    };
    for (const auto& mod : kModifiers) {
        if (is_vk_down_async(mod.vk)) {
            INPUT in{};
            in.type = INPUT_KEYBOARD;
            in.ki.wVk = static_cast<WORD>(mod.vk);
            in.ki.wScan = static_cast<WORD>(MapVirtualKeyW(static_cast<UINT>(mod.vk), MAPVK_VK_TO_VSC));
            in.ki.dwFlags = KEYEVENTF_KEYUP | mod.extra_flags;
            inputs.push_back(in);
        }
    }

    if (!inputs.empty()) {
        SendInput(static_cast<UINT>(inputs.size()), inputs.data(), sizeof(INPUT));
    }
}

// ============================================================================
// KillSwitch
// ============================================================================

KillSwitch::ParsedHotkey KillSwitch::parse_hotkey(std::string_view combo) {
    ParsedHotkey spec;
    if (combo.empty()) {
        return spec;
    }

    size_t pos = 0;
    while (pos <= combo.size()) {
        size_t next = combo.find('+', pos);
        std::string_view raw = (next == std::string_view::npos)
            ? combo.substr(pos)
            : combo.substr(pos, next - pos);
        std::string tok = to_lower_trim(raw);
        if (!tok.empty()) {
            if (tok == "ctrl" || tok == "control" || tok == "lctrl" || tok == "rctrl") {
                spec.require_ctrl = true;
            } else if (tok == "shift" || tok == "lshift" || tok == "rshift") {
                spec.require_shift = true;
            } else if (tok == "alt" || tok == "option" || tok == "lalt" || tok == "ralt") {
                spec.require_alt = true;
            } else if (tok == "win" || tok == "cmd" || tok == "super" || tok == "meta" ||
                       tok == "lwin" || tok == "rwin") {
                spec.require_win = true;
            } else if (tok == "esc" || tok == "escape") {
                spec.main_vk = VK_ESCAPE;
            } else if (tok == "pause") {
                spec.main_vk = VK_PAUSE;
            } else if (tok.size() == 1 && tok[0] >= 'a' && tok[0] <= 'z') {
                spec.main_vk = static_cast<uint32_t>('A' + (tok[0] - 'a'));
            } else if (tok.size() == 1 && tok[0] >= '0' && tok[0] <= '9') {
                spec.main_vk = static_cast<uint32_t>(tok[0]);
            } else if (tok.size() >= 2 && tok[0] == 'f') {
                try {
                    int n = std::stoi(tok.substr(1));
                    if (n >= 1 && n <= 24) {
                        spec.main_vk = static_cast<uint32_t>(VK_F1 + (n - 1));
                    }
                } catch (...) {
                }
            }
        }
        if (next == std::string_view::npos) {
            break;
        }
        pos = next + 1;
    }

    spec.valid = (spec.main_vk != 0);
    return spec;
}

KillSwitch::KillSwitch(AbortState& abort_state,
                       std::string primary_key,
                       std::string secondary_combo,
                       bool release_hardware_inputs)
    : abort_state_(abort_state),
      primary_key_(std::move(primary_key)),
      secondary_combo_(std::move(secondary_combo)),
      primary_hotkey_(parse_hotkey(primary_key_)),
      secondary_hotkey_(parse_hotkey(secondary_combo_)),
      release_hardware_inputs_(release_hardware_inputs) {
    if (release_hardware_inputs_) {
        // Capture nothing by pointer to avoid lifetime issues if KillSwitch is
        // destroyed before AbortState.
        abort_state_.register_release_callback([]() {
            release_depressed_hardware_inputs();
        });
    }
}

KillSwitch::~KillSwitch() {
    stop();
}

bool KillSwitch::handle_vk_down(uint32_t vk_code) {
    auto matches = [](const ParsedHotkey& hk, uint32_t vk) -> bool {
        if (!hk.valid || hk.main_vk != vk) {
            return false;
        }
        if (hk.require_ctrl && !is_vk_down_async(VK_CONTROL)) {
            return false;
        }
        if (hk.require_shift && !is_vk_down_async(VK_SHIFT)) {
            return false;
        }
        if (hk.require_alt && !is_vk_down_async(VK_MENU)) {
            return false;
        }
        if (hk.require_win && !is_vk_down_async(VK_LWIN) && !is_vk_down_async(VK_RWIN)) {
            return false;
        }
        return true;
    };

    if (matches(primary_hotkey_, vk_code)) {
        abort_state_.trigger("kill_switch:" + primary_key_);
        return true;
    }
    if (matches(secondary_hotkey_, vk_code)) {
        abort_state_.trigger("kill_switch:" + secondary_combo_);
        return true;
    }
    return false;
}

void KillSwitch::start() {
    std::unique_lock<std::mutex> lk(mu_);
    if (running_) {
        return;
    }
    running_ = true;
    ready_ = false;
    thread_id_ = 0;

    thread_ = std::thread(&KillSwitch::thread_main, this);
    ready_cv_.wait(lk, [this]() { return ready_; });
}

void KillSwitch::stop() {
    uint32_t tid = 0;
    std::thread to_join;
    {
        std::lock_guard<std::mutex> lk(mu_);
        if (!running_) {
            return;
        }
        running_ = false;
        tid = thread_id_;
        to_join = std::move(thread_);
    }

    if (tid != 0) {
        PostThreadMessageW(static_cast<DWORD>(tid), WM_QUIT, 0, 0);
    }
    if (to_join.joinable()) {
        to_join.join();
    }
}

void KillSwitch::thread_main() {
    // Ensure this thread has a Win32 message queue before signaling ready.
    MSG msg{};
    PeekMessageW(&msg, nullptr, WM_USER, WM_USER, PM_NOREMOVE);

    g_active_killswitch.store(this, std::memory_order_release);

    HHOOK hook = SetWindowsHookExW(
        WH_KEYBOARD_LL,
        low_level_keyboard_proc,
        GetModuleHandleW(nullptr),
        0);

    // Register fallback global hotkey (default: Ctrl+Shift+Q).
    UINT hk_mods = MOD_NOREPEAT;
    UINT hk_vk = 'Q';
    if (secondary_hotkey_.valid) {
        if (secondary_hotkey_.require_ctrl) hk_mods |= MOD_CONTROL;
        if (secondary_hotkey_.require_shift) hk_mods |= MOD_SHIFT;
        if (secondary_hotkey_.require_alt) hk_mods |= MOD_ALT;
        if (secondary_hotkey_.require_win) hk_mods |= MOD_WIN;
        hk_vk = static_cast<UINT>(secondary_hotkey_.main_vk);
    } else {
        hk_mods |= MOD_CONTROL | MOD_SHIFT;
    }
    BOOL hotkey_registered = RegisterHotKey(nullptr, 1, hk_mods, hk_vk);

    {
        std::lock_guard<std::mutex> lk(mu_);
        thread_id_ = static_cast<uint32_t>(GetCurrentThreadId());
        ready_ = true;
    }
    ready_cv_.notify_all();

    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (msg.message == WM_HOTKEY && msg.wParam == 1) {
            abort_state_.trigger("kill_switch:" + secondary_combo_);
        }
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    if (hotkey_registered) {
        UnregisterHotKey(nullptr, 1);
    }
    if (hook != nullptr) {
        UnhookWindowsHookEx(hook);
    }

    KillSwitch* expected = this;
    g_active_killswitch.compare_exchange_strong(expected, nullptr, std::memory_order_acq_rel);
}

} // namespace agy
