#pragma once

#include "config.hpp"
#include "json.hpp"
#include "killswitch.hpp"

#include <chrono>
#include <cstdint>
#include <deque>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace agy {

struct KeyComboSpec {
    std::vector<uint16_t> modifiers_vk;
    uint16_t main_vk = 0;
    std::string normalized;
};

// Parses key combo strings like "ctrl+shift+s", "win+r", "alt+f4", "enter".
// Throws std::invalid_argument on empty or invalid combo syntax / unknown tokens.
KeyComboSpec parse_key_combo(std::string_view combo);

struct StrokeSpec {
    std::vector<std::pair<double, double>> pre_clicks;
    std::vector<std::pair<double, double>> points;
    bool smooth = true;
    bool closed = false;
    std::string button = "left";
    double step_px = 4.0;
};

struct InterpolatedStroke {
    std::vector<std::pair<int, int>> pre_clicks_screen;
    std::vector<std::pair<int, int>> screen_points;
    std::string button = "left";
};

// Deduplicates consecutive points closer than 0.5 px, then interpolates via
// centripetal Catmull-Rom spline (alpha=0.5) when smooth && size >= 3, or
// linear interpolation otherwise. Single-point strokes return {round(pt)}.
std::vector<std::pair<int, int>> interpolate_stroke_points(
    const std::vector<std::pair<double, double>>& screen_pts,
    bool smooth,
    bool closed,
    double step_px = 4.0);

// High-resolution sub-millisecond sleeper backed by Win32
// CreateWaitableTimerExW(..., CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, ...).
class HighResSleeper {
public:
    HighResSleeper();
    ~HighResSleeper();

    HighResSleeper(const HighResSleeper&) = delete;
    HighResSleeper& operator=(const HighResSleeper&) = delete;

    void sleep_ms(double ms);

private:
    void* timer_handle_ = nullptr;
};

// Thread-safe sliding 60-second action rate limiter.
class RateLimiter {
public:
    explicit RateLimiter(int max_actions_per_minute = 90);

    int max_actions_per_minute() const noexcept { return max_actions_per_minute_; }

    // Returns true if allowed (and records timestamp), false if limit reached.
    bool try_acquire(std::string* error_out = nullptr);

private:
    int max_actions_per_minute_;
    std::mutex mu_;
    std::deque<std::chrono::steady_clock::time_point> timestamps_;
};

// UIPI elevation / integrity-level checks against current process token.
bool is_target_window_uipi_blocked(int screen_x, int screen_y);
bool is_foreground_window_uipi_blocked();

struct InputActionResult {
    std::string status;
    std::string action;
    JsonValue details = JsonValue::make_object();
    std::string error;
    bool is_error = false;
};

class IInputDriver {
public:
    virtual ~IInputDriver() = default;

    virtual InputActionResult click(int sx, int sy,
                                    std::string_view button = "left",
                                    bool double_click = false) = 0;
    virtual InputActionResult mouse_move(int sx, int sy) = 0;
    virtual InputActionResult drag(int sx1, int sy1, int sx2, int sy2,
                                   std::string_view button = "left",
                                   std::optional<double> duration = std::nullopt,
                                   std::optional<int> steps = std::nullopt) = 0;
    virtual InputActionResult scroll(int sx, int sy, int dx, int dy) = 0;
    virtual InputActionResult type_text(std::string_view utf8_text) = 0;
    virtual InputActionResult key_combo(std::string_view combo) = 0;
    virtual std::pair<int, int> cursor_position() = 0;
    virtual InputActionResult draw_strokes(const std::vector<InterpolatedStroke>& strokes,
                                           double point_delay_ms = 1.5,
                                           double stroke_delay_ms = 6.0) = 0;
};

class DryRunInputDriver : public IInputDriver {
public:
    DryRunInputDriver(const AppConfig& cfg, AbortState& abort_state);

    InputActionResult click(int sx, int sy,
                            std::string_view button = "left",
                            bool double_click = false) override;
    InputActionResult mouse_move(int sx, int sy) override;
    InputActionResult drag(int sx1, int sy1, int sx2, int sy2,
                           std::string_view button = "left",
                           std::optional<double> duration = std::nullopt,
                           std::optional<int> steps = std::nullopt) override;
    InputActionResult scroll(int sx, int sy, int dx, int dy) override;
    InputActionResult type_text(std::string_view utf8_text) override;
    InputActionResult key_combo(std::string_view combo) override;
    std::pair<int, int> cursor_position() override;
    InputActionResult draw_strokes(const std::vector<InterpolatedStroke>& strokes,
                                   double point_delay_ms = 1.5,
                                   double stroke_delay_ms = 6.0) override;

    const std::vector<std::string>& action_log() const noexcept { return action_log_; }

private:
    InputActionResult make_aborted(std::string_view action) const;
    std::optional<InputActionResult> check_gates(std::string_view action);
    void record_log(std::string entry);

    AbortState& abort_state_;
    RateLimiter rate_limiter_;
    double drag_duration_ = 0.25;
    int drag_steps_ = 20;
    int type_chunk_size_ = 8;

    mutable std::mutex mu_;
    std::pair<int, int> last_pos_{0, 0};
    std::vector<std::string> action_log_;
};

class WindowsInputDriver : public IInputDriver {
public:
    WindowsInputDriver(const AppConfig& cfg, AbortState& abort_state);

    InputActionResult click(int sx, int sy,
                            std::string_view button = "left",
                            bool double_click = false) override;
    InputActionResult mouse_move(int sx, int sy) override;
    InputActionResult drag(int sx1, int sy1, int sx2, int sy2,
                           std::string_view button = "left",
                           std::optional<double> duration = std::nullopt,
                           std::optional<int> steps = std::nullopt) override;
    InputActionResult scroll(int sx, int sy, int dx, int dy) override;
    InputActionResult type_text(std::string_view utf8_text) override;
    InputActionResult key_combo(std::string_view combo) override;
    std::pair<int, int> cursor_position() override;
    InputActionResult draw_strokes(const std::vector<InterpolatedStroke>& strokes,
                                   double point_delay_ms = 1.5,
                                   double stroke_delay_ms = 6.0) override;

private:
    InputActionResult make_aborted(std::string_view action) const;
    InputActionResult make_uipi_blocked(std::string_view action) const;
    std::optional<InputActionResult> check_gates(std::string_view action);

    AbortState& abort_state_;
    RateLimiter rate_limiter_;
    double drag_duration_ = 0.25;
    int drag_steps_ = 20;
    int type_chunk_size_ = 8;
    double type_chunk_delay_ = 0.015;
};

std::unique_ptr<IInputDriver> create_input_driver(const AppConfig& cfg, AbortState& abort_state);

} // namespace agy
