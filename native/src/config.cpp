#include "config.hpp"

#include <algorithm>
#include <cctype>
#include <charconv>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <stdexcept>
#include <string_view>

#if defined(_WIN32)
#include <windows.h>
#endif

namespace agy {

namespace {

std::string trim_copy(std::string_view sv) {
    size_t start = 0;
    while (start < sv.size() && std::isspace(static_cast<unsigned char>(sv[start]))) {
        ++start;
    }
    size_t end = sv.size();
    while (end > start && std::isspace(static_cast<unsigned char>(sv[end - 1]))) {
        --end;
    }
    return std::string(sv.substr(start, end - start));
}

std::string strip_toml_comment(std::string_view line) {
    bool in_double = false;
    bool in_single = false;
    bool escaped = false;
    for (size_t i = 0; i < line.size(); ++i) {
        char c = line[i];
        if (in_double) {
            if (escaped) {
                escaped = false;
            } else if (c == '\\') {
                escaped = true;
            } else if (c == '"') {
                in_double = false;
            }
        } else if (in_single) {
            if (c == '\'') {
                in_single = false;
            }
        } else {
            if (c == '"') {
                in_double = true;
            } else if (c == '\'') {
                in_single = true;
            } else if (c == '#') {
                return std::string(line.substr(0, i));
            }
        }
    }
    return std::string(line);
}

std::string to_upper_ascii(std::string s) {
    for (char& c : s) {
        if (c >= 'a' && c <= 'z') {
            c = static_cast<char>(c - 'a' + 'A');
        }
    }
    return s;
}

std::string parse_toml_string(std::string_view raw) {
    std::string s = trim_copy(raw);
    if (s.size() >= 2 && s.front() == '"' && s.back() == '"') {
        std::string out;
        out.reserve(s.size() - 2);
        for (size_t i = 1; i + 1 < s.size(); ++i) {
            char c = s[i];
            if (c == '\\' && i + 2 < s.size()) {
                char next = s[++i];
                switch (next) {
                    case '"':
                        out.push_back('"');
                        break;
                    case '\\':
                        out.push_back('\\');
                        break;
                    case 'n':
                        out.push_back('\n');
                        break;
                    case 'r':
                        out.push_back('\r');
                        break;
                    case 't':
                        out.push_back('\t');
                        break;
                    case 'b':
                        out.push_back('\b');
                        break;
                    case 'f':
                        out.push_back('\f');
                        break;
                    default:
                        out.push_back(next);
                        break;
                }
            } else {
                out.push_back(c);
            }
        }
        return out;
    }
    if (s.size() >= 2 && s.front() == '\'' && s.back() == '\'') {
        return s.substr(1, s.size() - 2);
    }
    return s;
}

int parse_toml_int(std::string_view raw) {
    std::string s = trim_copy(raw);
    // Allow TOML underscore separators in numbers.
    s.erase(std::remove(s.begin(), s.end(), '_'), s.end());
    int value = 0;
    auto res = std::from_chars(s.data(), s.data() + s.size(), value);
    if (res.ec != std::errc() || res.ptr != s.data() + s.size()) {
        throw std::runtime_error("Invalid integer in config.toml: " + s);
    }
    return value;
}

double parse_toml_double(std::string_view raw) {
    std::string s = trim_copy(raw);
    s.erase(std::remove(s.begin(), s.end(), '_'), s.end());
    double value = 0.0;
    auto res = std::from_chars(s.data(), s.data() + s.size(), value);
    if (res.ec != std::errc() || res.ptr != s.data() + s.size()) {
        throw std::runtime_error("Invalid float in config.toml: " + s);
    }
    return value;
}

bool parse_toml_bool(std::string_view raw) {
    std::string s = trim_copy(raw);
    if (s == "true") {
        return true;
    }
    if (s == "false") {
        return false;
    }
    throw std::runtime_error("Invalid boolean in config.toml: " + s);
}

std::vector<std::string> parse_toml_string_array(std::string_view raw) {
    std::string s = trim_copy(raw);
    if (s.size() < 2 || s.front() != '[' || s.back() != ']') {
        throw std::runtime_error("Invalid array in config.toml: " + s);
    }
    std::string_view inner(s.data() + 1, s.size() - 2);
    std::vector<std::string> items;

    size_t i = 0;
    while (i < inner.size()) {
        while (i < inner.size() &&
               (std::isspace(static_cast<unsigned char>(inner[i])) || inner[i] == ',')) {
            ++i;
        }
        if (i >= inner.size()) {
            break;
        }
        char quote = inner[i];
        if (quote == '"' || quote == '\'') {
            size_t start = i++;
            bool escaped = false;
            while (i < inner.size()) {
                char c = inner[i++];
                if (quote == '"') {
                    if (escaped) {
                        escaped = false;
                    } else if (c == '\\') {
                        escaped = true;
                    } else if (c == '"') {
                        break;
                    }
                } else if (c == '\'') {
                    break;
                }
            }
            items.push_back(parse_toml_string(inner.substr(start, i - start)));
        } else {
            size_t start = i;
            while (i < inner.size() && inner[i] != ',') {
                ++i;
            }
            std::string item = trim_copy(inner.substr(start, i - start));
            if (!item.empty()) {
                items.push_back(std::move(item));
            }
        }
    }
    return items;
}

bool array_is_balanced(std::string_view sv) {
    int depth = 0;
    bool in_double = false;
    bool in_single = false;
    bool escaped = false;
    for (char c : sv) {
        if (in_double) {
            if (escaped) {
                escaped = false;
            } else if (c == '\\') {
                escaped = true;
            } else if (c == '"') {
                in_double = false;
            }
        } else if (in_single) {
            if (c == '\'') {
                in_single = false;
            }
        } else {
            if (c == '"') {
                in_double = true;
            } else if (c == '\'') {
                in_single = true;
            } else if (c == '[') {
                ++depth;
            } else if (c == ']') {
                --depth;
            }
        }
    }
    return depth <= 0 && !in_double && !in_single;
}

std::filesystem::path get_executable_dir() {
#if defined(_WIN32)
    std::wstring buf(MAX_PATH, L'\0');
    while (true) {
        DWORD len = GetModuleFileNameW(nullptr, buf.data(), static_cast<DWORD>(buf.size()));
        if (len == 0) {
            return std::filesystem::current_path();
        }
        if (len < buf.size()) {
            buf.resize(len);
            return std::filesystem::path(buf).parent_path();
        }
        buf.resize(buf.size() * 2);
    }
#else
    return std::filesystem::current_path();
#endif
}

std::string get_env_string(const char* name) {
#if defined(_WIN32)
    DWORD needed = GetEnvironmentVariableA(name, nullptr, 0);
    if (needed == 0) {
        return {};
    }
    std::string value(needed - 1, '\0');
    GetEnvironmentVariableA(name, value.data(), needed);
    return value;
#else
    const char* v = std::getenv(name);
    return v ? std::string(v) : std::string();
#endif
}

std::filesystem::path find_config_path(const std::string& explicit_path) {
    std::error_code ec;
    if (!explicit_path.empty()) {
        return std::filesystem::path(explicit_path);
    }

    std::string env_path = trim_copy(get_env_string("AGY_CU_CONFIG"));
    if (!env_path.empty()) {
        return std::filesystem::path(env_path);
    }

    std::filesystem::path cwd = std::filesystem::current_path(ec);
    std::filesystem::path exe_dir = get_executable_dir();

    std::vector<std::filesystem::path> candidates = {
        cwd / "agy_computer_use" / "config.toml",
        exe_dir / ".." / "agy_computer_use" / "config.toml",
        cwd / "config.toml",
    };

    for (const auto& candidate : candidates) {
        if (std::filesystem::exists(candidate, ec) &&
            std::filesystem::is_regular_file(candidate, ec)) {
            return std::filesystem::weakly_canonical(candidate, ec);
        }
    }
    return {};
}

void apply_kv(
    AppConfig& cfg,
    const std::string& section,
    const std::string& key,
    const std::string& value) {
    if (section == "capture") {
        if (key == "max_long_edge") {
            cfg.capture.max_long_edge = parse_toml_int(value);
        } else if (key == "coordinate_mode") {
            cfg.capture.coordinate_mode = parse_toml_string(value);
        } else if (key == "image_format") {
            cfg.capture.image_format = to_upper_ascii(trim_copy(parse_toml_string(value)));
        } else if (key == "jpeg_quality") {
            cfg.capture.jpeg_quality = parse_toml_int(value);
        } else if (key == "monitor_index") {
            cfg.capture.monitor_index = parse_toml_int(value);
        } else if (key == "always_exclude_processes") {
            cfg.capture.always_exclude_processes = parse_toml_string_array(value);
        }
    } else if (section == "safety") {
        if (key == "killswitch_key") {
            cfg.safety.killswitch_key = parse_toml_string(value);
        } else if (key == "killswitch_secondary_combo") {
            cfg.safety.killswitch_secondary_combo = parse_toml_string(value);
        } else if (key == "max_actions_per_minute") {
            cfg.safety.max_actions_per_minute = parse_toml_int(value);
        } else if (key == "max_approval_prompts_per_minute") {
            cfg.safety.max_approval_prompts_per_minute = parse_toml_int(value);
        } else if (key == "max_actions_without_change") {
            cfg.safety.max_actions_without_change = parse_toml_int(value);
        } else if (key == "window_isolation_mode") {
            cfg.safety.window_isolation_mode = parse_toml_string(value);
        } else if (key == "lock_file") {
            cfg.safety.lock_file = parse_toml_string(value);
        } else if (key == "lock_heartbeat_seconds") {
            cfg.safety.lock_heartbeat_seconds = parse_toml_double(value);
        } else if (key == "lock_stale_seconds") {
            cfg.safety.lock_stale_seconds = parse_toml_double(value);
        } else if (key == "auto_prompt_on_first_action") {
            cfg.safety.auto_prompt_on_first_action = parse_toml_bool(value);
        } else if (key == "abort_reset_token_file") {
            cfg.safety.abort_reset_token_file = parse_toml_string(value);
        } else if (key == "audit_log_path") {
            cfg.safety.audit_log_path = parse_toml_string(value);
        } else if (key == "startup_log_path") {
            cfg.safety.startup_log_path = parse_toml_string(value);
        }
    } else if (section == "input") {
        if (key == "driver") {
            cfg.input.driver = parse_toml_string(value);
        } else if (key == "dry_run") {
            cfg.input.dry_run = parse_toml_bool(value);
        } else if (key == "allow_unapproved") {
            cfg.input.allow_unapproved = parse_toml_bool(value);
        } else if (key == "move_duration") {
            cfg.input.move_duration = parse_toml_double(value);
        } else if (key == "drag_duration") {
            cfg.input.drag_duration = parse_toml_double(value);
        } else if (key == "drag_steps") {
            cfg.input.drag_steps = parse_toml_int(value);
        } else if (key == "type_chunk_size") {
            cfg.input.type_chunk_size = parse_toml_int(value);
        } else if (key == "type_chunk_delay") {
            cfg.input.type_chunk_delay = parse_toml_double(value);
        } else if (key == "post_action_delay") {
            cfg.input.post_action_delay = parse_toml_double(value);
        } else if (key == "batch_step_delay") {
            cfg.input.batch_step_delay = parse_toml_double(value);
        }
    } else if (section == "debug") {
        if (key == "save_screenshots") {
            cfg.debug.save_screenshots = parse_toml_bool(value);
        } else if (key == "screenshots_dir") {
            cfg.debug.screenshots_dir = parse_toml_string(value);
        }
    }
}

}  // namespace

AppConfig load_config(const std::string& explicit_path) {
    AppConfig cfg;
    std::error_code ec;
    cfg.project_root = std::filesystem::current_path(ec);

    std::filesystem::path config_path = find_config_path(explicit_path);
    if (config_path.empty()) {
        return cfg;
    }

    std::ifstream in(config_path, std::ios::binary);
    if (!in.is_open()) {
        throw std::runtime_error("Failed to open config file: " + config_path.string());
    }

    std::filesystem::path abs_cfg = std::filesystem::weakly_canonical(config_path, ec);
    if (ec) {
        abs_cfg = config_path;
    }
    std::filesystem::path parent = abs_cfg.parent_path();
    if (parent.filename() == "agy_computer_use" && parent.has_parent_path()) {
        cfg.project_root = parent.parent_path();
    } else if (!parent.empty()) {
        cfg.project_root = parent;
    }

    std::string section;
    std::string line;
    bool first_line = true;

    while (std::getline(in, line)) {
        if (first_line) {
            first_line = false;
            // Strip UTF-8 BOM if present.
            if (line.size() >= 3 &&
                static_cast<unsigned char>(line[0]) == 0xEF &&
                static_cast<unsigned char>(line[1]) == 0xBB &&
                static_cast<unsigned char>(line[2]) == 0xBF) {
                line.erase(0, 3);
            }
        }

        std::string cleaned = trim_copy(strip_toml_comment(line));
        if (cleaned.empty()) {
            continue;
        }

        if (cleaned.front() == '[' && cleaned.back() == ']') {
            section = trim_copy(std::string_view(cleaned).substr(1, cleaned.size() - 2));
            continue;
        }

        size_t eq = cleaned.find('=');
        if (eq == std::string::npos) {
            continue;
        }

        std::string key = trim_copy(std::string_view(cleaned).substr(0, eq));
        std::string value = trim_copy(std::string_view(cleaned).substr(eq + 1));

        // Handle multi-line arrays like always_exclude_processes = [\n ... \n]
        if (!value.empty() && value.front() == '[' && !array_is_balanced(value)) {
            std::string next_line;
            while (std::getline(in, next_line)) {
                std::string part = trim_copy(strip_toml_comment(next_line));
                if (!part.empty()) {
                    value.push_back(' ');
                    value += part;
                }
                if (array_is_balanced(value)) {
                    break;
                }
            }
        }

        apply_kv(cfg, section, key, value);
    }

    return cfg;
}

std::filesystem::path resolve_project_path(
    const AppConfig& cfg,
    const std::string& rel_or_abs) {
    std::filesystem::path p(rel_or_abs);
    if (p.is_absolute()) {
        return p;
    }
    return cfg.project_root / p;
}

}  // namespace agy
