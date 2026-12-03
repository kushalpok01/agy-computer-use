#include "audit.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <fstream>
#include <unordered_set>
#include <vector>

namespace agy {
namespace {

std::string wide_to_utf8(std::wstring_view wide) {
    if (wide.empty()) {
        return {};
    }
    int needed = WideCharToMultiByte(
        CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) {
        return {};
    }
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(
        CP_UTF8, 0, wide.data(), static_cast<int>(wide.size()), out.data(), needed, nullptr, nullptr);
    return out;
}

std::string ascii_lower(std::string_view sv) {
    std::string out;
    out.reserve(sv.size());
    for (unsigned char c : sv) {
        out.push_back(static_cast<char>(std::tolower(c)));
    }
    return out;
}

bool is_ascii_alpha(char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z');
}

bool is_ascii_alnum_or_underscore(char c) {
    return is_ascii_alpha(c) || (c >= '0' && c <= '9') || c == '_';
}

bool is_ascii_upper_or_digit(char c) {
    return (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9');
}

bool is_word_boundary_before(std::string_view text, size_t pos) {
    return pos == 0 || !is_ascii_alnum_or_underscore(text[pos - 1]);
}

bool is_word_boundary_after(std::string_view text, size_t pos) {
    return pos >= text.size() || !is_ascii_alnum_or_underscore(text[pos]);
}

bool contains_ci_two_words_bounded(
    std::string_view lower_text,
    std::string_view w1,
    std::string_view w2) {
    size_t pos = 0;
    while ((pos = lower_text.find(w1, pos)) != std::string_view::npos) {
        const bool left_ok = (pos == 0) || !is_ascii_alpha(lower_text[pos - 1]);
        if (left_ok) {
            size_t p = pos + w1.size();
            size_t ws_count = 0;
            while (p < lower_text.size() && std::isspace(static_cast<unsigned char>(lower_text[p]))) {
                ++p;
                ++ws_count;
            }
            if (ws_count > 0 && lower_text.substr(p, w2.size()) == w2) {
                const size_t after = p + w2.size();
                if (after >= lower_text.size() || !is_ascii_alpha(lower_text[after])) {
                    return true;
                }
            }
        }
        ++pos;
    }
    return false;
}

bool contains_ci_word_alpha_bounded(std::string_view lower_text, std::string_view word) {
    size_t pos = 0;
    while ((pos = lower_text.find(word, pos)) != std::string_view::npos) {
        const bool left_ok = (pos == 0) || !is_ascii_alpha(lower_text[pos - 1]);
        const size_t after = pos + word.size();
        const bool right_ok = (after >= lower_text.size()) || !is_ascii_alpha(lower_text[after]);
        if (left_ok && right_ok) {
            return true;
        }
        ++pos;
    }
    return false;
}

bool contains_camelcase_pin(std::string_view raw_text) {
    size_t pos = 0;
    while ((pos = raw_text.find("Pin", pos)) != std::string_view::npos) {
        const bool left_ok = (pos == 0) || !is_ascii_alpha(raw_text[pos - 1]);
        const size_t after = pos + 3;
        const bool right_ok = after < raw_text.size() &&
                              (is_ascii_upper_or_digit(raw_text[after]) || raw_text[after] == '_');
        if (left_ok && right_ok) {
            return true;
        }
        ++pos;
    }
    return false;
}

std::string match_keyword_in_field(std::string_view raw_value) {
    if (raw_value.empty()) {
        return {};
    }
    const std::string lower = ascii_lower(raw_value);

    static constexpr std::array<std::string_view, 12> kSubstrings = {
        "1password",
        "bitwarden",
        "keepass",
        "lastpass",
        "dashlane",
        "keychain",
        "passcode",
        "passphrase",
        "password",
        "credential",
        "authenticate",
        "signin",
    };
    for (std::string_view kw : kSubstrings) {
        if (lower.find(kw) != std::string::npos) {
            return std::string(kw);
        }
    }

    if (contains_ci_two_words_bounded(lower, "windows", "security")) {
        return "windows security";
    }
    if (contains_ci_two_words_bounded(lower, "log", "in")) {
        return "log in";
    }
    if (contains_ci_two_words_bounded(lower, "sign", "in")) {
        return "sign in";
    }

    if (lower.find("login") != std::string::npos) return "login";
    if (lower.find("unlock") != std::string::npos) return "unlock";
    if (lower.find("vault") != std::string::npos) return "vault";

    if (contains_ci_word_alpha_bounded(lower, "sudo")) return "sudo";
    if (contains_ci_word_alpha_bounded(lower, "uac")) return "uac";
    if (contains_ci_word_alpha_bounded(lower, "pin") || contains_camelcase_pin(raw_value)) {
        return "pin";
    }
    return {};
}

std::string match_secret_token(std::string_view text) {
    if (text.empty()) {
        return {};
    }

    // \bghp_[A-Za-z0-9_]*
    for (size_t pos = 0; (pos = text.find("ghp_", pos)) != std::string_view::npos; ++pos) {
        if (is_word_boundary_before(text, pos)) {
            return "secret_token:ghp_";
        }
    }

    // \bgithub_pat_[A-Za-z0-9_]*
    for (size_t pos = 0; (pos = text.find("github_pat_", pos)) != std::string_view::npos; ++pos) {
        if (is_word_boundary_before(text, pos)) {
            return "secret_token:github_pat_";
        }
    }

    // \bsk-[A-Za-z0-9_-]*
    for (size_t pos = 0; (pos = text.find("sk-", pos)) != std::string_view::npos; ++pos) {
        if (is_word_boundary_before(text, pos)) {
            return "secret_token:sk-";
        }
    }

    // \bAKIA[0-9A-Z]{16}\b
    for (size_t pos = 0; (pos = text.find("AKIA", pos)) != std::string_view::npos; ++pos) {
        if (is_word_boundary_before(text, pos) && pos + 20 <= text.size()) {
            bool all_ok = true;
            for (size_t i = 4; i < 20; ++i) {
                if (!is_ascii_upper_or_digit(text[pos + i])) {
                    all_ok = false;
                    break;
                }
            }
            if (all_ok && is_word_boundary_after(text, pos + 20)) {
                return "secret_token:AKIA";
            }
        }
    }

    // \bAIza[0-9A-Za-z_-]{20,}
    for (size_t pos = 0; (pos = text.find("AIza", pos)) != std::string_view::npos; ++pos) {
        if (is_word_boundary_before(text, pos) && pos + 24 <= text.size()) {
            bool all_ok = true;
            for (size_t i = 4; i < 24; ++i) {
                const char c = text[pos + i];
                if (!is_ascii_alnum_or_underscore(c) && c != '-') {
                    all_ok = false;
                    break;
                }
            }
            if (all_ok) {
                return "secret_token:AIza";
            }
        }
    }

    // -----BEGIN .*PRIVATE KEY-----
    size_t begin_pos = text.find("-----BEGIN ");
    while (begin_pos != std::string_view::npos) {
        size_t line_end = text.find('\n', begin_pos);
        std::string_view segment = (line_end == std::string_view::npos)
                                       ? text.substr(begin_pos)
                                       : text.substr(begin_pos, line_end - begin_pos);
        if (segment.find("PRIVATE KEY-----") != std::string_view::npos) {
            return "secret_token:private_key";
        }
        begin_pos = text.find("-----BEGIN ", begin_pos + 1);
    }

    return {};
}

std::string get_window_text_utf8(HWND hwnd) {
    if (hwnd == nullptr) {
        return {};
    }
    const int len = GetWindowTextLengthW(hwnd);
    if (len <= 0) {
        return {};
    }
    std::wstring buf(static_cast<size_t>(len) + 1, L'\0');
    const int copied = GetWindowTextW(hwnd, buf.data(), len + 1);
    if (copied <= 0) {
        return {};
    }
    return wide_to_utf8(std::wstring_view(buf.data(), static_cast<size_t>(copied)));
}

std::string get_class_name_utf8(HWND hwnd) {
    if (hwnd == nullptr) {
        return {};
    }
    wchar_t buf[256] = {};
    const int copied = GetClassNameW(hwnd, buf, 256);
    if (copied <= 0) {
        return {};
    }
    return wide_to_utf8(std::wstring_view(buf, static_cast<size_t>(copied)));
}

std::string get_process_basename_utf8(DWORD pid) {
    if (pid == 0) {
        return {};
    }
    HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (proc == nullptr) {
        return {};
    }
    wchar_t path_buf[MAX_PATH * 2] = {};
    DWORD size = MAX_PATH * 2;
    std::string result;
    if (QueryFullProcessImageNameW(proc, 0, path_buf, &size) && size > 0) {
        std::wstring_view full(path_buf, size);
        size_t slash = full.find_last_of(L"\\/");
        std::wstring_view base = (slash == std::wstring_view::npos) ? full : full.substr(slash + 1);
        result = wide_to_utf8(base);
    }
    CloseHandle(proc);
    return result;
}

const std::unordered_set<std::string>& image_key_names() {
    static const std::unordered_set<std::string> kSet = {
        "image",
        "image_base64",
        "image_b64",
        "image_data",
        "screenshot_base64",
        "b64_image",
        "base64",
        "b64",
    };
    return kSet;
}

const std::unordered_set<std::string>& data_like_key_names() {
    static const std::unordered_set<std::string> kSet = {
        "data",
        "screenshot",
        "payload",
        "content_base64",
    };
    return kSet;
}

bool is_pure_base64(std::string_view s) {
    if (s.empty()) {
        return false;
    }
    for (unsigned char c : s) {
        const bool ok = (c >= 'A' && c <= 'Z') ||
                        (c >= 'a' && c <= 'z') ||
                        (c >= '0' && c <= '9') ||
                        c == '+' || c == '/' || c == '=' || c == '\r' || c == '\n';
        if (!ok) {
            return false;
        }
    }
    return true;
}

bool looks_like_base64_image(
    std::string_view value,
    std::string_view key_hint,
    bool is_image_item) {
    if (is_image_item) {
        return true;
    }
    if (value.rfind("data:image/", 0) == 0 && value.find(";base64,") != std::string_view::npos) {
        return true;
    }
    const std::string lower_key = ascii_lower(key_hint);
    if (image_key_names().count(lower_key) > 0) {
        return true;
    }
    if (value.size() >= 16 &&
        (value.rfind("iVBORw0KGgo", 0) == 0 ||
         value.rfind("/9j/", 0) == 0 ||
         value.rfind("UklGR", 0) == 0 ||
         value.rfind("R0lGOD", 0) == 0)) {
        return is_pure_base64(value);
    }
    if (data_like_key_names().count(lower_key) > 0 && value.size() >= 128) {
        return is_pure_base64(value);
    }
    if (value.size() >= 512 && is_pure_base64(value)) {
        return true;
    }
    return false;
}

JsonValue sanitize_json_value(
    const JsonValue& value,
    std::string_view key_hint = "",
    bool is_image_item = false) {
    if (value.is_string()) {
        const std::string& s = value.as_string();
        if (looks_like_base64_image(s, key_hint, is_image_item)) {
            return JsonValue("[BASE64_IMAGE_STRIPPED: len=" + std::to_string(s.size()) + "]");
        }
        return value;
    }
    if (value.is_object()) {
        const JsonValue* type_field = value.find("type");
        const bool dict_is_image = (type_field != nullptr && type_field->is_string() &&
                                    type_field->as_string() == "image");
        JsonValue out = JsonValue::make_object();
        for (const auto& [k, v] : value.as_object()) {
            out.set(k, sanitize_json_value(v, k, dict_is_image && k == "data"));
        }
        return out;
    }
    if (value.is_array()) {
        JsonValue out = JsonValue::make_array();
        out.as_array().reserve(value.as_array().size());
        for (const auto& item : value.as_array()) {
            out.as_array().push_back(sanitize_json_value(item));
        }
        return out;
    }
    return value;
}

JsonValue scrub_secret_from_json(
    const JsonValue& value,
    std::string_view secret,
    std::string_view replacement) {
    if (secret.empty()) {
        return value;
    }
    if (value.is_string()) {
        const std::string& s = value.as_string();
        if (s == secret) {
            return JsonValue(std::string(replacement));
        }
        if (secret.size() >= 3 && s.find(secret) != std::string::npos) {
            std::string replaced;
            size_t start = 0;
            size_t found = 0;
            while ((found = s.find(secret, start)) != std::string::npos) {
                replaced.append(s, start, found - start);
                replaced.append(replacement);
                start = found + secret.size();
            }
            replaced.append(s, start, s.size() - start);
            return JsonValue(std::move(replaced));
        }
        return value;
    }
    if (value.is_object()) {
        JsonValue out = JsonValue::make_object();
        for (const auto& [k, v] : value.as_object()) {
            out.set(k, scrub_secret_from_json(v, secret, replacement));
        }
        return out;
    }
    if (value.is_array()) {
        JsonValue out = JsonValue::make_array();
        out.as_array().reserve(value.as_array().size());
        for (const auto& item : value.as_array()) {
            out.as_array().push_back(scrub_secret_from_json(item, secret, replacement));
        }
        return out;
    }
    return value;
}

bool is_single_printable_char(const std::string& s) {
    return s.size() == 1 && std::isprint(static_cast<unsigned char>(s[0])) != 0;
}

}  // namespace

FocusedFieldInfo inspect_focused_field() {
    FocusedFieldInfo info;

    HWND hwnd_fg = GetForegroundWindow();
    if (hwnd_fg == nullptr) {
        return info;
    }

    info.window_title = get_window_text_utf8(hwnd_fg);

    DWORD pid = 0;
    const DWORD tid = GetWindowThreadProcessId(hwnd_fg, &pid);
    if (pid != 0) {
        info.process_name = get_process_basename_utf8(pid);
    }

    HWND hwnd_focus = nullptr;
    if (tid != 0) {
        GUITHREADINFO gui_info{};
        gui_info.cbSize = sizeof(GUITHREADINFO);
        if (GetGUIThreadInfo(tid, &gui_info)) {
            hwnd_focus = gui_info.hwndFocus;
        }
    }

    HWND hwnd_target = hwnd_focus != nullptr ? hwnd_focus : hwnd_fg;
    info.control_class = get_class_name_utf8(hwnd_target);

    if (hwnd_focus != nullptr) {
        const LONG style = GetWindowLongW(hwnd_focus, GWL_STYLE);
        info.has_password_style = (style & ES_PASSWORD) != 0;

        DWORD_PTR pw_result = 0;
        const LRESULT ok = SendMessageTimeoutW(
            hwnd_focus,
            EM_GETPASSWORDCHAR,
            0,
            0,
            SMTO_ABORTIFHUNG,
            100,
            &pw_result);
        if (ok != 0) {
            info.password_char_code = static_cast<uint32_t>(pw_result);
        }

        if (!info.has_password_style && info.password_char_code == 0 && hwnd_focus != hwnd_fg) {
            info.control_text = get_window_text_utf8(hwnd_focus);
        }
    }

    return info;
}

std::pair<bool, std::string> detect_password_context(
    const FocusedFieldInfo* focused,
    std::string_view text) {
    if (focused != nullptr) {
        if (focused->has_password_style) {
            return {true, "es_password_style"};
        }
        if (focused->password_char_code != 0) {
            return {true, "password_char_code:" + std::to_string(focused->password_char_code)};
        }

        const std::array<std::pair<std::string_view, std::string_view>, 4> fields = {{
            {"window_title", focused->window_title},
            {"process_name", focused->process_name},
            {"control_class", focused->control_class},
            {"control_text", focused->control_text},
        }};
        for (const auto& [field_name, field_value] : fields) {
            if (field_value.empty()) {
                continue;
            }
            const std::string matched = match_keyword_in_field(field_value);
            if (!matched.empty()) {
                return {true, std::string(field_name) + ":" + matched};
            }
        }
    }

    if (!text.empty()) {
        const std::string token_reason = match_secret_token(text);
        if (!token_reason.empty()) {
            return {true, token_reason};
        }
    }

    return {false, ""};
}

AuditLogger::AuditLogger(
    std::filesystem::path log_path,
    std::function<FocusedFieldInfo()> focused_provider)
    : log_path_(std::move(log_path)),
      focused_provider_(focused_provider ? std::move(focused_provider) : inspect_focused_field) {}

FocusedFieldInfo AuditLogger::safe_inspect_focused() const {
    try {
        return focused_provider_ ? focused_provider_() : FocusedFieldInfo{};
    } catch (...) {
        return FocusedFieldInfo{};
    }
}

void AuditLogger::log_action(
    std::string_view tool,
    std::optional<std::string_view> app,
    const JsonValue& args,
    const JsonValue& result) {
    JsonValue sanitized_args = sanitize_json_value(args);
    JsonValue sanitized_result = sanitize_json_value(result);

    bool redacted = false;
    std::string redaction_reason;

    struct PayloadRef {
        bool is_batch_step = false;
        size_t step_index = 0;
        std::string key;
        std::string value;
    };
    std::vector<PayloadRef> payloads;

    if (sanitized_args.is_object()) {
        if (const JsonValue* tv = sanitized_args.find("text"); tv != nullptr && tv->is_string()) {
            payloads.push_back({false, 0, "text", tv->as_string()});
        }
        for (const char* k : {"combo", "key"}) {
            if (const JsonValue* kv = sanitized_args.find(k);
                kv != nullptr && kv->is_string() && is_single_printable_char(kv->as_string())) {
                payloads.push_back({false, 0, k, kv->as_string()});
                break;
            }
        }
        if (const JsonValue* actions = sanitized_args.find("actions");
            actions != nullptr && actions->is_array()) {
            const auto& arr = actions->as_array();
            for (size_t idx = 0; idx < arr.size(); ++idx) {
                if (!arr[idx].is_object()) {
                    continue;
                }
                if (const JsonValue* tv = arr[idx].find("text"); tv != nullptr && tv->is_string()) {
                    payloads.push_back({true, idx, "text", tv->as_string()});
                }
                for (const char* k : {"combo", "key"}) {
                    if (const JsonValue* kv = arr[idx].find(k);
                        kv != nullptr && kv->is_string() && is_single_printable_char(kv->as_string())) {
                        payloads.push_back({true, idx, k, kv->as_string()});
                        break;
                    }
                }
            }
        }
    }

    if (!payloads.empty()) {
        const FocusedFieldInfo focused = safe_inspect_focused();
        for (const auto& item : payloads) {
            const auto [is_sensitive, reason] = detect_password_context(&focused, item.value);
            if (is_sensitive) {
                const std::string replacement =
                    "[REDACTED: len=" + std::to_string(item.value.size()) + "]";
                if (item.is_batch_step) {
                    if (sanitized_args.is_object() && sanitized_args.contains("actions")) {
                        JsonValue& actions_val = sanitized_args.at("actions");
                        if (actions_val.is_array() && item.step_index < actions_val.as_array().size()) {
                            JsonValue& step = actions_val.as_array()[item.step_index];
                            if (step.is_object()) {
                                step.set(item.key, replacement);
                            }
                        }
                    }
                } else if (sanitized_args.is_object()) {
                    sanitized_args.set(item.key, replacement);
                }

                sanitized_result = scrub_secret_from_json(sanitized_result, item.value, replacement);
                redacted = true;
                if (redaction_reason.empty()) {
                    redaction_reason = reason;
                }
            }
        }
    }

    JsonValue entry = JsonValue::make_object();
    entry.set("timestamp", utc_iso8601_now());
    if (app.has_value()) {
        entry.set("app", std::string(*app));
    } else {
        entry.set("app", JsonValue(nullptr));
    }
    entry.set("tool", std::string(tool));
    entry.set("args", std::move(sanitized_args));
    entry.set("result", std::move(sanitized_result));
    entry.set("redacted", redacted);
    if (redacted && !redaction_reason.empty()) {
        entry.set("redaction_reason", redaction_reason);
    } else {
        entry.set("redaction_reason", JsonValue(nullptr));
    }

    const std::string line = dump_json(entry) + "\n";

    std::lock_guard<std::mutex> lock(write_mutex_);
    if (log_path_.has_parent_path()) {
        std::error_code ec;
        std::filesystem::create_directories(log_path_.parent_path(), ec);
    }
    std::ofstream out(log_path_, std::ios::binary | std::ios::app);
    if (out.is_open()) {
        out.write(line.data(), static_cast<std::streamsize>(line.size()));
        out.flush();
    }
}

}  // namespace agy
