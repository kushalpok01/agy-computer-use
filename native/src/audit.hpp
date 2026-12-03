#pragma once

#include "json.hpp"

#include <cstdint>
#include <filesystem>
#include <functional>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <utility>

namespace agy {

struct FocusedFieldInfo {
    std::string window_title;
    std::string process_name;
    std::string control_class;
    std::string control_text;
    bool has_password_style = false;
    uint32_t password_char_code = 0;
};

FocusedFieldInfo inspect_focused_field();

std::pair<bool, std::string> detect_password_context(
    const FocusedFieldInfo* focused,
    std::string_view text = "");

class AuditLogger {
public:
    explicit AuditLogger(
        std::filesystem::path log_path,
        std::function<FocusedFieldInfo()> focused_provider = nullptr);

    void log_action(
        std::string_view tool,
        std::optional<std::string_view> app,
        const JsonValue& args,
        const JsonValue& result);

    const std::filesystem::path& log_path() const noexcept { return log_path_; }

private:
    FocusedFieldInfo safe_inspect_focused() const;

    std::filesystem::path log_path_;
    std::function<FocusedFieldInfo()> focused_provider_;
    std::mutex write_mutex_;
};

}  // namespace agy
