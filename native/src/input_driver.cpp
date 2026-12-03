#include "input_driver.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <Windows.h>

#include <algorithm>
#include <cctype>
#include <cmath>
#include <sstream>
#include <stdexcept>
#include <thread>
#include <unordered_map>
#include <unordered_set>

namespace agy {

namespace {

constexpr const char* kUipiErrorMessage =
    "Target window is elevated; this server is not. Input was not delivered.";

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

bool is_extended_vk(uint16_t vk) noexcept {
    switch (vk) {
        case VK_LWIN:
        case VK_RWIN:
        case VK_INSERT:
        case VK_DELETE:
        case VK_HOME:
        case VK_END:
        case VK_PRIOR:
        case VK_NEXT:
        case VK_LEFT:
        case VK_UP:
        case VK_RIGHT:
        case VK_DOWN:
            return true;
        default:
            return false;
    }
}

struct MouseButtonFlags {
    DWORD down = 0;
    DWORD up = 0;
    std::string canonical;
};

bool resolve_mouse_button(std::string_view button, MouseButtonFlags& out) {
    std::string b = to_lower_trim(button);
    if (b == "left") {
        out = {MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, "left"};
        return true;
    }
    if (b == "right") {
        out = {MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, "right"};
        return true;
    }
    if (b == "middle") {
        out = {MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, "middle"};
        return true;
    }
    return false;
}

std::pair<LONG, LONG> encode_virtual_desktop_coords(int sx, int sy) {
    int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
    int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
    int vw = std::max(1, GetSystemMetrics(SM_CXVIRTUALSCREEN));
    int vh = std::max(1, GetSystemMetrics(SM_CYVIRTUALSCREEN));

    int clamped_x = std::clamp(sx, vx, vx + vw - 1);
    int clamped_y = std::clamp(sy, vy, vy + vh - 1);

    LONG dx = (vw <= 1)
        ? 0
        : static_cast<LONG>(std::lround(
              static_cast<double>(clamped_x - vx) * 65535.0 / static_cast<double>(vw - 1)));
    LONG dy = (vh <= 1)
        ? 0
        : static_cast<LONG>(std::lround(
              static_cast<double>(clamped_y - vy) * 65535.0 / static_cast<double>(vh - 1)));

    dx = std::clamp<LONG>(dx, 0, 65535);
    dy = std::clamp<LONG>(dy, 0, 65535);
    return {dx, dy};
}

INPUT make_mouse_move_input(int sx, int sy) {
    auto [dx, dy] = encode_virtual_desktop_coords(sx, sy);
    INPUT in{};
    in.type = INPUT_MOUSE;
    in.mi.dx = dx;
    in.mi.dy = dy;
    in.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
    return in;
}

INPUT make_mouse_flag_input(DWORD flags, DWORD mouse_data = 0) {
    INPUT in{};
    in.type = INPUT_MOUSE;
    in.mi.mouseData = mouse_data;
    in.mi.dwFlags = flags;
    return in;
}

INPUT make_vk_input(uint16_t vk, bool down) {
    INPUT in{};
    in.type = INPUT_KEYBOARD;
    in.ki.wVk = static_cast<WORD>(vk);
    in.ki.wScan = static_cast<WORD>(MapVirtualKeyW(static_cast<UINT>(vk), MAPVK_VK_TO_VSC));
    DWORD flags = 0;
    if (is_extended_vk(vk)) {
        flags |= KEYEVENTF_EXTENDEDKEY;
    }
    if (!down) {
        flags |= KEYEVENTF_KEYUP;
    }
    in.ki.dwFlags = flags;
    return in;
}

INPUT make_unicode_input(wchar_t code_unit, bool down) {
    INPUT in{};
    in.type = INPUT_KEYBOARD;
    in.ki.wVk = 0;
    in.ki.wScan = static_cast<WORD>(code_unit);
    in.ki.dwFlags = KEYEVENTF_UNICODE | (down ? 0 : KEYEVENTF_KEYUP);
    return in;
}

bool send_inputs(const std::vector<INPUT>& inputs, DWORD* last_error_out = nullptr) {
    if (inputs.empty()) {
        return true;
    }
    UINT sent = SendInput(
        static_cast<UINT>(inputs.size()),
        const_cast<INPUT*>(inputs.data()),
        sizeof(INPUT));
    if (sent != static_cast<UINT>(inputs.size())) {
        if (last_error_out != nullptr) {
            *last_error_out = GetLastError();
        }
        return false;
    }
    return true;
}

// RAII guard guaranteeing a pressed mouse button is ALWAYS released on scope exit.
class MouseButtonReleaseGuard {
public:
    explicit MouseButtonReleaseGuard(DWORD up_flag) noexcept
        : up_flag_(up_flag), active_(false) {}

    ~MouseButtonReleaseGuard() {
        release();
    }

    MouseButtonReleaseGuard(const MouseButtonReleaseGuard&) = delete;
    MouseButtonReleaseGuard& operator=(const MouseButtonReleaseGuard&) = delete;

    void arm() noexcept { active_ = true; }

    void release() noexcept {
        if (active_) {
            active_ = false;
            INPUT up = make_mouse_flag_input(up_flag_);
            SendInput(1, &up, sizeof(INPUT));
        }
    }

private:
    DWORD up_flag_;
    bool active_;
};

// RAII guard guaranteeing pressed modifier keys are ALWAYS released in reverse order.
class ModifierReleaseGuard {
public:
    ModifierReleaseGuard() = default;
    ~ModifierReleaseGuard() {
        release_all();
    }

    ModifierReleaseGuard(const ModifierReleaseGuard&) = delete;
    ModifierReleaseGuard& operator=(const ModifierReleaseGuard&) = delete;

    void push(uint16_t vk) {
        pressed_.push_back(vk);
    }

    void release_all() noexcept {
        for (auto it = pressed_.rbegin(); it != pressed_.rend(); ++it) {
            INPUT up = make_vk_input(*it, false);
            SendInput(1, &up, sizeof(INPUT));
        }
        pressed_.clear();
    }

private:
    std::vector<uint16_t> pressed_;
};

// Queries TokenElevation and TokenIntegrityLevel RID for a process token.
std::pair<bool, DWORD> query_token_elevation_and_il(HANDLE token) {
    bool is_elevated = false;
    TOKEN_ELEVATION elev{};
    DWORD ret_len = 0;
    if (GetTokenInformation(token, TokenElevation, &elev, sizeof(elev), &ret_len)) {
        is_elevated = (elev.TokenIsElevated != 0);
    }

    DWORD integrity_rid = 0;
    DWORD needed = 0;
    GetTokenInformation(token, TokenIntegrityLevel, nullptr, 0, &needed);
    if (needed > 0) {
        std::vector<uint8_t> buf(needed);
        if (GetTokenInformation(token, TokenIntegrityLevel, buf.data(), needed, &needed)) {
            const auto* label = reinterpret_cast<const TOKEN_MANDATORY_LABEL*>(buf.data());
            if (label->Label.Sid != nullptr) {
                PUCHAR count_ptr = GetSidSubAuthorityCount(label->Label.Sid);
                if (count_ptr != nullptr && *count_ptr > 0) {
                    PDWORD rid_ptr = GetSidSubAuthority(label->Label.Sid, static_cast<DWORD>(*count_ptr - 1));
                    if (rid_ptr != nullptr) {
                        integrity_rid = *rid_ptr;
                    }
                }
            }
        }
    }

    return {is_elevated, integrity_rid};
}

bool check_hwnd_uipi_blocked(HWND hwnd) {
    if (hwnd == nullptr) {
        return false;
    }

    bool self_elevated = false;
    DWORD self_il = 0;
    HANDLE self_token = nullptr;
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &self_token)) {
        auto [el, il] = query_token_elevation_and_il(self_token);
        self_elevated = el;
        self_il = il;
        CloseHandle(self_token);
    }

