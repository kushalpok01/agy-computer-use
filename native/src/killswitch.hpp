#pragma once

#include "config.hpp"
#include "json.hpp"

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

namespace agy {

class AbortState {
public:
    AbortState() = default;
    AbortState(const AbortState&) = delete;
    AbortState& operator=(const AbortState&) = delete;

    bool is_aborted() const noexcept {
        return aborted_.load(std::memory_order_acquire);
    }

    std::string reason() const;
    std::string triggered_at() const;

    // Idempotent first-trigger wins: records reason & timestamp, notifies all
    // waiters immediately, and invokes registered release callbacks once outside lock.
    void trigger(std::string_view reason);

    // Sleeps up to `seconds`, waking immediately if aborted.
    // Returns true if aborted during (or before) wait, false if timeout elapsed cleanly.
    bool wait_abortable(double seconds);

    void register_release_callback(std::function<void()> cb);

    JsonValue aborted_result() const;

private:
    std::atomic<bool> aborted_{false};
    mutable std::mutex mu_;
    std::condition_variable cv_;
    std::string reason_;
    std::string triggered_at_;
    std::vector<std::function<void()>> release_callbacks_;
};

// Sends Win32 SendInput UP events for any currently depressed mouse buttons
// (VK_LBUTTON, VK_RBUTTON, VK_MBUTTON) and modifiers (VK_CONTROL, VK_SHIFT,
// VK_MENU, VK_LWIN, plus L/R variants).
void release_depressed_hardware_inputs();

class KillSwitch {
public:
    KillSwitch(AbortState& abort_state,
               std::string primary_key = "esc",
               std::string secondary_combo = "ctrl+shift+q",
               bool release_hardware_inputs = false);
    ~KillSwitch();

    KillSwitch(const KillSwitch&) = delete;
    KillSwitch& operator=(const KillSwitch&) = delete;

    void start();
    void stop();

    // Exposed for low-level hook callback dispatch.
    bool handle_vk_down(uint32_t vk_code);

private:
    struct ParsedHotkey {
        bool require_ctrl = false;
        bool require_shift = false;
        bool require_alt = false;
        bool require_win = false;
        uint32_t main_vk = 0;
        bool valid = false;
    };

    static ParsedHotkey parse_hotkey(std::string_view combo);
    void thread_main();

    AbortState& abort_state_;
    std::string primary_key_;
    std::string secondary_combo_;
    ParsedHotkey primary_hotkey_;
    ParsedHotkey secondary_hotkey_;
    bool release_hardware_inputs_ = false;

    std::mutex mu_;
    std::condition_variable ready_cv_;
    bool running_ = false;
    bool ready_ = false;
    uint32_t thread_id_ = 0;
    std::thread thread_;
};

} // namespace agy