    DWORD pid = 0;
    GetWindowThreadProcessId(hwnd, &pid);
    if (pid == 0 || pid == GetCurrentProcessId()) {
        return false;
    }

    HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (proc == nullptr) {
        DWORD err = GetLastError();
        return (err == ERROR_ACCESS_DENIED && !self_elevated);
    }

    HANDLE target_token = nullptr;
    if (!OpenProcessToken(proc, TOKEN_QUERY, &target_token)) {
        DWORD err = GetLastError();
        CloseHandle(proc);
        return (err == ERROR_ACCESS_DENIED && !self_elevated);
    }

    auto [target_elevated, target_il] = query_token_elevation_and_il(target_token);
    CloseHandle(target_token);
    CloseHandle(proc);

    if (target_elevated && !self_elevated) {
        return true;
    }
    constexpr DWORD kHighIntegrityRid = SECURITY_MANDATORY_HIGH_RID;
    if (target_il >= kHighIntegrityRid && target_il > self_il) {
        return true;
    }
    return false;
}

// Normalizes CRLF/CR to LF and splits into chunks of up to `chunk_size` UTF-8
// codepoints, keeping each '\n' as its own standalone chunk.
std::vector<std::string> split_utf8_text_chunks(std::string_view utf8_text, int chunk_size) {
    int max_cp = std::max(1, chunk_size);
    std::vector<std::string> chunks;
    std::string current;
    int current_cps = 0;

    auto flush = [&]() {
        if (!current.empty()) {
            chunks.push_back(std::move(current));
            current.clear();
            current_cps = 0;
        }
    };

    size_t i = 0;
    while (i < utf8_text.size()) {
        unsigned char c = static_cast<unsigned char>(utf8_text[i]);
        if (c == '\r') {
            flush();
            chunks.emplace_back("\n");
            if (i + 1 < utf8_text.size() && utf8_text[i + 1] == '\n') {
                i += 2;
            } else {
                i += 1;
            }
            continue;
        }
        if (c == '\n') {
            flush();
            chunks.emplace_back("\n");
            i += 1;
            continue;
        }

        // Determine UTF-8 sequence byte length so we never split a codepoint.
        size_t seq_len = 1;
        if ((c & 0x80) == 0x00) {
            seq_len = 1;
        } else if ((c & 0xE0) == 0xC0) {
            seq_len = 2;
        } else if ((c & 0xF0) == 0xE0) {
            seq_len = 3;
        } else if ((c & 0xF8) == 0xF0) {
            seq_len = 4;
        }
        if (i + seq_len > utf8_text.size()) {
            seq_len = utf8_text.size() - i;
        }

        current.append(utf8_text.substr(i, seq_len));
        ++current_cps;
        i += seq_len;

        if (current_cps >= max_cp) {
            flush();
        }
    }
    flush();
    return chunks;
}

std::wstring utf8_to_utf16(std::string_view utf8) {
    if (utf8.empty()) {
        return {};
    }
    int needed = MultiByteToWideChar(
        CP_UTF8, 0,
        utf8.data(), static_cast<int>(utf8.size()),
        nullptr, 0);
    if (needed <= 0) {
        return {};
    }
    std::wstring out(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(
        CP_UTF8, 0,
        utf8.data(), static_cast<int>(utf8.size()),
        out.data(), needed);
    return out;
}

double point_dist(const std::pair<double, double>& a, const std::pair<double, double>& b) {
    return std::hypot(b.first - a.first, b.second - a.second);
}

std::pair<double, double> lerp_pt(const std::pair<double, double>& a,
                                  const std::pair<double, double>& b,
                                  double t) {
    return {a.first + (b.first - a.first) * t, a.second + (b.second - a.second) * t};
}

// Centripetal Catmull-Rom spline evaluation (alpha = 0.5) using Barry-Goldman algorithm.
std::pair<double, double> eval_catmull_rom_centripetal(
    const std::pair<double, double>& p0,
    const std::pair<double, double>& p1,
    const std::pair<double, double>& p2,
    const std::pair<double, double>& p3,
    double u) {
    constexpr double kEps = 1e-6;
    double t0 = 0.0;
    double t1 = t0 + std::sqrt(std::max(kEps, point_dist(p0, p1)));
    double t2 = t1 + std::sqrt(std::max(kEps, point_dist(p1, p2)));
    double t3 = t2 + std::sqrt(std::max(kEps, point_dist(p2, p3)));

    double t = t1 + (t2 - t1) * u;

    auto blend = [](const std::pair<double, double>& a,
                    const std::pair<double, double>& b,
                    double ta, double tb, double tv) -> std::pair<double, double> {
        double denom = tb - ta;
        if (std::abs(denom) < 1e-9) {
            return a;
        }
        double w1 = (tb - tv) / denom;
        double w2 = (tv - ta) / denom;
        return {a.first * w1 + b.first * w2, a.second * w1 + b.second * w2};
    };

    auto a1 = blend(p0, p1, t0, t1, t);
    auto a2 = blend(p1, p2, t1, t2, t);
    auto a3 = blend(p2, p3, t2, t3, t);

    auto b1 = blend(a1, a2, t0, t2, t);
    auto b2 = blend(a2, a3, t1, t3, t);

    return blend(b1, b2, t1, t2, t);
}

} // namespace

// ============================================================================
// parse_key_combo
// ============================================================================

KeyComboSpec parse_key_combo(std::string_view combo) {
    std::string trimmed = to_lower_trim(combo);
    if (trimmed.empty()) {
        throw std::invalid_argument("Key combo must be a non-empty string");
    }

    static const std::unordered_map<std::string, std::pair<std::string, uint16_t>> kModifiers = {
        {"ctrl", {"ctrl", static_cast<uint16_t>(VK_CONTROL)}},
        {"control", {"ctrl", static_cast<uint16_t>(VK_CONTROL)}},
        {"shift", {"shift", static_cast<uint16_t>(VK_SHIFT)}},
        {"alt", {"alt", static_cast<uint16_t>(VK_MENU)}},
        {"option", {"alt", static_cast<uint16_t>(VK_MENU)}},
        {"win", {"win", static_cast<uint16_t>(VK_LWIN)}},
        {"cmd", {"win", static_cast<uint16_t>(VK_LWIN)}},
        {"super", {"win", static_cast<uint16_t>(VK_LWIN)}},
        {"meta", {"win", static_cast<uint16_t>(VK_LWIN)}},
    };

    static const std::unordered_map<std::string, std::pair<std::string, uint16_t>> kNamedKeys = []() {
        std::unordered_map<std::string, std::pair<std::string, uint16_t>> m = {
            {"enter", {"enter", static_cast<uint16_t>(VK_RETURN)}},
            {"return", {"enter", static_cast<uint16_t>(VK_RETURN)}},
            {"tab", {"tab", static_cast<uint16_t>(VK_TAB)}},
            {"esc", {"esc", static_cast<uint16_t>(VK_ESCAPE)}},
            {"escape", {"esc", static_cast<uint16_t>(VK_ESCAPE)}},
            {"space", {"space", static_cast<uint16_t>(VK_SPACE)}},
            {"backspace", {"backspace", static_cast<uint16_t>(VK_BACK)}},
            {"delete", {"delete", static_cast<uint16_t>(VK_DELETE)}},
            {"del", {"delete", static_cast<uint16_t>(VK_DELETE)}},
            {"insert", {"insert", static_cast<uint16_t>(VK_INSERT)}},
            {"home", {"home", static_cast<uint16_t>(VK_HOME)}},
            {"end", {"end", static_cast<uint16_t>(VK_END)}},
            {"pageup", {"pageup", static_cast<uint16_t>(VK_PRIOR)}},
            {"pgup", {"pageup", static_cast<uint16_t>(VK_PRIOR)}},
            {"pagedown", {"pagedown", static_cast<uint16_t>(VK_NEXT)}},
            {"pgdn", {"pagedown", static_cast<uint16_t>(VK_NEXT)}},
            {"up", {"up", static_cast<uint16_t>(VK_UP)}},
            {"down", {"down", static_cast<uint16_t>(VK_DOWN)}},
            {"left", {"left", static_cast<uint16_t>(VK_LEFT)}},
            {"right", {"right", static_cast<uint16_t>(VK_RIGHT)}},
            {"-", {"-", static_cast<uint16_t>(0xBD)}},
            {"=", {"=", static_cast<uint16_t>(0xBB)}},
            {"[", {"[", static_cast<uint16_t>(0xDB)}},
            {"]", {"]", static_cast<uint16_t>(0xDD)}},
            {"\\", {"\\", static_cast<uint16_t>(0xDC)}},
            {";", {";", static_cast<uint16_t>(0xBA)}},
            {"'", {"'", static_cast<uint16_t>(0xDE)}},
            {",", {",", static_cast<uint16_t>(0xBC)}},
            {".", {".", static_cast<uint16_t>(0xBE)}},
            {"/", {"/", static_cast<uint16_t>(0xBF)}},
            {"`", {"`", static_cast<uint16_t>(0xC0)}},
        };
        for (char c = 'a'; c <= 'z'; ++c) {
            std::string s(1, c);
            m[s] = {s, static_cast<uint16_t>('A' + (c - 'a'))};
        }
        for (char d = '0'; d <= '9'; ++d) {
            std::string s(1, d);
            m[s] = {s, static_cast<uint16_t>(d)};
        }
        for (int f = 1; f <= 24; ++f) {
            std::string s = "f" + std::to_string(f);
            m[s] = {s, static_cast<uint16_t>(0x6F + f)};
        }
        return m;
    }();

    KeyComboSpec spec;
    std::vector<std::string> norm_parts;
    std::unordered_set<uint16_t> seen_mods;
    std::string main_name;

    size_t pos = 0;
    while (pos <= combo.size()) {
        size_t next = combo.find('+', pos);
        std::string_view raw = (next == std::string_view::npos)
            ? combo.substr(pos)
            : combo.substr(pos, next - pos);
        std::string token = to_lower_trim(raw);
        if (token.empty()) {
            throw std::invalid_argument("Invalid key combo syntax: empty token in '" + std::string(combo) + "'");
        }

        if (auto mod_it = kModifiers.find(token); mod_it != kModifiers.end()) {
            uint16_t vk = mod_it->second.second;
            if (seen_mods.insert(vk).second) {
                spec.modifiers_vk.push_back(vk);
                norm_parts.push_back(mod_it->second.first);
            }
        } else if (auto key_it = kNamedKeys.find(token); key_it != kNamedKeys.end()) {
            if (spec.main_vk != 0) {
                throw std::invalid_argument("Key combo contains multiple non-modifier keys: '" + std::string(combo) + "'");
            }
            spec.main_vk = key_it->second.second;
            main_name = key_it->second.first;
        } else {
            throw std::invalid_argument("Unknown key token '" + token + "' in combo '" + std::string(combo) + "'");
        }

        if (next == std::string_view::npos) {
            break;
        }
        pos = next + 1;
    }

    if (!main_name.empty()) {
        norm_parts.push_back(std::move(main_name));
    }

    for (size_t i = 0; i < norm_parts.size(); ++i) {
        if (i > 0) {
            spec.normalized.push_back('+');
        }
        spec.normalized.append(norm_parts[i]);
    }
    return spec;
}

// ============================================================================
// interpolate_stroke_points
// ============================================================================

std::vector<std::pair<int, int>> interpolate_stroke_points(
    const std::vector<std::pair<double, double>>& screen_pts,
    bool smooth,
    bool closed,
    double step_px) {
    if (screen_pts.empty()) {
        return {};
    }

    // Deduplicate consecutive points closer than 0.5 px.
    std::vector<std::pair<double, double>> pts;
    pts.reserve(screen_pts.size());
    pts.push_back(screen_pts.front());
    for (size_t i = 1; i < screen_pts.size(); ++i) {
        if (point_dist(pts.back(), screen_pts[i]) >= 0.5) {
            pts.push_back(screen_pts[i]);
        }
    }
    if (closed && pts.size() >= 2 && point_dist(pts.back(), pts.front()) < 0.5) {
        pts.pop_back();
    }

    auto round_pt = [](const std::pair<double, double>& p) -> std::pair<int, int> {
        return {static_cast<int>(std::lround(p.first)), static_cast<int>(std::lround(p.second))};
    };

    if (pts.size() == 1) {
        return {round_pt(pts[0])};
    }

    const double effective_step = std::max(1.5, step_px);
    std::vector<std::pair<int, int>> out;
    auto push_unique = [&](const std::pair<int, int>& p) {
        if (out.empty() || out.back() != p) {
            out.push_back(p);
        }
    };

    const size_t n = pts.size();
    if (smooth && n >= 3) {
        const size_t seg_count = closed ? n : (n - 1);
        std::pair<double, double> phantom_start{
            2.0 * pts[0].first - pts[1].first,
            2.0 * pts[0].second - pts[1].second};
        std::pair<double, double> phantom_end{
            2.0 * pts[n - 1].first - pts[n - 2].first,
            2.0 * pts[n - 1].second - pts[n - 2].second};

        for (size_t i = 0; i < seg_count; ++i) {
            std::pair<double, double> p0;
            std::pair<double, double> p1;
            std::pair<double, double> p2;
            std::pair<double, double> p3;

            if (closed) {
                p0 = pts[(i + n - 1) % n];
                p1 = pts[i];
                p2 = pts[(i + 1) % n];
                p3 = pts[(i + 2) % n];
            } else {
                p0 = (i == 0) ? phantom_start : pts[i - 1];
                p1 = pts[i];
                p2 = pts[i + 1];
                p3 = (i + 2 == n) ? phantom_end : pts[i + 2];
            }

            double chord = point_dist(p1, p2);
            int num_steps = std::max(1, static_cast<int>(std::ceil(chord / effective_step)));
            for (int k = 0; k <= num_steps; ++k) {
                double u = static_cast<double>(k) / static_cast<double>(num_steps);
                push_unique(round_pt(eval_catmull_rom_centripetal(p0, p1, p2, p3, u)));
            }
        }
    } else {
        const size_t seg_count = closed ? n : (n - 1);
        for (size_t i = 0; i < seg_count; ++i) {
            const auto& p1 = pts[i];
            const auto& p2 = pts[(i + 1) % n];
            double chord = point_dist(p1, p2);
            int num_steps = std::max(1, static_cast<int>(std::ceil(chord / effective_step)));
            for (int k = 0; k <= num_steps; ++k) {
                double u = static_cast<double>(k) / static_cast<double>(num_steps);
                push_unique(round_pt(lerp_pt(p1, p2, u)));
            }
        }
    }

    if (closed && !out.empty()) {
        auto start_px = round_pt(pts[0]);
        if (out.back() != start_px) {
            out.push_back(start_px);
        }
    }

    return out;
}

// ============================================================================
// HighResSleeper
// ============================================================================

HighResSleeper::HighResSleeper() {
#ifndef CREATE_WAITABLE_TIMER_HIGH_RESOLUTION
    constexpr DWORD kHighResFlag = 0x00000002;
#else
    constexpr DWORD kHighResFlag = CREATE_WAITABLE_TIMER_HIGH_RESOLUTION;
#endif
    HANDLE h = CreateWaitableTimerExW(nullptr, nullptr, kHighResFlag, TIMER_ALL_ACCESS);
    if (h == nullptr) {
        h = CreateWaitableTimerExW(nullptr, nullptr, 0, TIMER_ALL_ACCESS);
    }
    timer_handle_ = static_cast<void*>(h);
}

HighResSleeper::~HighResSleeper() {
    if (timer_handle_ != nullptr) {
        CloseHandle(static_cast<HANDLE>(timer_handle_));
        timer_handle_ = nullptr;
    }
}

void HighResSleeper::sleep_ms(double ms) {
    if (ms <= 0.0) {
        return;
    }
    if (timer_handle_ != nullptr) {
        LARGE_INTEGER due{};
        LONGLONG ticks = static_cast<LONGLONG>(std::llround(ms * 10000.0));
        if (ticks < 1) {
            ticks = 1;
        }
        due.QuadPart = -ticks;
        if (SetWaitableTimer(static_cast<HANDLE>(timer_handle_), &due, 0, nullptr, nullptr, FALSE)) {
            WaitForSingleObject(static_cast<HANDLE>(timer_handle_), INFINITE);
            return;
        }
    }
    std::this_thread::sleep_for(std::chrono::duration<double, std::milli>(ms));
}

// ============================================================================
// RateLimiter
// ============================================================================

RateLimiter::RateLimiter(int max_actions_per_minute)
    : max_actions_per_minute_(std::max(1, max_actions_per_minute)) {}

bool RateLimiter::try_acquire(std::string* error_out) {
    std::lock_guard<std::mutex> lk(mu_);
    const auto now = std::chrono::steady_clock::now();
    const auto cutoff = now - std::chrono::seconds(60);
    while (!timestamps_.empty() && timestamps_.front() <= cutoff) {
        timestamps_.pop_front();
    }
    if (static_cast<int>(timestamps_.size()) >= max_actions_per_minute_) {
        if (error_out != nullptr) {
            *error_out = "Rate limit exceeded: maximum " +
                         std::to_string(max_actions_per_minute_) +
                         " actions per 60s";
        }
        return false;
    }
    timestamps_.push_back(now);
    return true;
}

// ============================================================================
// UIPI checks
// ============================================================================

bool is_target_window_uipi_blocked(int screen_x, int screen_y) {
    POINT pt{screen_x, screen_y};
    HWND hwnd = WindowFromPoint(pt);
    if (hwnd != nullptr) {
        HWND root = GetAncestor(hwnd, GA_ROOT);
        if (root != nullptr) {
            hwnd = root;
        }
    }
    if (hwnd == nullptr) {
        hwnd = GetForegroundWindow();
    }
    return check_hwnd_uipi_blocked(hwnd);
}

bool is_foreground_window_uipi_blocked() {
    return check_hwnd_uipi_blocked(GetForegroundWindow());
}

// ============================================================================
// DryRunInputDriver
// ============================================================================

DryRunInputDriver::DryRunInputDriver(const AppConfig& cfg, AbortState& abort_state)
    : abort_state_(abort_state),
      rate_limiter_(cfg.safety.max_actions_per_minute),
      drag_duration_(cfg.input.drag_duration),
      drag_steps_(std::max(1, cfg.input.drag_steps)),
      type_chunk_size_(std::max(1, cfg.input.type_chunk_size)) {}

InputActionResult DryRunInputDriver::make_aborted(std::string_view action) const {
    InputActionResult res;
    res.status = "aborted_by_user";
    res.action = std::string(action);
    res.details = abort_state_.aborted_result();
    res.error = res.details.get_string("error", "Session aborted by user kill switch.");
    res.is_error = true;
    return res;
}

std::optional<InputActionResult> DryRunInputDriver::check_gates(std::string_view action) {
    if (abort_state_.is_aborted()) {
        return make_aborted(action);
    }
    std::string rl_err;
    if (!rate_limiter_.try_acquire(&rl_err)) {
        InputActionResult res;
        res.status = "rate_limited";
        res.action = std::string(action);
        res.error = std::move(rl_err);
        res.is_error = true;
        return res;
    }
    return std::nullopt;
}

void DryRunInputDriver::record_log(std::string entry) {
    std::lock_guard<std::mutex> lk(mu_);
    action_log_.push_back(std::move(entry));
}

InputActionResult DryRunInputDriver::click(int sx, int sy, std::string_view button, bool double_click) {
    const std::string action_name = double_click ? "double_click" : "click";
    if (auto gate = check_gates(action_name)) {
        return *gate;
    }

    MouseButtonFlags mb{};
    if (!resolve_mouse_button(button, mb)) {
        InputActionResult res;
        res.status = "error";
        res.action = action_name;
        res.error = "Unsupported mouse button: " + std::string(button);
        res.is_error = true;
        return res;
    }

    {
        std::lock_guard<std::mutex> lk(mu_);
        last_pos_ = {sx, sy};
    }
    record_log("DRY_RUN " + action_name + " button=" + mb.canonical +
               " screen=(" + std::to_string(sx) + "," + std::to_string(sy) + ")");

    InputActionResult res;
    res.status = "dry_run";
    res.action = action_name;
    res.details = JsonValue::make_object();
    res.details.set("button", mb.canonical);
    res.details.set("double_click", double_click);
    res.details.set("screen_x", sx);
    res.details.set("screen_y", sy);
    return res;
}

InputActionResult DryRunInputDriver::mouse_move(int sx, int sy) {
    if (auto gate = check_gates("mouse_move")) {
        return *gate;
    }

    {
        std::lock_guard<std::mutex> lk(mu_);
        last_pos_ = {sx, sy};
    }
    record_log("DRY_RUN mouse_move screen=(" + std::to_string(sx) + "," + std::to_string(sy) + ")");

    InputActionResult res;
    res.status = "dry_run";
    res.action = "mouse_move";
    res.details = JsonValue::make_object();
    res.details.set("screen_x", sx);
    res.details.set("screen_y", sy);
    return res;
}

InputActionResult DryRunInputDriver::drag(int sx1, int sy1, int sx2, int sy2,
                                          std::string_view button,
                                          std::optional<double> duration,
                                          std::optional<int> steps) {
    if (auto gate = check_gates("drag")) {
        return *gate;
    }

    MouseButtonFlags mb{};
    if (!resolve_mouse_button(button, mb)) {
        InputActionResult res;
        res.status = "error";
        res.action = "drag";
        res.error = "Unsupported mouse button: " + std::string(button);
        res.is_error = true;
        return res;
    }

    double eff_duration = duration ? std::max(0.0, *duration) : drag_duration_;
    int eff_steps = steps ? std::max(1, *steps) : drag_steps_;

    {
        std::lock_guard<std::mutex> lk(mu_);
        last_pos_ = {sx2, sy2};
    }
    record_log("DRY_RUN drag button=" + mb.canonical +
               " start=(" + std::to_string(sx1) + "," + std::to_string(sy1) + ")" +
               " end=(" + std::to_string(sx2) + "," + std::to_string(sy2) + ")");

    InputActionResult res;
    res.status = "dry_run";
    res.action = "drag";
    res.details = JsonValue::make_object();
    res.details.set("button", mb.canonical);
    res.details.set("start_x", sx1);
    res.details.set("start_y", sy1);
    res.details.set("end_x", sx2);
    res.details.set("end_y", sy2);
    res.details.set("duration", eff_duration);
    res.details.set("steps", eff_steps);
    return res;
}

InputActionResult DryRunInputDriver::scroll(int sx, int sy, int dx, int dy) {
    if (auto gate = check_gates("scroll")) {
        return *gate;
    }

    {
        std::lock_guard<std::mutex> lk(mu_);
        last_pos_ = {sx, sy};
    }
    record_log("DRY_RUN scroll screen=(" + std::to_string(sx) + "," + std::to_string(sy) +
               ") dx=" + std::to_string(dx) + " dy=" + std::to_string(dy));

    InputActionResult res;
    res.status = "dry_run";
    res.action = "scroll";
    res.details = JsonValue::make_object();
    res.details.set("screen_x", sx);
    res.details.set("screen_y", sy);
    res.details.set("dx", dx);
    res.details.set("dy", dy);
    return res;
}

InputActionResult DryRunInputDriver::type_text(std::string_view utf8_text) {
    if (auto gate = check_gates("type_text")) {
        return *gate;
    }

    auto chunks = split_utf8_text_chunks(utf8_text, type_chunk_size_);
    record_log("DRY_RUN type_text bytes=" + std::to_string(utf8_text.size()) +
               " chunks=" + std::to_string(chunks.size()));

    InputActionResult res;
    res.status = "dry_run";
    res.action = "type_text";
    res.details = JsonValue::make_object();
    res.details.set("char_count", static_cast<int64_t>(utf8_text.size()));
    res.details.set("chunks", static_cast<int64_t>(chunks.size()));
    return res;
}

InputActionResult DryRunInputDriver::key_combo(std::string_view combo) {
    if (auto gate = check_gates("key_combo")) {
        return *gate;
    }

    KeyComboSpec spec;
    try {
        spec = parse_key_combo(combo);
    } catch (const std::exception& ex) {
        InputActionResult res;
        res.status = "error";
        res.action = "key_combo";
        res.error = ex.what();
        res.is_error = true;
        return res;
    }

    record_log("DRY_RUN key_combo combo=" + spec.normalized);

    InputActionResult res;
    res.status = "dry_run";
    res.action = "key_combo";
    res.details = JsonValue::make_object();
    res.details.set("combo", std::string(combo));
    res.details.set("normalized", spec.normalized);
    return res;
}

std::pair<int, int> DryRunInputDriver::cursor_position() {
    std::lock_guard<std::mutex> lk(mu_);
    return last_pos_;
}

InputActionResult DryRunInputDriver::draw_strokes(
    const std::vector<InterpolatedStroke>& strokes,
    double /*point_delay_ms*/,
    double /*stroke_delay_ms*/) {
    if (auto gate = check_gates("draw_strokes")) {
        return *gate;
    }

    const auto t0 = std::chrono::steady_clock::now();
    int64_t total_points = 0;
    int64_t pre_clicks = 0;
    std::optional<std::pair<int, int>> last;

    for (const auto& st : strokes) {
        pre_clicks += static_cast<int64_t>(st.pre_clicks_screen.size());
        if (!st.pre_clicks_screen.empty()) {
            last = st.pre_clicks_screen.back();
        }
        total_points += static_cast<int64_t>(st.screen_points.size());
        if (!st.screen_points.empty()) {
            last = st.screen_points.back();
        }
    }

    if (last.has_value()) {
        std::lock_guard<std::mutex> lk(mu_);
        last_pos_ = *last;
    }

    const double elapsed_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - t0).count();

    record_log("DRY_RUN draw_strokes strokes=" + std::to_string(strokes.size()) +
               " points=" + std::to_string(total_points) +
               " pre_clicks=" + std::to_string(pre_clicks));

    InputActionResult res;
    res.status = "dry_run";
    res.action = "draw_strokes";
    res.details = JsonValue::make_object();
    res.details.set("status", "dry_run");
    res.details.set("action", "draw_strokes");
    res.details.set("stroke_count", static_cast<int64_t>(strokes.size()));
    res.details.set("total_points_emitted", total_points);
    res.details.set("pre_clicks_executed", pre_clicks);
    res.details.set("elapsed_ms", elapsed_ms);
    return res;
}

// ============================================================================
// WindowsInputDriver
// ============================================================================

WindowsInputDriver::WindowsInputDriver(const AppConfig& cfg, AbortState& abort_state)
    : abort_state_(abort_state),
      rate_limiter_(cfg.safety.max_actions_per_minute),
      drag_duration_(std::max(0.0, cfg.input.drag_duration)),
      drag_steps_(std::max(1, cfg.input.drag_steps)),
      type_chunk_size_(std::max(1, cfg.input.type_chunk_size)),
      type_chunk_delay_(std::max(0.0, cfg.input.type_chunk_delay)) {}

InputActionResult WindowsInputDriver::make_aborted(std::string_view action) const {
    InputActionResult res;
    res.status = "aborted_by_user";
    res.action = std::string(action);
    res.details = abort_state_.aborted_result();
    res.error = res.details.get_string("error", "Session aborted by user kill switch.");
    res.is_error = true;
    return res;
}

InputActionResult WindowsInputDriver::make_uipi_blocked(std::string_view action) const {
    InputActionResult res;
    res.status = "uipi_blocked";
    res.action = std::string(action);
    res.error = kUipiErrorMessage;
    res.is_error = true;
    return res;
}

std::optional<InputActionResult> WindowsInputDriver::check_gates(std::string_view action) {
    if (abort_state_.is_aborted()) {
        return make_aborted(action);
    }
    std::string rl_err;
    if (!rate_limiter_.try_acquire(&rl_err)) {
        InputActionResult res;
        res.status = "rate_limited";
        res.action = std::string(action);
        res.error = std::move(rl_err);
        res.is_error = true;
        return res;
    }
    return std::nullopt;
}

InputActionResult WindowsInputDriver::click(int sx, int sy, std::string_view button, bool double_click) {
    const std::string action_name = double_click ? "double_click" : "click";
    if (auto gate = check_gates(action_name)) {
        return *gate;
    }

    MouseButtonFlags mb{};
    if (!resolve_mouse_button(button, mb)) {
        InputActionResult res;
        res.status = "error";
        res.action = action_name;
        res.error = "Unsupported mouse button: " + std::string(button);
        res.is_error = true;
        return res;
    }

    if (is_target_window_uipi_blocked(sx, sy)) {
        return make_uipi_blocked(action_name);
    }

    DWORD last_err = 0;
    std::vector<INPUT> first = {
        make_mouse_move_input(sx, sy),
        make_mouse_flag_input(mb.down),
        make_mouse_flag_input(mb.up),
    };
    if (!send_inputs(first, &last_err)) {
        if (is_target_window_uipi_blocked(sx, sy)) {
            return make_uipi_blocked(action_name);
        }
        InputActionResult res;
        res.status = "error";
        res.action = action_name;
        res.error = "SendInput failed (last_error=" + std::to_string(last_err) + ")";
        res.is_error = true;
        return res;
    }

    if (double_click) {
        if (abort_state_.is_aborted()) {
            return make_aborted(action_name);
        }
        std::vector<INPUT> second = {
            make_mouse_flag_input(mb.down),
            make_mouse_flag_input(mb.up),
        };
        if (!send_inputs(second, &last_err)) {
            if (is_target_window_uipi_blocked(sx, sy)) {
                return make_uipi_blocked(action_name);
            }
            InputActionResult res;
            res.status = "error";
            res.action = action_name;
            res.error = "SendInput failed on second click (last_error=" + std::to_string(last_err) + ")";
            res.is_error = true;
            return res;
        }
    }

    InputActionResult res;
    res.status = "ok";
    res.action = action_name;
    res.details = JsonValue::make_object();
    res.details.set("button", mb.canonical);
    res.details.set("double_click", double_click);
    res.details.set("screen_x", sx);
    res.details.set("screen_y", sy);
    return res;
}

InputActionResult WindowsInputDriver::mouse_move(int sx, int sy) {
    if (auto gate = check_gates("mouse_move")) {
        return *gate;
    }
    if (is_target_window_uipi_blocked(sx, sy)) {
        return make_uipi_blocked("mouse_move");
    }

    DWORD last_err = 0;
    if (!send_inputs({make_mouse_move_input(sx, sy)}, &last_err)) {
        if (is_target_window_uipi_blocked(sx, sy)) {
            return make_uipi_blocked("mouse_move");
        }
        InputActionResult res;
        res.status = "error";
        res.action = "mouse_move";
        res.error = "SendInput failed (last_error=" + std::to_string(last_err) + ")";
        res.is_error = true;
        return res;
    }

    InputActionResult res;
    res.status = "ok";
    res.action = "mouse_move";
    res.details = JsonValue::make_object();
    res.details.set("screen_x", sx);
    res.details.set("screen_y", sy);
    return res;
}

InputActionResult WindowsInputDriver::drag(int sx1, int sy1, int sx2, int sy2,
                                           std::string_view button,
                                           std::optional<double> duration,
                                           std::optional<int> steps) {
    if (auto gate = check_gates("drag")) {
        return *gate;
    }

    MouseButtonFlags mb{};
    if (!resolve_mouse_button(button, mb)) {
        InputActionResult res;
        res.status = "error";
        res.action = "drag";
        res.error = "Unsupported mouse button: " + std::string(button);
        res.is_error = true;
        return res;
    }

    if (is_target_window_uipi_blocked(sx1, sy1)) {
        return make_uipi_blocked("drag");
    }

    const double eff_duration = duration ? std::max(0.0, *duration) : drag_duration_;
    const int eff_steps = steps ? std::max(1, *steps) : drag_steps_;
    const double step_delay_sec = eff_duration / static_cast<double>(eff_steps);

    DWORD last_err = 0;
    if (!send_inputs({make_mouse_move_input(sx1, sy1)}, &last_err)) {
        if (is_target_window_uipi_blocked(sx1, sy1)) {
            return make_uipi_blocked("drag");
        }
        InputActionResult res;
        res.status = "error";
        res.action = "drag";
        res.error = "SendInput move failed (last_error=" + std::to_string(last_err) + ")";
        res.is_error = true;
        return res;
    }

    {
        MouseButtonReleaseGuard guard(mb.up);
        guard.arm();
        if (!send_inputs({make_mouse_flag_input(mb.down)}, &last_err)) {
            InputActionResult res;
            res.status = "error";
            res.action = "drag";
            res.error = "SendInput mouse down failed (last_error=" + std::to_string(last_err) + ")";
            res.is_error = true;
            return res;
        }

        for (int i = 1; i <= eff_steps; ++i) {
            if (abort_state_.is_aborted()) {
                guard.release();
                return make_aborted("drag");
            }
            if (step_delay_sec > 0.0 && abort_state_.wait_abortable(step_delay_sec)) {
                guard.release();
                return make_aborted("drag");
            }
            if (abort_state_.is_aborted()) {
                guard.release();
                return make_aborted("drag");
            }
            double frac = static_cast<double>(i) / static_cast<double>(eff_steps);
            int ix = static_cast<int>(std::lround(sx1 + (sx2 - sx1) * frac));
            int iy = static_cast<int>(std::lround(sy1 + (sy2 - sy1) * frac));
            if (!send_inputs({make_mouse_move_input(ix, iy)}, &last_err)) {
                guard.release();
                InputActionResult res;
                res.status = "error";
                res.action = "drag";
                res.error = "SendInput drag move failed (last_error=" + std::to_string(last_err) + ")";
                res.is_error = true;
                return res;
            }
        }
        guard.release();
    }

    if (abort_state_.is_aborted()) {
        return make_aborted("drag");
    }

    InputActionResult res;
    res.status = "ok";
    res.action = "drag";
    res.details = JsonValue::make_object();
    res.details.set("button", mb.canonical);
    res.details.set("start_x", sx1);
    res.details.set("start_y", sy1);
    res.details.set("end_x", sx2);
    res.details.set("end_y", sy2);
    res.details.set("duration", eff_duration);
    res.details.set("steps", eff_steps);
    return res;
}

InputActionResult WindowsInputDriver::scroll(int sx, int sy, int dx, int dy) {
    if (auto gate = check_gates("scroll")) {
        return *gate;
    }
    if (is_target_window_uipi_blocked(sx, sy)) {
        return make_uipi_blocked("scroll");
    }

    DWORD last_err = 0;
    if (!send_inputs({make_mouse_move_input(sx, sy)}, &last_err)) {
        InputActionResult res;
        res.status = "error";
        res.action = "scroll";
        res.error = "SendInput move failed (last_error=" + std::to_string(last_err) + ")";
        res.is_error = true;
        return res;
    }

    if (abort_state_.is_aborted()) {
        return make_aborted("scroll");
    }

    if (dy != 0) {
        DWORD wheel_data = static_cast<DWORD>(static_cast<int32_t>(dy * WHEEL_DELTA));
        if (!send_inputs({make_mouse_flag_input(MOUSEEVENTF_WHEEL, wheel_data)}, &last_err)) {
            InputActionResult res;
            res.status = "error";
            res.action = "scroll";
            res.error = "SendInput vertical wheel failed (last_error=" + std::to_string(last_err) + ")";
            res.is_error = true;
            return res;
        }
    }

    if (abort_state_.is_aborted()) {
        return make_aborted("scroll");
    }

    if (dx != 0) {
        DWORD hwheel_data = static_cast<DWORD>(static_cast<int32_t>(dx * WHEEL_DELTA));
        if (!send_inputs({make_mouse_flag_input(MOUSEEVENTF_HWHEEL, hwheel_data)}, &last_err)) {
            InputActionResult res;
            res.status = "error";
            res.action = "scroll";
            res.error = "SendInput horizontal wheel failed (last_error=" + std::to_string(last_err) + ")";
            res.is_error = true;
            return res;
        }
    }

    InputActionResult res;
    res.status = "ok";
    res.action = "scroll";
    res.details = JsonValue::make_object();
    res.details.set("screen_x", sx);
    res.details.set("screen_y", sy);
    res.details.set("dx", dx);
    res.details.set("dy", dy);
    return res;
}

InputActionResult WindowsInputDriver::type_text(std::string_view utf8_text) {
    if (auto gate = check_gates("type_text")) {
        return *gate;
    }
    if (is_foreground_window_uipi_blocked()) {
        return make_uipi_blocked("type_text");
    }

    auto chunks = split_utf8_text_chunks(utf8_text, type_chunk_size_);
    int64_t chunks_sent = 0;

    for (size_t idx = 0; idx < chunks.size(); ++idx) {
        if (abort_state_.is_aborted()) {
            auto res = make_aborted("type_text");
            res.details.set("chunks_sent", chunks_sent);
            return res;
        }

        std::vector<INPUT> events;
        if (chunks[idx] == "\n") {
            // WinUI 3 compatibility: standalone VK_RETURN with hardware scan code.
            events.push_back(make_vk_input(VK_RETURN, true));
            events.push_back(make_vk_input(VK_RETURN, false));
        } else {
            std::wstring wchunk = utf8_to_utf16(chunks[idx]);
            events.reserve(wchunk.size() * 2);
            for (wchar_t cu : wchunk) {
                events.push_back(make_unicode_input(cu, true));
                events.push_back(make_unicode_input(cu, false));
            }
        }

        DWORD last_err = 0;
        if (!send_inputs(events, &last_err)) {
            if (is_foreground_window_uipi_blocked()) {
                return make_uipi_blocked("type_text");
            }
            InputActionResult res;
            res.status = "error";
            res.action = "type_text";
            res.error = "SendInput type_text failed (last_error=" + std::to_string(last_err) + ")";
            res.details = JsonValue::make_object();
            res.details.set("chunks_sent", chunks_sent);
            res.details.set("total_chunks", static_cast<int64_t>(chunks.size()));
            res.is_error = true;
            return res;
        }
        ++chunks_sent;

        if (idx + 1 < chunks.size() && type_chunk_delay_ > 0.0) {
            if (abort_state_.wait_abortable(type_chunk_delay_)) {
                auto res = make_aborted("type_text");
                res.details.set("chunks_sent", chunks_sent);
                return res;
            }
        }
    }

    InputActionResult res;
    res.status = "ok";
    res.action = "type_text";
    res.details = JsonValue::make_object();
    res.details.set("char_count", static_cast<int64_t>(utf8_text.size()));
    res.details.set("chunks", static_cast<int64_t>(chunks.size()));
    return res;
}

InputActionResult WindowsInputDriver::key_combo(std::string_view combo) {
    if (auto gate = check_gates("key_combo")) {
        return *gate;
    }

    KeyComboSpec spec;
    try {
        spec = parse_key_combo(combo);
    } catch (const std::exception& ex) {
        InputActionResult res;
        res.status = "error";
        res.action = "key_combo";
        res.error = ex.what();
        res.is_error = true;
        return res;
    }

    if (is_foreground_window_uipi_blocked()) {
        return make_uipi_blocked("key_combo");
    }

    DWORD last_err = 0;
    {
        ModifierReleaseGuard mod_guard;
        for (uint16_t mod_vk : spec.modifiers_vk) {
            if (abort_state_.is_aborted()) {
                mod_guard.release_all();
                return make_aborted("key_combo");
            }
            mod_guard.push(mod_vk);
            if (!send_inputs({make_vk_input(mod_vk, true)}, &last_err)) {
                mod_guard.release_all();
                if (is_foreground_window_uipi_blocked()) {
                    return make_uipi_blocked("key_combo");
                }
                InputActionResult res;
                res.status = "error";
                res.action = "key_combo";
                res.error = "SendInput modifier down failed (last_error=" + std::to_string(last_err) + ")";
                res.is_error = true;
                return res;
            }
        }

        if (spec.main_vk != 0) {
            if (abort_state_.is_aborted()) {
                mod_guard.release_all();
                return make_aborted("key_combo");
            }
            std::vector<INPUT> main_ev = {
                make_vk_input(spec.main_vk, true),
                make_vk_input(spec.main_vk, false),
            };
            if (!send_inputs(main_ev, &last_err)) {
                mod_guard.release_all();
                if (is_foreground_window_uipi_blocked()) {
                    return make_uipi_blocked("key_combo");
                }
                InputActionResult res;
                res.status = "error";
                res.action = "key_combo";
                res.error = "SendInput main key failed (last_error=" + std::to_string(last_err) + ")";
                res.is_error = true;
                return res;
            }
        }
        mod_guard.release_all();
    }

    if (abort_state_.is_aborted()) {
        return make_aborted("key_combo");
    }

    InputActionResult res;
    res.status = "ok";
    res.action = "key_combo";
    res.details = JsonValue::make_object();
    res.details.set("combo", std::string(combo));
    res.details.set("normalized", spec.normalized);
    return res;
}

std::pair<int, int> WindowsInputDriver::cursor_position() {
    POINT pt{};
    if (!GetCursorPos(&pt)) {
        return {0, 0};
    }
    return {static_cast<int>(pt.x), static_cast<int>(pt.y)};
}

InputActionResult WindowsInputDriver::draw_strokes(
    const std::vector<InterpolatedStroke>& strokes,
    double point_delay_ms,
    double stroke_delay_ms) {
    // Counts as 1 logical action in the 60s sliding-window rate limiter.
    if (auto gate = check_gates("draw_strokes")) {
        return *gate;
    }

    // UIPI check on first target coordinate if available.
    for (const auto& st : strokes) {
        if (!st.pre_clicks_screen.empty()) {
            const auto& pc = st.pre_clicks_screen.front();
            if (is_target_window_uipi_blocked(pc.first, pc.second)) {
                return make_uipi_blocked("draw_strokes");
            }
            break;
        }
        if (!st.screen_points.empty()) {
            const auto& pt = st.screen_points.front();
            if (is_target_window_uipi_blocked(pt.first, pt.second)) {
                return make_uipi_blocked("draw_strokes");
            }
            break;
        }
    }

    const auto t0 = std::chrono::steady_clock::now();
    HighResSleeper sleeper;
    int64_t total_points_emitted = 0;
    int64_t pre_clicks_executed = 0;

    for (size_t s_idx = 0; s_idx < strokes.size(); ++s_idx) {
        const auto& stroke = strokes[s_idx];

        if (abort_state_.is_aborted()) {
            return make_aborted("draw_strokes");
        }

        // Execute pre-clicks (e.g. color swatch / tool selection) with 25 ms settle.
        for (const auto& pc : stroke.pre_clicks_screen) {
            if (abort_state_.is_aborted()) {
                return make_aborted("draw_strokes");
            }
            DWORD last_err = 0;
            std::vector<INPUT> click_ev = {
                make_mouse_move_input(pc.first, pc.second),
                make_mouse_flag_input(MOUSEEVENTF_LEFTDOWN),
                make_mouse_flag_input(MOUSEEVENTF_LEFTUP),
            };
            if (!send_inputs(click_ev, &last_err)) {
                if (is_target_window_uipi_blocked(pc.first, pc.second)) {
                    return make_uipi_blocked("draw_strokes");
                }
                InputActionResult res;
                res.status = "error";
                res.action = "draw_strokes";
                res.error = "SendInput pre_click failed (last_error=" + std::to_string(last_err) + ")";
                res.is_error = true;
                return res;
            }
            ++pre_clicks_executed;

            if (abort_state_.wait_abortable(0.025)) {
                return make_aborted("draw_strokes");
            }
        }

        if (stroke.screen_points.empty()) {
            continue;
        }

        MouseButtonFlags mb{};
        if (!resolve_mouse_button(stroke.button, mb)) {
            InputActionResult res;
            res.status = "error";
            res.action = "draw_strokes";
            res.error = "Unsupported mouse button in stroke: " + stroke.button;
            res.is_error = true;
            return res;
        }

        if (abort_state_.is_aborted()) {
            return make_aborted("draw_strokes");
        }

        DWORD last_err = 0;
        const auto& p0 = stroke.screen_points.front();
        if (!send_inputs({make_mouse_move_input(p0.first, p0.second)}, &last_err)) {
            if (is_target_window_uipi_blocked(p0.first, p0.second)) {
                return make_uipi_blocked("draw_strokes");
            }
            InputActionResult res;
            res.status = "error";
            res.action = "draw_strokes";
            res.error = "SendInput stroke start move failed (last_error=" + std::to_string(last_err) + ")";
            res.is_error = true;
            return res;
        }

        {
            MouseButtonReleaseGuard guard(mb.up);
            guard.arm();
            if (!send_inputs({make_mouse_flag_input(mb.down)}, &last_err)) {
                InputActionResult res;
                res.status = "error";
                res.action = "draw_strokes";
                res.error = "SendInput stroke mouse down failed (last_error=" + std::to_string(last_err) + ")";
                res.is_error = true;
                return res;
            }
            ++total_points_emitted;

            for (size_t i = 1; i < stroke.screen_points.size(); ++i) {
                if (abort_state_.is_aborted()) {
                    guard.release();
                    return make_aborted("draw_strokes");
                }
                if (point_delay_ms > 0.0) {
                    sleeper.sleep_ms(point_delay_ms);
                }
                if (abort_state_.is_aborted()) {
                    guard.release();
                    return make_aborted("draw_strokes");
                }
                const auto& pt = stroke.screen_points[i];
                if (!send_inputs({make_mouse_move_input(pt.first, pt.second)}, &last_err)) {
                    guard.release();
                    InputActionResult res;
                    res.status = "error";
                    res.action = "draw_strokes";
                    res.error = "SendInput stroke move failed (last_error=" + std::to_string(last_err) + ")";
                    res.is_error = true;
                    return res;
                }
                ++total_points_emitted;
            }
            guard.release();
        }

        if (abort_state_.is_aborted()) {
            return make_aborted("draw_strokes");
        }

        if (s_idx + 1 < strokes.size() && stroke_delay_ms > 0.0) {
            sleeper.sleep_ms(stroke_delay_ms);
            if (abort_state_.is_aborted()) {
                return make_aborted("draw_strokes");
            }
        }
    }

    const double elapsed_ms = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - t0).count();

    InputActionResult res;
    res.status = "ok";
    res.action = "draw_strokes";
    res.details = JsonValue::make_object();
    res.details.set("status", "ok");
    res.details.set("action", "draw_strokes");
    res.details.set("stroke_count", static_cast<int64_t>(strokes.size()));
    res.details.set("total_points_emitted", total_points_emitted);
    res.details.set("pre_clicks_executed", pre_clicks_executed);
    res.details.set("elapsed_ms", elapsed_ms);
    return res;
}

// ============================================================================
// Factory
// ============================================================================

std::unique_ptr<IInputDriver> create_input_driver(const AppConfig& cfg, AbortState& abort_state) {
    if (cfg.input.dry_run || to_lower_trim(cfg.input.driver) == "dry_run") {
        return std::make_unique<DryRunInputDriver>(cfg, abort_state);
    }
    return std::make_unique<WindowsInputDriver>(cfg, abort_state);
}

} // namespace agy
