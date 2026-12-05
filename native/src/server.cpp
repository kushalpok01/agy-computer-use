#include "server.hpp"

#include <windows.h>
#include <shellapi.h>

#include <algorithm>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <stdexcept>
#include <unordered_set>

namespace agy {
namespace {

bool is_finite_number(const JsonValue& v) {
    if (v.is_int()) return true;
    if (v.is_double()) return std::isfinite(v.as_double());
    return false;
}

bool is_valid_button(std::string_view b) {
    return b == "left" || b == "right" || b == "middle";
}

bool is_valid_tier(std::string_view t) {
    return t == "view_only" || t == "click_only" || t == "full";
}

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

bool check_allowed_keys(
    const JsonValue& obj,
    const std::unordered_set<std::string_view>& allowed,
    std::string& error_out) {
    if (!obj.is_object()) {
        error_out = "arguments must be a JSON object";
        return false;
    }
    for (const auto& [k, _] : obj.as_object()) {
        if (allowed.find(k) == allowed.end()) {
            error_out = "Unexpected field '" + k + "'";
            return false;
        }
    }
    return true;
}

bool extract_required_double(
    const JsonValue& obj,
    std::string_view key,
    double& out,
    std::string& error_out) {
    const JsonValue* v = obj.find(key);
    if (!v || !is_finite_number(*v)) {
        error_out = "Field '" + std::string(key) + "' must be a finite number";
        return false;
    }
    out = v->as_double();
    return true;
}

bool extract_optional_bool(
    const JsonValue& obj,
    std::string_view key,
    bool default_val,
    bool& out,
    std::string& error_out) {
    const JsonValue* v = obj.find(key);
    if (!v) {
        out = default_val;
        return true;
    }
    if (!v->is_bool()) {
        error_out = "Field '" + std::string(key) + "' must be a boolean";
        return false;
    }
    out = v->as_bool();
    return true;
}

bool extract_optional_int(
    const JsonValue& obj,
    std::string_view key,
    int default_val,
    int& out,
    std::string& error_out) {
    const JsonValue* v = obj.find(key);
    if (!v || v->is_null()) {
        out = default_val;
        return true;
    }
    if (!v->is_int()) {
        error_out = "Field '" + std::string(key) + "' must be an integer";
        return false;
    }
    out = static_cast<int>(v->as_int());
    return true;
}

bool extract_optional_button(
    const JsonValue& obj,
    std::string_view key,
    std::string& out,
    std::string& error_out) {
    const JsonValue* v = obj.find(key);
    if (!v) {
        out = "left";
        return true;
    }
    if (!v->is_string() || !is_valid_button(v->as_string())) {
        error_out = "Field '" + std::string(key) + "' must be 'left', 'right', or 'middle'";
        return false;
    }
    out = v->as_string();
    return true;
}

bool extract_point_pair(
    const JsonValue& pt,
    std::pair<double, double>& out,
    std::string& error_out) {
    if (pt.is_array()) {
        const auto& arr = pt.as_array();
        if (arr.size() != 2 || !is_finite_number(arr[0]) || !is_finite_number(arr[1])) {
            error_out = "Point array must have exactly 2 finite numbers [x, y]";
            return false;
        }
        out = {arr[0].as_double(), arr[1].as_double()};
        return true;
    }
    if (pt.is_object()) {
        static const std::unordered_set<std::string_view> kPtKeys = {"x", "y"};
        if (!check_allowed_keys(pt, kPtKeys, error_out)) {
            return false;
        }
        double x = 0.0;
        double y = 0.0;
        if (!extract_required_double(pt, "x", x, error_out) ||
            !extract_required_double(pt, "y", y, error_out)) {
            return false;
        }
        out = {x, y};
        return true;
    }
    error_out = "Point must be [x, y] or {\"x\": x, \"y\": y}";
    return false;
}

JsonValue make_schema_object(
    JsonValue properties,
    std::vector<std::string> required = {}) {
    JsonValue schema = JsonValue::make_object();
    schema.set("type", "object");
    schema.set("properties", std::move(properties));
    if (!required.empty()) {
        JsonValue req = JsonValue::make_array();
        for (auto& r : required) {
            req.push_back(std::move(r));
        }
        schema.set("required", std::move(req));
    }
    schema.set("additionalProperties", false);
    return schema;
}

JsonValue schema_type(std::string_view t, std::string_view desc = "") {
    JsonValue s = JsonValue::make_object();
    s.set("type", std::string(t));
    if (!desc.empty()) {
        s.set("description", std::string(desc));
    }
    return s;
}

JsonValue schema_button() {
    JsonValue s = JsonValue::make_object();
    s.set("type", "string");
    JsonValue en = JsonValue::make_array();
    en.push_back("left");
    en.push_back("right");
    en.push_back("middle");
    s.set("enum", std::move(en));
    s.set("default", "left");
    return s;
}

JsonValue schema_include_screenshot() {
    JsonValue s = JsonValue::make_object();
    s.set("type", "boolean");
    s.set("default", true);
    return s;
}

JsonValue make_jsonrpc_result(const JsonValue& id, JsonValue result) {
    JsonValue resp = JsonValue::make_object();
    resp.set("jsonrpc", "2.0");
    resp.set("id", id);
    resp.set("result", std::move(result));
    return resp;
}

JsonValue make_jsonrpc_error(const JsonValue& id, int code, std::string_view message) {
    JsonValue err = JsonValue::make_object();
    err.set("code", code);
    err.set("message", std::string(message));
    JsonValue resp = JsonValue::make_object();
    resp.set("jsonrpc", "2.0");
    resp.set("id", id);
    resp.set("error", std::move(err));
    return resp;
}

bool is_current_process_elevated() {
    HANDLE token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &token)) {
        return false;
    }
    TOKEN_ELEVATION elevation{};
    DWORD ret_len = 0;
    BOOL ok = GetTokenInformation(
        token, TokenElevation, &elevation, sizeof(elevation), &ret_len);
    CloseHandle(token);
    return ok && elevation.TokenIsElevated != 0;
}

std::string get_executable_path_utf8() {
    wchar_t buf[MAX_PATH]{};
    DWORD len = GetModuleFileNameW(nullptr, buf, MAX_PATH);
    if (len == 0) {
        return {};
    }
    int needed = WideCharToMultiByte(CP_UTF8, 0, buf, static_cast<int>(len), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) {
        return {};
    }
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, buf, static_cast<int>(len), out.data(), needed, nullptr, nullptr);
    return out;
}

std::string get_env_utf8(const char* name) {
    char* val = nullptr;
    size_t len = 0;
    if (_dupenv_s(&val, &len, name) != 0 || val == nullptr) {
        return {};
    }
    std::string out(val);
    std::free(val);
    return out;
}

std::wstring utf8_to_wide_local(std::string_view utf8) {
    if (utf8.empty()) {
        return {};
    }
    int needed = MultiByteToWideChar(
        CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), nullptr, 0);
    if (needed <= 0) {
        return {};
    }
    std::wstring out(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(
        CP_UTF8, 0, utf8.data(), static_cast<int>(utf8.size()), out.data(), needed);
    return out;
}

std::string ascii_lower_local(std::string_view sv) {
    std::string out;
    out.reserve(sv.size());
    for (unsigned char c : sv) {
        out.push_back(static_cast<char>(std::tolower(c)));
    }
    return out;
}

std::string extract_basename_key(std::string_view target) {
    std::string s = trim_copy(target);
    if (s.size() >= 2 && s.front() == '"' && s.back() == '"') {
        s = trim_copy(std::string_view(s).substr(1, s.size() - 2));
    }
    size_t sep = s.find_last_of("\\/");
    if (sep != std::string::npos) {
        s = s.substr(sep + 1);
    }
    return normalize_app_key(s);
}

bool launch_via_shell_execute(
    const std::string& target,
    const std::string& args,
    std::string& error_out) {
    const std::string desktop = ascii_lower_local(get_current_desktop_name());
    if (desktop != "default") {
        error_out = "Cannot launch GUI application on non-interactive desktop '" + desktop +
                    "' (expected 'Default').";
        return false;
    }

    const std::wstring wtarget = utf8_to_wide_local(target);
    const std::wstring wargs = utf8_to_wide_local(args);
    if (wtarget.empty()) {
        error_out = "Empty launch target";
        return false;
    }

    SHELLEXECUTEINFOW sei{};
    sei.cbSize = sizeof(sei);
    sei.fMask = SEE_MASK_FLAG_NO_UI | SEE_MASK_NOCLOSEPROCESS;
    sei.lpVerb = L"open";
    sei.lpFile = wtarget.c_str();
    sei.lpParameters = wargs.empty() ? nullptr : wargs.c_str();
    sei.nShow = SW_SHOWNORMAL;

    if (!ShellExecuteExW(&sei)) {
        const DWORD err = GetLastError();
        error_out = "ShellExecuteExW failed for '" + target + "' (Win32 error " +
                    std::to_string(err) + ").";
        return false;
    }
    if (sei.hProcess != nullptr) {
        CloseHandle(sei.hProcess);
    }
    AllowSetForegroundWindow(ASFW_ANY);
    return true;
}

}  // namespace

JsonValue ToolResult::to_mcp_result() const {
    JsonValue content = JsonValue::make_array();
    JsonValue text_item = JsonValue::make_object();
    text_item.set("type", "text");
    text_item.set("text", dump_json(payload));
    content.push_back(std::move(text_item));

    if (image_base64.has_value() && image_mime_type.has_value()) {
        JsonValue img_item = JsonValue::make_object();
        img_item.set("type", "image");
        img_item.set("data", *image_base64);
        img_item.set("mimeType", *image_mime_type);
        content.push_back(std::move(img_item));
    }

    JsonValue res = JsonValue::make_object();
    res.set("content", std::move(content));
    res.set("structuredContent", payload);
    res.set("isError", is_error);
    return res;
}

ComputerUseService::ComputerUseService(AppConfig config, ServiceDependencies deps)
    : config_(std::move(config)),
      enforce_lock_(deps.enforce_lock),
      active_mapper_(std::move(deps.active_mapper)) {
    killswitch_ = std::make_unique<KillSwitch>(
        abort_state_,
        config_.safety.killswitch_key,
        config_.safety.killswitch_secondary_combo,
        deps.release_hardware_inputs);

    if (deps.capture) {
        capture_ = std::move(deps.capture);
    } else {
        capture_ = std::make_unique<ScreenCapture>(
            parse_coordinate_mode(config_.capture.coordinate_mode),
            config_.capture.max_long_edge,
            config_.capture.image_format,
            config_.capture.jpeg_quality,
            config_.capture.monitor_index);
    }

    if (deps.driver) {
        driver_ = std::move(deps.driver);
    } else {
        driver_ = create_input_driver(config_, abort_state_);
    }

    if (deps.approval_manager) {
        approval_manager_ = std::move(deps.approval_manager);
    } else {
        approval_manager_ = std::make_unique<ApprovalManager>(
            config_.capture.always_exclude_processes,
            config_.safety.auto_prompt_on_first_action,
            config_.safety.max_approval_prompts_per_minute);
    }

    if (deps.window_isolator) {
        window_isolator_ = std::move(deps.window_isolator);
    } else {
        window_isolator_ = std::make_unique<WindowIsolator>(
            *approval_manager_,
            config_.safety.window_isolation_mode);
    }

    if (deps.session_lock) {
        session_lock_ = std::move(deps.session_lock);
    } else {
        session_lock_ = std::make_unique<SessionLock>(
            config_.safety.lock_file,
            config_.safety.lock_heartbeat_seconds,
            config_.safety.lock_stale_seconds);
    }

    if (deps.audit_logger) {
        audit_logger_ = std::move(deps.audit_logger);
    } else {
        audit_logger_ = std::make_unique<AuditLogger>(
            resolve_project_path(config_, config_.safety.audit_log_path));
    }

    const bool has_custom_windows_provider = static_cast<bool>(deps.windows_provider);
    if (deps.windows_provider) {
        windows_provider_ = std::move(deps.windows_provider);
    } else {
        windows_provider_ = []() { return list_visible_windows(); };
    }

    if (deps.app_windows_provider) {
        app_windows_provider_ = std::move(deps.app_windows_provider);
    } else if (has_custom_windows_provider) {
        app_windows_provider_ = [this](bool include_minimized) {
            auto all = windows_provider_();
            if (include_minimized) {
                return all;
            }
            std::vector<WindowRect> visible;
            visible.reserve(all.size());
            for (auto& w : all) {
                if (!w.minimized) {
                    visible.push_back(std::move(w));
                }
            }
            return visible;
        };
    } else {
        app_windows_provider_ = [](bool include_minimized) {
            return list_app_windows(include_minimized);
        };
    }

    if (deps.foreground_hwnd_provider) {
        foreground_hwnd_provider_ = std::move(deps.foreground_hwnd_provider);
    } else {
        foreground_hwnd_provider_ = []() -> uint64_t {
            return reinterpret_cast<uint64_t>(GetForegroundWindow());
        };
    }

    if (deps.foreground_restore_fn) {
        foreground_restore_fn_ = std::move(deps.foreground_restore_fn);
    } else {
        foreground_restore_fn_ = [](uint64_t hwnd) {
            return bring_window_to_foreground(hwnd);
        };
    }

    if (deps.launch_fn) {
        launch_fn_ = std::move(deps.launch_fn);
    } else {
        launch_fn_ = launch_via_shell_execute;
    }

    abort_state_.register_release_callback([this]() {
        if (session_lock_) {
            session_lock_->release();
        }
    });
    abort_state_.register_release_callback([this]() {
        if (window_isolator_) {
            window_isolator_->restore_hidden_windows(!config_.input.dry_run);
        }
    });
}

ComputerUseService::~ComputerUseService() {
    if (killswitch_) {
        killswitch_->stop();
    }
}

std::string ComputerUseService::coordinate_notice() const {
    if (config_.capture.coordinate_mode == "normalized_1000") {
        return "Coordinates are on the normalized 0-1000 grid, origin top-left (0, 0).";
    }
    return "Coordinates are in downscaled image pixels, origin top-left (0, 0).";
}

std::string ComputerUseService::tool_description(std::string_view summary) const {
    return std::string(summary) + " " + coordinate_notice() + " " + std::string(SECURITY_NOTICE);
}

std::vector<WindowRect> ComputerUseService::get_windows() const {
    return windows_provider_();
}

std::vector<WindowRect> ComputerUseService::get_app_windows(bool include_minimized) const {
    return app_windows_provider_(include_minimized);
}

CoordinateMapper ComputerUseService::ensure_mapper() {
    if (active_mapper_.has_value()) {
        return *active_mapper_;
    }
    DisplayGeometry geom = capture_->get_geometry();
    active_mapper_.emplace(
        geom,
        parse_coordinate_mode(config_.capture.coordinate_mode),
        config_.capture.max_long_edge);
    return *active_mapper_;
}

CaptureResult ComputerUseService::capture_isolated(const std::vector<WindowRect>* windows) {
    std::vector<WindowRect> owned_windows;
    const std::vector<WindowRect>* win_ptr = windows;
    if (!win_ptr) {
        owned_windows = get_windows();
        win_ptr = &owned_windows;
    }
    auto excluded = window_isolator_->excluded_hwnds_for_capture(*win_ptr);
    return capture_->capture(excluded, win_ptr);
}

std::pair<JsonValue, std::pair<std::string, std::string>>
ComputerUseService::build_capture_payload(const CaptureResult& cap, std::string_view tool) {
    active_mapper_ = cap.mapper;
    JsonValue meta = cap.metadata.is_object() ? cap.metadata : JsonValue::make_object();
    meta.set("data_classification", std::string(DATA_CLASSIFICATION_UNTRUSTED));

    if (config_.debug.save_screenshots) {
        std::string ext = (cap.mime_type == "image/jpeg") ? "jpg" : "png";
        std::string stamp = utc_iso8601_now();
        for (char& c : stamp) {
            if (c == ':' || c == '-') c = '_';
        }
        std::string safe_tool;
        for (char c : tool) {
            if (std::isalnum(static_cast<unsigned char>(c)) || c == '-' || c == '_') {
                safe_tool.push_back(c);
            } else {
                safe_tool.push_back('_');
            }
        }
        if (safe_tool.empty()) safe_tool = "capture";
        auto out_dir = resolve_project_path(config_, config_.debug.screenshots_dir);
        std::error_code ec;
        std::filesystem::create_directories(out_dir, ec);
        auto out_path = out_dir / (stamp + "_" + safe_tool + "." + ext);
        std::ofstream ofs(out_path, std::ios::binary);
        if (ofs) {
            ofs.write(reinterpret_cast<const char*>(cap.image_bytes.data()),
                      static_cast<std::streamsize>(cap.image_bytes.size()));
            meta.set("saved_screenshot_path", out_path.string());
        }
    }

    std::string b64 = base64_encode(cap.image_bytes);
    return {std::move(meta), {std::move(b64), cap.mime_type}};
}

std::pair<bool, int> ComputerUseService::update_screen_change_state(
    const std::vector<uint8_t>& image_bytes,
    bool increment_on_unchanged) {
    std::string digest = sha256_hex(image_bytes.data(), image_bytes.size());
    bool changed = last_screenshot_digest_.empty() || digest != last_screenshot_digest_;
    if (changed) {
        consecutive_unchanged_actions_ = 0;
    } else if (increment_on_unchanged) {
        ++consecutive_unchanged_actions_;
    }
    last_screenshot_digest_ = std::move(digest);
    return {changed, consecutive_unchanged_actions_};
}

ToolResult ComputerUseService::finalize_tool(
    std::string_view tool,
    std::optional<std::string_view> app,
    const JsonValue& args,
    JsonValue payload,
    std::optional<std::pair<std::string, std::string>> image,
    bool is_error) {
    audit_logger_->log_action(tool, app, args, payload);
    ToolResult res;
    res.payload = std::move(payload);
    if (image.has_value()) {
        res.image_base64 = std::move(image->first);
        res.image_mime_type = std::move(image->second);
    }
    res.is_error = is_error;
    return res;
}

ToolResult ComputerUseService::aborted_response(
    std::string_view tool,
    const JsonValue& args,
    std::optional<std::string_view> app,
    const JsonValue* details) {
    JsonValue payload = (details && details->is_object())
                            ? *details
                            : abort_state_.aborted_result();
    payload.set("status", "aborted_by_user");
    return finalize_tool(tool, app, args, std::move(payload), std::nullopt, true);
}

ToolResult ComputerUseService::validation_error(
    std::string_view tool,
    const JsonValue& args,
    std::string_view message) {
    JsonValue payload = JsonValue::make_object();
    payload.set("status", "validation_error");
    payload.set("error", std::string(message));
    return finalize_tool(tool, std::nullopt, args, std::move(payload), std::nullopt, true);
}

std::optional<ToolResult> ComputerUseService::ensure_session_lock(
    std::string_view tool,
    const JsonValue& args) {
    if (!enforce_lock_ || session_lock_->is_held()) {
        return std::nullopt;
    }
    try {
        session_lock_->acquire();
        return std::nullopt;
    } catch (const SessionLockHeldError& exc) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "lock_held");
        payload.set("action", std::string(tool));
        payload.set("error", exc.what());
        payload.set("holder", exc.holder_info);
        return finalize_tool(tool, std::nullopt, args, std::move(payload), std::nullopt, true);
    }
}

std::optional<ToolResult> ComputerUseService::check_stall_cap(
    std::string_view tool,
    const JsonValue& args) {
    int max_unchanged = config_.safety.max_actions_without_change;
    if (consecutive_unchanged_actions_ >= max_unchanged) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "stalled_no_screen_change");
        payload.set("action", std::string(tool));
        payload.set("consecutive_unchanged_actions", consecutive_unchanged_actions_);
        payload.set("max_actions_without_change", max_unchanged);
        payload.set(
            "error",
            "Action refused: " + std::to_string(consecutive_unchanged_actions_) +
                " consecutive actions produced no visual screen change (limit=" +
                std::to_string(max_unchanged) + "). Inspect the screen before retrying.");
        return finalize_tool(tool, std::nullopt, args, std::move(payload), std::nullopt, true);
    }
    return std::nullopt;
}

ToolResult ComputerUseService::attach_fresh_screenshot(
    JsonValue payload,
    std::string_view tool,
    std::optional<std::string_view> app,
    const JsonValue& args,
    bool is_error,
    bool track_unchanged) {
    try {
        CaptureResult cap = capture_isolated();
        auto [meta, img] = build_capture_payload(cap, tool);
        if (track_unchanged) {
            auto [changed, unchanged_count] = update_screen_change_state(cap.image_bytes, true);
            payload.set("screen_changed", changed);
            payload.set("consecutive_unchanged_actions", unchanged_count);
        }
        payload.set("screenshot", std::move(meta));
        return finalize_tool(tool, app, args, std::move(payload), std::move(img), is_error);
    } catch (const std::exception& exc) {
        payload.set("screenshot_error", exc.what());
        return finalize_tool(tool, app, args, std::move(payload), std::nullopt, is_error);
    }
}

ToolResult ComputerUseService::approval_error_result(
    std::string_view tool,
    const JsonValue& args,
    const ApprovalDecision* decision,
    std::string_view fallback_error) {
    if (!decision) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "no_target_window");
        payload.set("action", std::string(tool));
        payload.set("error", std::string(fallback_error));
        try {
            payload.set("required_tier", required_tier_for_action(tool));
        } catch (...) {
            payload.set("required_tier", "click_only");
        }
        return finalize_tool(tool, std::nullopt, args, std::move(payload), std::nullopt, true);
    }

    JsonValue payload = JsonValue::make_object();
    payload.set("status", decision->status);
    payload.set("action", std::string(tool));
    payload.set("error", decision->reason);
    payload.set("app", decision->app_name);
    payload.set("app_key", decision->app_key);
    payload.set("tier", decision->current_tier);
    payload.set("required_tier", decision->required_tier);
    payload.set("category", decision->category);
    return finalize_tool(tool, decision->app_name, args, std::move(payload), std::nullopt, true);
}

std::pair<std::optional<ApprovalDecision>, std::optional<ToolResult>>
ComputerUseService::authorize_point_action(
    std::string_view tool,
    const JsonValue& args,
    double x,
    double y,
    const CoordinateMapper& mapper,
    const std::vector<WindowRect>& windows) {
    auto [sx, sy] = mapper.model_to_screen(x, y);
    auto win = approval_manager_->resolve_window_at_screen_point(sx, sy, windows);
    if (!win.has_value()) {
        return {std::nullopt,
                approval_error_result(
                    tool,
                    args,
                    nullptr,
                    "No visible window found at screen coordinates (" + std::to_string(sx) + ", " +
                        std::to_string(sy) + ").")};
    }
    ApprovalDecision decision = approval_manager_->check_or_prompt_action(
        win->process_name, tool, win->pid, config_.input.allow_unapproved);
    if (!decision.allowed) {
        return {std::nullopt, approval_error_result(tool, args, &decision, decision.reason)};
    }
    return {std::move(decision), std::nullopt};
}

std::optional<WindowRect> ComputerUseService::resolve_foreground_window(
    const std::vector<WindowRect>& windows) const {
    uint64_t fg = foreground_hwnd_provider_();
    if (fg != 0) {
        for (const auto& w : windows) {
            if (w.hwnd == fg) {
                return w;
            }
        }
    }
    return std::nullopt;
}

std::pair<std::optional<ApprovalDecision>, std::optional<ToolResult>>
ComputerUseService::authorize_foreground_action(
    std::string_view tool,
    const JsonValue& args,
    const std::vector<WindowRect>& windows) {
    auto win = resolve_foreground_window(windows);
    if (!win.has_value()) {
        return {std::nullopt,
                approval_error_result(
                    tool, args, nullptr, "No visible foreground window matched for keyboard input.")};
    }
    ApprovalDecision decision = approval_manager_->check_or_prompt_action(
        win->process_name, tool, win->pid, config_.input.allow_unapproved);
    if (!decision.allowed) {
        return {std::nullopt, approval_error_result(tool, args, &decision, decision.reason)};
    }
    return {std::move(decision), std::nullopt};
}

ToolResult ComputerUseService::handle_driver_result(
    const InputActionResult& result,
    std::string_view tool,
    std::optional<std::string_view> app,
    const JsonValue& args,
    bool apply_post_delay,
    bool track_unchanged,
    bool include_screenshot) {
    if (result.status == "aborted_by_user") {
        return aborted_response(tool, args, app, &result.details);
    }
    if (result.is_error || result.status == "error" || result.status == "rate_limited" ||
        result.status == "refused" || result.status == "uipi_blocked") {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", result.status.empty() ? "error" : result.status);
        payload.set("action", result.action.empty() ? std::string(tool) : result.action);
        if (!result.error.empty()) {
            payload.set("error", result.error);
        }
        payload.set("details", result.details);
        if (app.has_value()) {
            payload.set("app", std::string(*app));
        }
        return finalize_tool(tool, app, args, std::move(payload), std::nullopt, true);
    }

    if (apply_post_delay && !config_.input.dry_run && config_.input.post_action_delay > 0.0) {
        if (abort_state_.wait_abortable(config_.input.post_action_delay)) {
            return aborted_response(tool, args, app);
        }
    }

    JsonValue payload = JsonValue::make_object();
    payload.set("status", result.status);
    payload.set("action", result.action.empty() ? std::string(tool) : result.action);
    payload.set("details", result.details);
    if (app.has_value()) {
        payload.set("app", std::string(*app));
    }

    if (!include_screenshot) {
        return finalize_tool(tool, app, args, std::move(payload), std::nullopt, false);
    }

    return attach_fresh_screenshot(
        std::move(payload), tool, app, args, false, track_unchanged);
}

ToolResult ComputerUseService::tool_screenshot(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {};
    if (!check_allowed_keys(args, kKeys, err)) {
        return validation_error("screenshot", args, err);
    }
    if (abort_state_.is_aborted()) {
        return aborted_response("screenshot", args);
    }
    if (auto lock_err = ensure_session_lock("screenshot", args)) {
        return *lock_err;
    }
    try {
        CaptureResult cap = capture_isolated();
        auto [meta, img] = build_capture_payload(cap, "screenshot");
        update_screen_change_state(cap.image_bytes, false);
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "ok");
        payload.set("screenshot", std::move(meta));
        return finalize_tool("screenshot", std::nullopt, args, std::move(payload), std::move(img), false);
    } catch (const std::exception& exc) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "error");
        payload.set("error", exc.what());
        return finalize_tool("screenshot", std::nullopt, args, std::move(payload), std::nullopt, true);
    }
}

ToolResult ComputerUseService::tool_click(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"x", "y", "button", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("click", args, err);
    double x = 0.0, y = 0.0;
    std::string button;
    bool include_screenshot = true;
    if (!extract_required_double(args, "x", x, err) ||
        !extract_required_double(args, "y", y, err) ||
        !extract_optional_button(args, "button", button, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("click", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("click", args);
    if (auto lock_err = ensure_session_lock("click", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("click", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x, y, "(x, y)")) {
        return validation_error("click", args, *berr);
    }
    auto windows = get_windows();
    auto [decision, auth_err] = authorize_point_action("click", args, x, y, mapper, windows);
    if (auth_err) return *auth_err;

    auto [sx, sy] = mapper.model_to_screen(x, y);
    auto res = driver_->click(sx, sy, button, false);
    return handle_driver_result(res, "click", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_double_click(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"x", "y", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("double_click", args, err);
    double x = 0.0, y = 0.0;
    bool include_screenshot = true;
    if (!extract_required_double(args, "x", x, err) ||
        !extract_required_double(args, "y", y, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("double_click", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("double_click", args);
    if (auto lock_err = ensure_session_lock("double_click", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("double_click", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x, y, "(x, y)")) {
        return validation_error("double_click", args, *berr);
    }
    auto windows = get_windows();
    auto [decision, auth_err] = authorize_point_action("double_click", args, x, y, mapper, windows);
    if (auth_err) return *auth_err;

    auto [sx, sy] = mapper.model_to_screen(x, y);
    auto res = driver_->click(sx, sy, "left", true);
    return handle_driver_result(res, "double_click", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_right_click(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"x", "y", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("right_click", args, err);
    double x = 0.0, y = 0.0;
    bool include_screenshot = true;
    if (!extract_required_double(args, "x", x, err) ||
        !extract_required_double(args, "y", y, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("right_click", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("right_click", args);
    if (auto lock_err = ensure_session_lock("right_click", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("right_click", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x, y, "(x, y)")) {
        return validation_error("right_click", args, *berr);
    }
    auto windows = get_windows();
    auto [decision, auth_err] = authorize_point_action("right_click", args, x, y, mapper, windows);
    if (auth_err) return *auth_err;

    auto [sx, sy] = mapper.model_to_screen(x, y);
    auto res = driver_->click(sx, sy, "right", false);
    return handle_driver_result(res, "right_click", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_mouse_move(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"x", "y", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("mouse_move", args, err);
    double x = 0.0, y = 0.0;
    bool include_screenshot = true;
    if (!extract_required_double(args, "x", x, err) ||
        !extract_required_double(args, "y", y, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("mouse_move", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("mouse_move", args);
    if (auto lock_err = ensure_session_lock("mouse_move", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("mouse_move", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x, y, "(x, y)")) {
        return validation_error("mouse_move", args, *berr);
    }
    auto windows = get_windows();
    auto [decision, auth_err] = authorize_point_action("mouse_move", args, x, y, mapper, windows);
    if (auth_err) return *auth_err;

    auto [sx, sy] = mapper.model_to_screen(x, y);
    auto res = driver_->mouse_move(sx, sy);
    return handle_driver_result(res, "mouse_move", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_drag(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {
        "x1", "y1", "x2", "y2", "button", "duration", "steps", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("drag", args, err);
    double x1 = 0.0, y1 = 0.0, x2 = 0.0, y2 = 0.0;
    std::string button;
    bool include_screenshot = true;
    if (!extract_required_double(args, "x1", x1, err) ||
        !extract_required_double(args, "y1", y1, err) ||
        !extract_required_double(args, "x2", x2, err) ||
        !extract_required_double(args, "y2", y2, err) ||
        !extract_optional_button(args, "button", button, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("drag", args, err);
    }

    std::optional<double> duration;
    if (const JsonValue* dv = args.find("duration"); dv && !dv->is_null()) {
        if (!is_finite_number(*dv) || dv->as_double() < 0.0) {
            return validation_error("drag", args, "Field 'duration' must be a non-negative finite number");
        }
        duration = dv->as_double();
    }
    std::optional<int> steps;
    if (const JsonValue* sv = args.find("steps"); sv && !sv->is_null()) {
        if (!sv->is_int() || sv->as_int() < 1) {
            return validation_error("drag", args, "Field 'steps' must be an integer >= 1");
        }
        steps = static_cast<int>(sv->as_int());
    }

    if (abort_state_.is_aborted()) return aborted_response("drag", args);
    if (auto lock_err = ensure_session_lock("drag", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("drag", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x1, y1, "(x1, y1)")) {
        return validation_error("drag", args, *berr);
    }
    if (auto berr = mapper.validate_point_bounds(x2, y2, "(x2, y2)")) {
        return validation_error("drag", args, *berr);
    }

    auto windows = get_windows();
    auto [sx1, sy1] = mapper.model_to_screen(x1, y1);
    auto [sx2, sy2] = mapper.model_to_screen(x2, y2);
    auto win1 = approval_manager_->resolve_window_at_screen_point(sx1, sy1, windows);
    if (!win1) {
        return approval_error_result("drag", args, nullptr, "No visible window found at drag start.");
    }
    auto win2 = approval_manager_->resolve_window_at_screen_point(sx2, sy2, windows);
    if (!win2) {
        return approval_error_result("drag", args, nullptr, "No visible window found at drag end.");
    }
    auto d1 = approval_manager_->check_or_prompt_action(
        win1->process_name, "drag", win1->pid, config_.input.allow_unapproved);
    if (!d1.allowed) {
        return approval_error_result("drag", args, &d1, d1.reason);
    }
    std::string app_label = d1.app_name;
    if (win2->hwnd != win1->hwnd) {
        auto d2 = approval_manager_->check_or_prompt_action(
            win2->process_name, "drag", win2->pid, config_.input.allow_unapproved);
        if (!d2.allowed) {
            return approval_error_result("drag", args, &d2, d2.reason);
        }
        if (d1.app_key != d2.app_key) {
            app_label = d1.app_name + "->" + d2.app_name;
        }
    }

    auto res = driver_->drag(sx1, sy1, sx2, sy2, button, duration, steps);
    return handle_driver_result(res, "drag", app_label, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_scroll(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"x", "y", "dx", "dy", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("scroll", args, err);
    double x = 0.0, y = 0.0;
    int dx = 0, dy = 0;
    bool include_screenshot = true;
    if (!extract_required_double(args, "x", x, err) ||
        !extract_required_double(args, "y", y, err) ||
        !extract_optional_int(args, "dx", 0, dx, err) ||
        !extract_optional_int(args, "dy", 0, dy, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("scroll", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("scroll", args);
    if (auto lock_err = ensure_session_lock("scroll", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("scroll", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x, y, "(x, y)")) {
        return validation_error("scroll", args, *berr);
    }
    auto windows = get_windows();
    auto [decision, auth_err] = authorize_point_action("scroll", args, x, y, mapper, windows);
    if (auth_err) return *auth_err;

    auto [sx, sy] = mapper.model_to_screen(x, y);
    auto res = driver_->scroll(sx, sy, dx, dy);
    return handle_driver_result(res, "scroll", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_type_text(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"text", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("type_text", args, err);
    const JsonValue* tv = args.find("text");
    if (!tv || !tv->is_string()) {
        return validation_error("type_text", args, "Field 'text' must be a string");
    }
    bool include_screenshot = true;
    if (!extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("type_text", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("type_text", args);
    if (auto lock_err = ensure_session_lock("type_text", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("type_text", args)) return *stall_err;

    auto windows = get_windows();
    auto [decision, auth_err] = authorize_foreground_action("type_text", args, windows);
    if (auth_err) return *auth_err;

    auto res = driver_->type_text(tv->as_string());
    return handle_driver_result(res, "type_text", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_key(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"combo", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("key", args, err);
    const JsonValue* cv = args.find("combo");
    if (!cv || !cv->is_string() || trim_copy(cv->as_string()).empty()) {
        return validation_error("key", args, "Field 'combo' must be a non-empty string");
    }
    try {
        (void)parse_key_combo(cv->as_string());
    } catch (const std::exception& exc) {
        return validation_error("key", args, exc.what());
    }
    bool include_screenshot = true;
    if (!extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("key", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("key", args);
    if (auto lock_err = ensure_session_lock("key", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("key", args)) return *stall_err;

    auto windows = get_windows();
    auto [decision, auth_err] = authorize_foreground_action("key", args, windows);
    if (auth_err) return *auth_err;

    auto res = driver_->key_combo(cv->as_string());
    return handle_driver_result(res, "key", decision->app_name, args, true, true, include_screenshot);
}

ToolResult ComputerUseService::tool_wait(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"seconds", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("wait", args, err);
    double seconds = 0.0;
    bool include_screenshot = true;
    if (!extract_required_double(args, "seconds", seconds, err) ||
        !extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("wait", args, err);
    }
    if (seconds < 0.0) {
        return validation_error("wait", args, "Field 'seconds' must be >= 0");
    }
    if (abort_state_.is_aborted()) return aborted_response("wait", args);
    if (auto lock_err = ensure_session_lock("wait", args)) return *lock_err;

    double clamped = std::min(seconds, MAX_WAIT_SECONDS);
    if (clamped > 0.0) {
        if (abort_state_.wait_abortable(clamped)) {
            return aborted_response("wait", args);
        }
    }

    JsonValue payload = JsonValue::make_object();
    payload.set("status", "ok");
    payload.set("action", "wait");
    payload.set("requested_seconds", seconds);
    payload.set("waited_seconds", clamped);
    if (!include_screenshot) {
        return finalize_tool("wait", std::nullopt, args, std::move(payload), std::nullopt, false);
    }
    return attach_fresh_screenshot(std::move(payload), "wait", std::nullopt, args, false, false);
}

ToolResult ComputerUseService::tool_cursor_position(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {};
    if (!check_allowed_keys(args, kKeys, err)) {
        return validation_error("cursor_position", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("cursor_position", args);
    if (auto lock_err = ensure_session_lock("cursor_position", args)) return *lock_err;

    CoordinateMapper mapper = ensure_mapper();
    auto [sx, sy] = driver_->cursor_position();
    auto [mx, my] = mapper.screen_to_model(sx, sy);

    JsonValue payload = JsonValue::make_object();
    payload.set("status", "ok");
    payload.set("x", mx);
    payload.set("y", my);
    payload.set("screen_x", sx);
    payload.set("screen_y", sy);
    payload.set("coordinate_mode", to_string(mapper.mode()));
    return attach_fresh_screenshot(std::move(payload), "cursor_position", std::nullopt, args, false, false);
}

ToolResult ComputerUseService::tool_zoom(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"x1", "y1", "x2", "y2"};
    if (!check_allowed_keys(args, kKeys, err)) return validation_error("zoom", args, err);
    double x1 = 0.0, y1 = 0.0, x2 = 0.0, y2 = 0.0;
    if (!extract_required_double(args, "x1", x1, err) ||
        !extract_required_double(args, "y1", y1, err) ||
        !extract_required_double(args, "x2", x2, err) ||
        !extract_required_double(args, "y2", y2, err)) {
        return validation_error("zoom", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("zoom", args);
    if (auto lock_err = ensure_session_lock("zoom", args)) return *lock_err;

    CoordinateMapper mapper = ensure_mapper();
    if (auto berr = mapper.validate_point_bounds(x1, y1, "(x1, y1)")) {
        return validation_error("zoom", args, *berr);
    }
    if (auto berr = mapper.validate_point_bounds(x2, y2, "(x2, y2)")) {
        return validation_error("zoom", args, *berr);
    }

    try {
        auto windows = get_windows();
        auto excluded = window_isolator_->excluded_hwnds_for_capture(windows);
        CaptureResult cap = capture_->zoom(x1, y1, x2, y2, excluded, &windows);
        auto [meta, img] = build_capture_payload(cap, "zoom");
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "ok");
        payload.set("zoom", std::move(meta));
        return finalize_tool("zoom", std::nullopt, args, std::move(payload), std::move(img), false);
    } catch (const std::exception& exc) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "error");
        payload.set("error", exc.what());
        return finalize_tool("zoom", std::nullopt, args, std::move(payload), std::nullopt, true);
    }
}

ToolResult ComputerUseService::tool_list_apps(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {};
    if (!check_allowed_keys(args, kKeys, err)) {
        return validation_error("list_apps", args, err);
    }
    if (abort_state_.is_aborted()) return aborted_response("list_apps", args);
    if (auto lock_err = ensure_session_lock("list_apps", args)) return *lock_err;

    auto windows = get_app_windows(true);
    JsonValue payload = JsonValue::make_object();
    payload.set("status", "ok");
    payload.set("apps", approval_manager_->list_apps_summary(windows));
    payload.set("data_classification", std::string(DATA_CLASSIFICATION_UNTRUSTED));
    return finalize_tool("list_apps", std::nullopt, args, std::move(payload), std::nullopt, false);
}

ToolResult ComputerUseService::tool_request_app_access(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {"app_name", "tier"};
    if (!check_allowed_keys(args, kKeys, err)) {
        return validation_error("request_app_access", args, err);
    }
    const JsonValue* av = args.find("app_name");
    const JsonValue* tv = args.find("tier");
    if (!av || !av->is_string() || trim_copy(av->as_string()).empty()) {
        return validation_error("request_app_access", args, "Field 'app_name' must be a non-empty string");
    }
    if (!tv || !tv->is_string() || !is_valid_tier(tv->as_string())) {
        return validation_error("request_app_access", args, "Field 'tier' must be 'view_only', 'click_only', or 'full'");
    }
    if (abort_state_.is_aborted()) return aborted_response("request_app_access", args);
    if (auto lock_err = ensure_session_lock("request_app_access", args)) return *lock_err;

    auto windows = get_app_windows(true);
    ApprovalDecision decision = approval_manager_->request_access(
        av->as_string(), tv->as_string(), windows);

    bool restored = false;
    if (decision.allowed && !config_.input.dry_run) {
        const WindowRect* target_win = nullptr;
        for (const auto& w : windows) {
            if (normalize_app_key(w.process_name) == decision.app_key) {
                if (!target_win || (target_win->minimized && !w.minimized)) {
                    target_win = &w;
                }
            }
        }
        if (target_win != nullptr && target_win->hwnd != 0 && foreground_restore_fn_) {
            restored = foreground_restore_fn_(target_win->hwnd);
            if (restored) {
                abort_state_.wait_abortable(0.15);
            }
        }
    }

    JsonValue payload = JsonValue::make_object();
    payload.set("status", decision.status);
    payload.set("allowed", decision.allowed);
    payload.set("app", decision.app_name);
    payload.set("app_key", decision.app_key);
    payload.set("tier", decision.current_tier);
    payload.set("requested_tier", decision.required_tier);
    payload.set("category", decision.category);
    payload.set("restored_to_foreground", restored);
    if (!decision.reason.empty()) {
        payload.set("reason", decision.reason);
    }
    if (decision.allowed) {
        return attach_fresh_screenshot(
            std::move(payload),
            "request_app_access",
            decision.app_name,
            args,
            false,
            false);
    }
    return finalize_tool(
        "request_app_access",
        decision.app_name,
        args,
        std::move(payload),
        std::nullopt,
        true);
}

ToolResult ComputerUseService::tool_launch_app(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kKeys = {
        "target", "args", "wait_seconds", "include_screenshot"};
    if (!check_allowed_keys(args, kKeys, err)) {
        return validation_error("launch_app", args, err);
    }

    const JsonValue* tv = args.find("target");
    if (!tv || !tv->is_string() || trim_copy(tv->as_string()).empty()) {
        return validation_error("launch_app", args, "Field 'target' must be a non-empty string");
    }
    const std::string target = trim_copy(tv->as_string());

    std::string launch_args;
    if (const JsonValue* av = args.find("args")) {
        if (!av->is_string()) {
            return validation_error("launch_app", args, "Field 'args' must be a string");
        }
        launch_args = av->as_string();
    }

    double wait_seconds = 2.5;
    if (const JsonValue* wv = args.find("wait_seconds")) {
        if (!is_finite_number(*wv) || wv->as_double() < 0.0) {
            return validation_error("launch_app", args, "Field 'wait_seconds' must be a non-negative finite number");
        }
        wait_seconds = std::clamp(wv->as_double(), 0.0, MAX_WAIT_SECONDS);
    }

    bool include_screenshot = true;
    if (!extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("launch_app", args, err);
    }

    if (abort_state_.is_aborted()) return aborted_response("launch_app", args);
    if (auto lock_err = ensure_session_lock("launch_app", args)) return *lock_err;

    // Validate URI schemes if target looks like a URI (contains "://") or dangerous scheme prefix.
    const std::string lower_target = ascii_lower_local(target);
    const size_t scheme_pos = lower_target.find("://");
    bool is_url = false;
    if (scheme_pos != std::string::npos) {
        const std::string scheme = lower_target.substr(0, scheme_pos);
        if (scheme != "http" && scheme != "https") {
            return validation_error(
                "launch_app",
                args,
                "Unsupported URI scheme '" + scheme + "://'. Only http:// and https:// URLs are allowed.");
        }
        is_url = true;
    } else if (lower_target.rfind("javascript:", 0) == 0 ||
               lower_target.rfind("vbscript:", 0) == 0 ||
               lower_target.rfind("ms-msdt:", 0) == 0 ||
               lower_target.rfind("file:", 0) == 0) {
        return validation_error(
            "launch_app",
            args,
            "Unsafe URI scheme in 'target'. Only http://, https://, or desktop app names/paths are allowed.");
    }

    const std::string target_key = is_url ? std::string{} : extract_basename_key(target);
    if (!is_url) {
        const AppClassification cls = classify_app(
            target_key, config_.capture.always_exclude_processes);
        if (cls.category == "always_excluded") {
            JsonValue payload = JsonValue::make_object();
            payload.set("status", "always_excluded");
            payload.set("action", "launch_app");
            payload.set("target", target);
            payload.set("error", "Application '" + target + "' is always excluded from automation.");
            return finalize_tool("launch_app", target, args, std::move(payload), std::nullopt, true);
        }
        if (cls.category == "finance") {
            JsonValue payload = JsonValue::make_object();
            payload.set("status", "policy_blocked");
            payload.set("action", "launch_app");
            payload.set("target", target);
            payload.set("error", "Launching finance application '" + target + "' is blocked by policy.");
            return finalize_tool("launch_app", target, args, std::move(payload), std::nullopt, true);
        }
    }

    // Case A: Non-URL app name with no args that is already open (visible or minimized) -> restore & focus.
    if (!is_url && launch_args.empty()) {
        auto all_windows = get_app_windows(true);
        const WindowRect* existing = nullptr;
        for (const auto& w : all_windows) {
            if (normalize_app_key(w.process_name) == target_key) {
                if (!existing || (existing->minimized && !w.minimized)) {
                    existing = &w;
                }
            }
        }
        if (existing != nullptr) {
            if (config_.input.dry_run) {
                JsonValue payload = JsonValue::make_object();
                payload.set("status", "dry_run");
                payload.set("action", "launch_app");
                payload.set("target", target);
                payload.set("launched", false);
                payload.set("restored_existing", true);
                payload.set("app", existing->process_name);
                if (include_screenshot) {
                    return attach_fresh_screenshot(std::move(payload), "launch_app", existing->process_name, args, false, false);
                }
                return finalize_tool("launch_app", existing->process_name, args, std::move(payload), std::nullopt, false);
            }

            const AppClassification cls = classify_app(
                existing->process_name, config_.capture.always_exclude_processes, existing->pid);
            const std::string cur_tier = approval_manager_->get_tier(existing->process_name);
            if (!config_.input.allow_unapproved && tier_rank(cur_tier) < tier_rank("click_only")) {
                ApprovalDecision dec = approval_manager_->request_access(
                    existing->process_name, cls.max_tier, all_windows);
                if (!dec.allowed) {
                    return approval_error_result("launch_app", args, &dec, dec.reason);
                }
            }

            bool restored = foreground_restore_fn_ ? foreground_restore_fn_(existing->hwnd) : false;
            if (restored && abort_state_.wait_abortable(0.2)) {
                return aborted_response("launch_app", args, existing->process_name);
            }

            JsonValue payload = JsonValue::make_object();
            payload.set("status", "ok");
            payload.set("action", "launch_app");
            payload.set("target", target);
            payload.set("launched", false);
            payload.set("restored_existing", true);
            payload.set("restored_to_foreground", restored);
            payload.set("opened_app", existing->process_name);
            payload.set("tier", approval_manager_->get_tier(existing->process_name));
            payload.set("apps", approval_manager_->list_apps_summary(get_app_windows(true)));
            if (include_screenshot) {
                return attach_fresh_screenshot(std::move(payload), "launch_app", existing->process_name, args, false, false);
            }
            return finalize_tool("launch_app", existing->process_name, args, std::move(payload), std::nullopt, false);
        }
    }

    // Case B: Launch new application or open URL on the interactive Default desktop.
    if (config_.input.dry_run) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "dry_run");
        payload.set("action", "launch_app");
        payload.set("target", target);
        payload.set("args", launch_args);
        payload.set("launched", false);
        if (include_screenshot) {
            return attach_fresh_screenshot(std::move(payload), "launch_app", std::nullopt, args, false, false);
        }
        return finalize_tool("launch_app", std::nullopt, args, std::move(payload), std::nullopt, false);
    }

    const bool already_approved_app =
        !is_url && tier_rank(approval_manager_->get_tier(target_key)) >= tier_rank("click_only");
    if (!config_.input.allow_unapproved && !already_approved_app) {
        std::string title = "Computer Use Launch: " + target;
        std::string body =
            "Allow agy-computer-use to launch '" + target + "'" +
            (launch_args.empty() ? "" : (" with arguments '" + launch_args + "'")) +
            " on your desktop and grant session access to the opened app?\n\n"
            "SESSION-ONLY NOTICE: Any granted access applies ONLY to this session in memory "
            "and is never written to disk.\n\n"
            "Select Yes to launch and allow for this session, or No to deny.";
        auto prompt_res = approval_manager_->prompt_user_dialog(title, body);
        if (prompt_res.rate_limited) {
            JsonValue payload = JsonValue::make_object();
            payload.set("status", "rate_limited");
            payload.set("action", "launch_app");
            payload.set("target", target);
            payload.set("error", prompt_res.reason);
            return finalize_tool("launch_app", std::nullopt, args, std::move(payload), std::nullopt, true);
        }
        if (!prompt_res.approved) {
            JsonValue payload = JsonValue::make_object();
            payload.set("status", "denied");
            payload.set("action", "launch_app");
            payload.set("target", target);
            payload.set("error", "User denied launching '" + target + "'.");
            return finalize_tool("launch_app", std::nullopt, args, std::move(payload), std::nullopt, true);
        }
    }

    auto before_visible = get_app_windows(false);
    std::unordered_set<uint64_t> before_hwnds;
    for (const auto& w : before_visible) {
        before_hwnds.insert(w.hwnd);
    }
    const uint64_t before_fg = foreground_hwnd_provider_ ? foreground_hwnd_provider_() : 0;

    std::string launch_err;
    if (!launch_fn_ || !launch_fn_(target, launch_args, launch_err)) {
        JsonValue payload = JsonValue::make_object();
        payload.set("status", "error");
        payload.set("action", "launch_app");
        payload.set("target", target);
        payload.set("error", launch_err.empty() ? "Failed to launch target" : launch_err);
        return finalize_tool("launch_app", std::nullopt, args, std::move(payload), std::nullopt, true);
    }

    auto is_candidate_window = [&](const WindowRect& w) -> bool {
        if (w.minimized || approval_manager_->is_window_always_excluded(w)) {
            return false;
        }
        const std::string key = normalize_app_key(w.process_name);
        if (key.empty()) {
            return false;
        }
        if (key == "explorer" && (w.title == "Program Manager" || w.title.empty())) {
            return false;
        }
        return true;
    };

    std::optional<WindowRect> matched;
    const auto deadline = std::chrono::steady_clock::now() +
                          std::chrono::duration_cast<std::chrono::steady_clock::duration>(
                              std::chrono::duration<double>(wait_seconds));

    for (;;) {
        auto current_visible = get_app_windows(false);
        const uint64_t cur_fg = foreground_hwnd_provider_ ? foreground_hwnd_provider_() : 0;

        // 1. Prefer a newly appeared visible window.
        for (const auto& w : current_visible) {
            if (!is_candidate_window(w)) continue;
            if (before_hwnds.count(w.hwnd) == 0) {
                matched = w;
                break;
            }
        }
        // 2. Next, if non-URL app target, match by process key.
        if (!matched.has_value() && !is_url) {
            for (const auto& w : current_visible) {
                if (!is_candidate_window(w)) continue;
                if (normalize_app_key(w.process_name) == target_key) {
                    matched = w;
                    break;
                }
            }
        }
        // 3. Next, if foreground window changed (e.g., URL opened a tab in existing browser).
        if (!matched.has_value() && cur_fg != 0 && cur_fg != before_fg) {
            for (const auto& w : current_visible) {
                if (w.hwnd == cur_fg && is_candidate_window(w)) {
                    matched = w;
                    break;
                }
            }
        }

        if (matched.has_value() || std::chrono::steady_clock::now() >= deadline) {
            break;
        }
        if (abort_state_.wait_abortable(0.15)) {
            return aborted_response("launch_app", args);
        }
    }

    std::string opened_app;
    std::string granted_tier = "unapproved";
    bool restored = false;
    if (matched.has_value()) {
        opened_app = matched->process_name;
        const AppClassification cls = classify_app(
            matched->process_name, config_.capture.always_exclude_processes, matched->pid);
        if (cls.category != "always_excluded" && cls.category != "finance") {
            granted_tier = approval_manager_->grant_session_tier(
                matched->process_name, "full", matched->pid);
        }
        if (foreground_restore_fn_) {
            restored = foreground_restore_fn_(matched->hwnd);
        }
        if (abort_state_.wait_abortable(0.15)) {
            return aborted_response("launch_app", args, opened_app);
        }
    }

    JsonValue payload = JsonValue::make_object();
    payload.set("status", "ok");
    payload.set("action", "launch_app");
    payload.set("target", target);
    payload.set("args", launch_args);
    payload.set("launched", true);
    payload.set("opened_app", opened_app.empty() ? JsonValue(nullptr) : JsonValue(opened_app));
    payload.set("tier", granted_tier);
    payload.set("restored_to_foreground", restored);
    payload.set("apps", approval_manager_->list_apps_summary(get_app_windows(true)));
    if (include_screenshot) {
        return attach_fresh_screenshot(
            std::move(payload),
            "launch_app",
            opened_app.empty() ? std::nullopt : std::optional<std::string_view>(opened_app),
            args,
            false,
            false);
    }
    return finalize_tool(
        "launch_app",
        opened_app.empty() ? std::nullopt : std::optional<std::string_view>(opened_app),
        args,
        std::move(payload),
        std::nullopt,
        false);
}

ToolResult ComputerUseService::tool_draw_strokes(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kTopKeys = {
        "strokes", "point_delay_ms", "stroke_delay_ms", "include_screenshot"};
    if (!check_allowed_keys(args, kTopKeys, err)) {
        return validation_error("draw_strokes", args, err);
    }

    const JsonValue* strokes_val = args.find("strokes");
    if (!strokes_val || !strokes_val->is_array()) {
        return validation_error("draw_strokes", args, "Field 'strokes' must be an array");
    }
    const auto& strokes_arr = strokes_val->as_array();
    if (strokes_arr.empty() || strokes_arr.size() > 500) {
        return validation_error("draw_strokes", args, "Field 'strokes' must contain between 1 and 500 strokes");
    }

    double point_delay_ms = 1.5;
    if (const JsonValue* pd = args.find("point_delay_ms")) {
        if (!is_finite_number(*pd)) {
            return validation_error("draw_strokes", args, "Field 'point_delay_ms' must be a finite number");
        }
        point_delay_ms = std::clamp(pd->as_double(), 0.0, 50.0);
    }

    double stroke_delay_ms = 6.0;
    if (const JsonValue* sd = args.find("stroke_delay_ms")) {
        if (!is_finite_number(*sd)) {
            return validation_error("draw_strokes", args, "Field 'stroke_delay_ms' must be a finite number");
        }
        stroke_delay_ms = std::clamp(sd->as_double(), 0.0, 200.0);
    }

    bool include_screenshot = true;
    if (!extract_optional_bool(args, "include_screenshot", true, include_screenshot, err)) {
        return validation_error("draw_strokes", args, err);
    }

    static const std::unordered_set<std::string_view> kStrokeKeys = {
        "points", "pre_clicks", "smooth", "closed", "button", "step_px"};

    std::vector<StrokeSpec> parsed_strokes;
    parsed_strokes.reserve(strokes_arr.size());
    size_t total_control_points = 0;

    for (size_t i = 0; i < strokes_arr.size(); ++i) {
        const JsonValue& s = strokes_arr[i];
        if (!check_allowed_keys(s, kStrokeKeys, err)) {
            return validation_error("draw_strokes", args, "strokes[" + std::to_string(i) + "]: " + err);
        }

        StrokeSpec spec;
        const JsonValue* pts_val = s.find("points");
        if (!pts_val || !pts_val->is_array()) {
            return validation_error(
                "draw_strokes", args, "strokes[" + std::to_string(i) + "].points must be an array");
        }
        const auto& pts_arr = pts_val->as_array();
        if (pts_arr.empty() || pts_arr.size() > 2000) {
            return validation_error(
                "draw_strokes", args, "strokes[" + std::to_string(i) + "].points must have 1..2000 points");
        }
        total_control_points += pts_arr.size();
        if (total_control_points > 25000) {
            return validation_error(
                "draw_strokes", args, "Total control points across all strokes must be <= 25000");
        }

        spec.points.reserve(pts_arr.size());
        for (size_t j = 0; j < pts_arr.size(); ++j) {
            std::pair<double, double> pt;
            if (!extract_point_pair(pts_arr[j], pt, err)) {
                return validation_error(
                    "draw_strokes",
                    args,
                    "strokes[" + std::to_string(i) + "].points[" + std::to_string(j) + "]: " + err);
            }
            spec.points.push_back(pt);
        }

        if (const JsonValue* pre_val = s.find("pre_clicks")) {
            if (!pre_val->is_array()) {
                return validation_error(
                    "draw_strokes", args, "strokes[" + std::to_string(i) + "].pre_clicks must be an array");
            }
            const auto& pre_arr = pre_val->as_array();
            if (pre_arr.size() > 8) {
                return validation_error(
                    "draw_strokes", args, "strokes[" + std::to_string(i) + "].pre_clicks must have 0..8 points");
            }
            spec.pre_clicks.reserve(pre_arr.size());
            for (size_t j = 0; j < pre_arr.size(); ++j) {
                std::pair<double, double> pt;
                if (!extract_point_pair(pre_arr[j], pt, err)) {
                    return validation_error(
                        "draw_strokes",
                        args,
                        "strokes[" + std::to_string(i) + "].pre_clicks[" + std::to_string(j) + "]: " + err);
                }
                spec.pre_clicks.push_back(pt);
            }
        }

        if (!extract_optional_bool(s, "smooth", true, spec.smooth, err) ||
            !extract_optional_bool(s, "closed", false, spec.closed, err) ||
            !extract_optional_button(s, "button", spec.button, err)) {
            return validation_error("draw_strokes", args, "strokes[" + std::to_string(i) + "]: " + err);
        }

        if (const JsonValue* step_val = s.find("step_px")) {
            if (!is_finite_number(*step_val) || step_val->as_double() <= 0.0) {
                return validation_error(
                    "draw_strokes", args, "strokes[" + std::to_string(i) + "].step_px must be > 0");
            }
            spec.step_px = std::clamp(step_val->as_double(), 0.5, 100.0);
        }

        parsed_strokes.push_back(std::move(spec));
    }

    if (abort_state_.is_aborted()) return aborted_response("draw_strokes", args);
    if (auto lock_err = ensure_session_lock("draw_strokes", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("draw_strokes", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();

    // Validate ALL control points and pre_clicks against CoordinateMapper bounds first.
    std::vector<InterpolatedStroke> interpolated;
    interpolated.reserve(parsed_strokes.size());

    for (size_t i = 0; i < parsed_strokes.size(); ++i) {
        const auto& spec = parsed_strokes[i];
        InterpolatedStroke out_stroke;
        out_stroke.button = spec.button;

        out_stroke.pre_clicks_screen.reserve(spec.pre_clicks.size());
        for (size_t j = 0; j < spec.pre_clicks.size(); ++j) {
            auto [x, y] = spec.pre_clicks[j];
            if (auto berr = mapper.validate_point_bounds(
                    x, y, "strokes[" + std::to_string(i) + "].pre_clicks[" + std::to_string(j) + "]")) {
                return validation_error("draw_strokes", args, *berr);
            }
            out_stroke.pre_clicks_screen.push_back(mapper.model_to_screen(x, y));
        }

        std::vector<std::pair<double, double>> screen_ctrl;
        screen_ctrl.reserve(spec.points.size());
        for (size_t j = 0; j < spec.points.size(); ++j) {
            auto [x, y] = spec.points[j];
            if (auto berr = mapper.validate_point_bounds(
                    x, y, "strokes[" + std::to_string(i) + "].points[" + std::to_string(j) + "]")) {
                return validation_error("draw_strokes", args, *berr);
            }
            auto [sx, sy] = mapper.model_to_screen(x, y);
            screen_ctrl.emplace_back(static_cast<double>(sx), static_cast<double>(sy));
        }

        out_stroke.screen_points = interpolate_stroke_points(
            screen_ctrl, spec.smooth, spec.closed, spec.step_px);
        interpolated.push_back(std::move(out_stroke));
    }

    // Pre-validate ALL pre_clicks + interpolated screen points against ApprovalManager
    // BEFORE sending any input to the driver.
    auto windows = get_windows();
    std::unordered_set<uint64_t> approved_hwnds;
    std::string primary_app;

    auto authorize_screen_pt = [&](int sx, int sy) -> std::optional<ToolResult> {
        auto win = approval_manager_->resolve_window_at_screen_point(sx, sy, windows);
        if (!win.has_value()) {
            return approval_error_result(
                "draw_strokes",
                args,
                nullptr,
                "No visible window found at screen coordinates (" + std::to_string(sx) + ", " +
                    std::to_string(sy) + ").");
        }
        if (approved_hwnds.count(win->hwnd) > 0) {
            return std::nullopt;
        }
        ApprovalDecision dec = approval_manager_->check_or_prompt_action(
            win->process_name, "draw_strokes", win->pid, config_.input.allow_unapproved);
        if (!dec.allowed) {
            return approval_error_result("draw_strokes", args, &dec, dec.reason);
        }
        approved_hwnds.insert(win->hwnd);
        if (primary_app.empty()) {
            primary_app = dec.app_name;
        }
        return std::nullopt;
    };

    for (const auto& stroke : interpolated) {
        for (const auto& [sx, sy] : stroke.pre_clicks_screen) {
            if (auto aerr = authorize_screen_pt(sx, sy)) return *aerr;
        }
        for (const auto& [sx, sy] : stroke.screen_points) {
            if (auto aerr = authorize_screen_pt(sx, sy)) return *aerr;
        }
    }

    auto res = driver_->draw_strokes(interpolated, point_delay_ms, stroke_delay_ms);
    return handle_driver_result(
        res,
        "draw_strokes",
        primary_app.empty() ? std::nullopt : std::optional<std::string_view>(primary_app),
        args,
        true,
        true,
        include_screenshot);
}

ToolResult ComputerUseService::tool_batch(const JsonValue& args) {
    std::string err;
    static const std::unordered_set<std::string_view> kTopKeys = {"actions"};
    if (!check_allowed_keys(args, kTopKeys, err)) return validation_error("batch", args, err);

    const JsonValue* actions_val = args.find("actions");
    if (!actions_val || !actions_val->is_array()) {
        return validation_error("batch", args, "Field 'actions' must be an array");
    }
    const auto& actions = actions_val->as_array();
    if (actions.empty() || actions.size() > 25) {
        return validation_error("batch", args, "Field 'actions' must contain 1..25 steps");
    }

    static const std::unordered_set<std::string_view> kStepKeys = {
        "action", "x", "y", "x1", "y1", "x2", "y2", "button",
        "dx", "dy", "text", "combo", "seconds", "duration", "steps"};
    static const std::unordered_set<std::string_view> kValidActions = {
        "click", "double_click", "right_click", "mouse_move",
        "drag", "scroll", "type_text", "key", "wait"};

    struct ParsedStep {
        std::string action;
        double x = 0.0, y = 0.0;
        double x1 = 0.0, y1 = 0.0, x2 = 0.0, y2 = 0.0;
        std::string button = "left";
        int dx = 0, dy = 0;
        std::string text;
        std::string combo;
        double seconds = 0.0;
        std::optional<double> duration;
        std::optional<int> steps;
    };

    std::vector<ParsedStep> parsed;
    parsed.reserve(actions.size());

    for (size_t i = 0; i < actions.size(); ++i) {
        const JsonValue& st = actions[i];
        if (!check_allowed_keys(st, kStepKeys, err)) {
            return validation_error("batch", args, "actions[" + std::to_string(i) + "]: " + err);
        }
        const JsonValue* av = st.find("action");
        if (!av || !av->is_string() || kValidActions.find(av->as_string()) == kValidActions.end()) {
            return validation_error("batch", args, "actions[" + std::to_string(i) + "]: invalid 'action'");
        }
        ParsedStep ps;
        ps.action = av->as_string();
        if (ps.action == "click" || ps.action == "double_click" || ps.action == "right_click" ||
            ps.action == "mouse_move" || ps.action == "scroll") {
            if (!extract_required_double(st, "x", ps.x, err) ||
                !extract_required_double(st, "y", ps.y, err) ||
                !extract_optional_button(st, "button", ps.button, err) ||
                !extract_optional_int(st, "dx", 0, ps.dx, err) ||
                !extract_optional_int(st, "dy", 0, ps.dy, err)) {
                return validation_error("batch", args, "actions[" + std::to_string(i) + "]: " + err);
            }
        } else if (ps.action == "drag") {
            if (!extract_required_double(st, "x1", ps.x1, err) ||
                !extract_required_double(st, "y1", ps.y1, err) ||
                !extract_required_double(st, "x2", ps.x2, err) ||
                !extract_required_double(st, "y2", ps.y2, err) ||
                !extract_optional_button(st, "button", ps.button, err)) {
                return validation_error("batch", args, "actions[" + std::to_string(i) + "]: " + err);
            }
            if (const JsonValue* dv = st.find("duration"); dv && !dv->is_null()) {
                if (!is_finite_number(*dv) || dv->as_double() < 0.0) {
                    return validation_error("batch", args, "actions[" + std::to_string(i) + "]: invalid 'duration'");
                }
                ps.duration = dv->as_double();
            }
            if (const JsonValue* sv = st.find("steps"); sv && !sv->is_null()) {
                if (!sv->is_int() || sv->as_int() < 1) {
                    return validation_error("batch", args, "actions[" + std::to_string(i) + "]: invalid 'steps'");
                }
                ps.steps = static_cast<int>(sv->as_int());
            }
        } else if (ps.action == "type_text") {
            const JsonValue* tv = st.find("text");
            if (!tv || !tv->is_string()) {
                return validation_error("batch", args, "actions[" + std::to_string(i) + "]: 'text' required");
            }
            ps.text = tv->as_string();
        } else if (ps.action == "key") {
            const JsonValue* cv = st.find("combo");
            if (!cv || !cv->is_string() || trim_copy(cv->as_string()).empty()) {
                return validation_error("batch", args, "actions[" + std::to_string(i) + "]: 'combo' required");
            }
            try {
                (void)parse_key_combo(cv->as_string());
            } catch (const std::exception& exc) {
                return validation_error("batch", args, "actions[" + std::to_string(i) + "]: " + exc.what());
            }
            ps.combo = cv->as_string();
        } else if (ps.action == "wait") {
            if (!extract_required_double(st, "seconds", ps.seconds, err) || ps.seconds < 0.0) {
                return validation_error("batch", args, "actions[" + std::to_string(i) + "]: non-negative 'seconds' required");
            }
        }
        parsed.push_back(std::move(ps));
    }

    if (abort_state_.is_aborted()) return aborted_response("batch", args);
    if (auto lock_err = ensure_session_lock("batch", args)) return *lock_err;
    if (auto stall_err = check_stall_cap("batch", args)) return *stall_err;

    CoordinateMapper mapper = ensure_mapper();
    for (size_t i = 0; i < parsed.size(); ++i) {
        const auto& ps = parsed[i];
        if (ps.action == "click" || ps.action == "double_click" || ps.action == "right_click" ||
            ps.action == "mouse_move" || ps.action == "scroll") {
            if (auto berr = mapper.validate_point_bounds(
                    ps.x, ps.y, "actions[" + std::to_string(i) + "]")) {
                return validation_error("batch", args, *berr);
            }
        } else if (ps.action == "drag") {
            if (auto berr = mapper.validate_point_bounds(
                    ps.x1, ps.y1, "actions[" + std::to_string(i) + "](start)")) {
                return validation_error("batch", args, *berr);
            }
            if (auto berr = mapper.validate_point_bounds(
                    ps.x2, ps.y2, "actions[" + std::to_string(i) + "](end)")) {
                return validation_error("batch", args, *berr);
            }
        }
    }

    JsonValue step_results = JsonValue::make_array();
    std::string last_app;
    bool all_dry_run = true;

    for (size_t i = 0; i < parsed.size(); ++i) {
        if (abort_state_.is_aborted()) {
            JsonValue payload = JsonValue::make_object();
            payload.set("status", "aborted_by_user");
            payload.set("steps_completed", static_cast<int>(i));
            payload.set("total_steps", static_cast<int>(parsed.size()));
            payload.set("results", std::move(step_results));
            return finalize_tool("batch", last_app.empty() ? std::nullopt : std::optional<std::string_view>(last_app), args, std::move(payload), std::nullopt, true);
        }

        const auto& ps = parsed[i];
        auto windows = get_windows();
        InputActionResult dr;

        if (ps.action == "wait") {
            double clamped = std::min(ps.seconds, MAX_WAIT_SECONDS);
            if (clamped > 0.0 && abort_state_.wait_abortable(clamped)) {
                JsonValue payload = JsonValue::make_object();
                payload.set("status", "aborted_by_user");
                payload.set("steps_completed", static_cast<int>(i));
                payload.set("total_steps", static_cast<int>(parsed.size()));
                payload.set("results", std::move(step_results));
                return finalize_tool("batch", std::nullopt, args, std::move(payload), std::nullopt, true);
            }
            JsonValue sr = JsonValue::make_object();
            sr.set("index", static_cast<int>(i));
            sr.set("action", "wait");
            sr.set("status", "ok");
            sr.set("waited_seconds", clamped);
            step_results.push_back(std::move(sr));
            all_dry_run = false;
            continue;
        }

        if (ps.action == "click" || ps.action == "double_click" || ps.action == "right_click" ||
            ps.action == "mouse_move" || ps.action == "scroll") {
            auto [dec, aerr] = authorize_point_action(ps.action, actions[i], ps.x, ps.y, mapper, windows);
            if (aerr) {
                JsonValue payload = aerr->payload;
                payload.set("failed_step_index", static_cast<int>(i));
                payload.set("steps_completed", static_cast<int>(i));
                payload.set("total_steps", static_cast<int>(parsed.size()));
                payload.set("results", std::move(step_results));
                return finalize_tool("batch", std::nullopt, args, std::move(payload), std::nullopt, true);
            }
            last_app = dec->app_name;
            auto [sx, sy] = mapper.model_to_screen(ps.x, ps.y);
            if (ps.action == "click") dr = driver_->click(sx, sy, ps.button, false);
            else if (ps.action == "double_click") dr = driver_->click(sx, sy, "left", true);
            else if (ps.action == "right_click") dr = driver_->click(sx, sy, "right", false);
            else if (ps.action == "mouse_move") dr = driver_->mouse_move(sx, sy);
            else dr = driver_->scroll(sx, sy, ps.dx, ps.dy);
        } else if (ps.action == "drag") {
            auto [sx1, sy1] = mapper.model_to_screen(ps.x1, ps.y1);
            auto [sx2, sy2] = mapper.model_to_screen(ps.x2, ps.y2);
            auto [dec1, aerr1] = authorize_point_action("drag", actions[i], ps.x1, ps.y1, mapper, windows);
            if (aerr1) {
                JsonValue payload = aerr1->payload;
                payload.set("failed_step_index", static_cast<int>(i));
                payload.set("steps_completed", static_cast<int>(i));
                payload.set("total_steps", static_cast<int>(parsed.size()));
                payload.set("results", std::move(step_results));
                return finalize_tool("batch", std::nullopt, args, std::move(payload), std::nullopt, true);
            }
            auto [dec2, aerr2] = authorize_point_action("drag", actions[i], ps.x2, ps.y2, mapper, windows);
            if (aerr2) {
                JsonValue payload = aerr2->payload;
                payload.set("failed_step_index", static_cast<int>(i));
                payload.set("steps_completed", static_cast<int>(i));
                payload.set("total_steps", static_cast<int>(parsed.size()));
                payload.set("results", std::move(step_results));
                return finalize_tool("batch", std::nullopt, args, std::move(payload), std::nullopt, true);
            }
            last_app = dec1->app_name;
            dr = driver_->drag(sx1, sy1, sx2, sy2, ps.button, ps.duration, ps.steps);
        } else if (ps.action == "type_text" || ps.action == "key") {
            auto [dec, aerr] = authorize_foreground_action(ps.action, actions[i], windows);
            if (aerr) {
                JsonValue payload = aerr->payload;
                payload.set("failed_step_index", static_cast<int>(i));
                payload.set("steps_completed", static_cast<int>(i));
                payload.set("total_steps", static_cast<int>(parsed.size()));
                payload.set("results", std::move(step_results));
                return finalize_tool("batch", std::nullopt, args, std::move(payload), std::nullopt, true);
            }
            last_app = dec->app_name;
            if (ps.action == "type_text") dr = driver_->type_text(ps.text);
            else dr = driver_->key_combo(ps.combo);
        }

        if (dr.status != "dry_run") {
            all_dry_run = false;
        }
        if (dr.is_error || dr.status == "aborted_by_user" || dr.status == "error" ||
            dr.status == "rate_limited" || dr.status == "refused" || dr.status == "uipi_blocked") {
            JsonValue payload = JsonValue::make_object();
            payload.set("status", dr.status.empty() ? "error" : dr.status);
            payload.set("error", dr.error);
            payload.set("failed_step_index", static_cast<int>(i));
            payload.set("steps_completed", static_cast<int>(i));
            payload.set("total_steps", static_cast<int>(parsed.size()));
            payload.set("results", std::move(step_results));
            return finalize_tool("batch", last_app.empty() ? std::nullopt : std::optional<std::string_view>(last_app), args, std::move(payload), std::nullopt, true);
        }

        JsonValue sr = JsonValue::make_object();
        sr.set("index", static_cast<int>(i));
        sr.set("action", ps.action);
        sr.set("status", dr.status);
        sr.set("details", dr.details);
        step_results.push_back(std::move(sr));

        if (i + 1 < parsed.size() && !config_.input.dry_run && config_.input.batch_step_delay > 0.0) {
            if (abort_state_.wait_abortable(config_.input.batch_step_delay)) {
                JsonValue payload = JsonValue::make_object();
                payload.set("status", "aborted_by_user");
                payload.set("steps_completed", static_cast<int>(i + 1));
                payload.set("total_steps", static_cast<int>(parsed.size()));
                payload.set("results", std::move(step_results));
                return finalize_tool("batch", std::nullopt, args, std::move(payload), std::nullopt, true);
            }
        }
    }

    if (!config_.input.dry_run && config_.input.post_action_delay > 0.0) {
        if (abort_state_.wait_abortable(config_.input.post_action_delay)) {
            return aborted_response("batch", args);
        }
    }

    JsonValue payload = JsonValue::make_object();
    payload.set("status", all_dry_run ? "dry_run" : "ok");
    payload.set("action", "batch");
    payload.set("steps_completed", static_cast<int>(parsed.size()));
    payload.set("total_steps", static_cast<int>(parsed.size()));
    payload.set("results", std::move(step_results));
    return attach_fresh_screenshot(
        std::move(payload),
        "batch",
        last_app.empty() ? std::nullopt : std::optional<std::string_view>(last_app),
        args,
        false,
        true);
}

ToolResult ComputerUseService::call_tool(std::string_view name, const JsonValue& raw_args) {
    JsonValue args = raw_args.is_null() ? JsonValue::make_object() : raw_args;
    if (!args.is_object()) {
        return validation_error(name, args, "Tool arguments must be a JSON object");
    }

    if (name == "screenshot") return tool_screenshot(args);
    if (name == "batch") return tool_batch(args);
    if (name == "draw_strokes") return tool_draw_strokes(args);
    if (name == "click") return tool_click(args);
    if (name == "double_click") return tool_double_click(args);
    if (name == "right_click") return tool_right_click(args);
    if (name == "mouse_move") return tool_mouse_move(args);
    if (name == "drag") return tool_drag(args);
    if (name == "scroll") return tool_scroll(args);
    if (name == "type_text") return tool_type_text(args);
    if (name == "key") return tool_key(args);
    if (name == "wait") return tool_wait(args);
    if (name == "cursor_position") return tool_cursor_position(args);
    if (name == "zoom") return tool_zoom(args);
    if (name == "list_apps") return tool_list_apps(args);
    if (name == "request_app_access") return tool_request_app_access(args);
    if (name == "launch_app") return tool_launch_app(args);

    JsonValue payload = JsonValue::make_object();
    payload.set("status", "unknown_tool");
    payload.set("error", "Unknown tool: " + std::string(name));
    return finalize_tool(name, std::nullopt, args, std::move(payload), std::nullopt, true);
}

JsonValue ComputerUseService::list_tools_payload() const {
    JsonValue tools = JsonValue::make_array();

    auto add_tool = [&](std::string_view name, std::string_view summary, JsonValue schema) {
        JsonValue t = JsonValue::make_object();
        t.set("name", std::string(name));
        t.set("description", tool_description(summary));
        t.set("inputSchema", std::move(schema));
        tools.push_back(std::move(t));
    };

    // 1. screenshot
    add_tool("screenshot", "Capture a fresh screenshot of the display.", make_schema_object(JsonValue::make_object()));

    // 2. batch
    {
        JsonValue step_props = JsonValue::make_object();
        JsonValue act = JsonValue::make_object();
        act.set("type", "string");
        JsonValue act_enum = JsonValue::make_array();
        for (const char* a : {"click", "double_click", "right_click", "mouse_move", "drag", "scroll", "type_text", "key", "wait"}) {
            act_enum.push_back(a);
        }
        act.set("enum", std::move(act_enum));
        step_props.set("action", std::move(act));
        step_props.set("x", schema_type("number"));
        step_props.set("y", schema_type("number"));
        step_props.set("x1", schema_type("number"));
        step_props.set("y1", schema_type("number"));
        step_props.set("x2", schema_type("number"));
        step_props.set("y2", schema_type("number"));
        step_props.set("button", schema_button());
        step_props.set("dx", schema_type("integer"));
        step_props.set("dy", schema_type("integer"));
        step_props.set("text", schema_type("string"));
        step_props.set("combo", schema_type("string"));
        step_props.set("seconds", schema_type("number"));
        step_props.set("duration", schema_type("number"));
        step_props.set("steps", schema_type("integer"));

        JsonValue actions_schema = JsonValue::make_object();
        actions_schema.set("type", "array");
        actions_schema.set("minItems", 1);
        actions_schema.set("maxItems", 25);
        actions_schema.set("items", make_schema_object(std::move(step_props), {"action"}));

        JsonValue props = JsonValue::make_object();
        props.set("actions", std::move(actions_schema));
        add_tool("batch", "Execute 1..25 sequential GUI actions with a single verification screenshot at the end.",
                 make_schema_object(std::move(props), {"actions"}));
    }

    // 3. draw_strokes
    {
        JsonValue pt_arr = JsonValue::make_object();
        pt_arr.set("type", "array");
        pt_arr.set("items", schema_type("number"));
        pt_arr.set("minItems", 2);
        pt_arr.set("maxItems", 2);

        JsonValue pt_obj_props = JsonValue::make_object();
        pt_obj_props.set("x", schema_type("number"));
        pt_obj_props.set("y", schema_type("number"));
        JsonValue pt_obj = make_schema_object(std::move(pt_obj_props), {"x", "y"});

        JsonValue pt_any = JsonValue::make_object();
        JsonValue one_of = JsonValue::make_array();
        one_of.push_back(std::move(pt_arr));
        one_of.push_back(std::move(pt_obj));
        pt_any.set("oneOf", std::move(one_of));

        JsonValue pts_schema = JsonValue::make_object();
        pts_schema.set("type", "array");
        pts_schema.set("minItems", 1);
        pts_schema.set("maxItems", 2000);
        pts_schema.set("items", pt_any);

        JsonValue pre_schema = JsonValue::make_object();
        pre_schema.set("type", "array");
        pre_schema.set("minItems", 0);
        pre_schema.set("maxItems", 8);
        pre_schema.set("items", std::move(pt_any));

        JsonValue stroke_props = JsonValue::make_object();
        stroke_props.set("points", std::move(pts_schema));
        stroke_props.set("pre_clicks", std::move(pre_schema));
        stroke_props.set("smooth", schema_type("boolean"));
        stroke_props.set("closed", schema_type("boolean"));
        stroke_props.set("button", schema_button());
        stroke_props.set("step_px", schema_type("number"));

        JsonValue strokes_arr = JsonValue::make_object();
        strokes_arr.set("type", "array");
        strokes_arr.set("minItems", 1);
        strokes_arr.set("maxItems", 500);
        strokes_arr.set("items", make_schema_object(std::move(stroke_props), {"points"}));

        JsonValue props = JsonValue::make_object();
        props.set("strokes", std::move(strokes_arr));
        props.set("point_delay_ms", schema_type("number"));
        props.set("stroke_delay_ms", schema_type("number"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("draw_strokes",
                 "Draw one or more smooth multi-point strokes (with optional pre_clicks for tool/color selection) at high speed.",
                 make_schema_object(std::move(props), {"strokes"}));
    }

    // 4. click
    {
        JsonValue props = JsonValue::make_object();
        props.set("x", schema_type("number"));
        props.set("y", schema_type("number"));
        props.set("button", schema_button());
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("click", "Click the mouse at (x, y).", make_schema_object(std::move(props), {"x", "y"}));
    }

    // 5. double_click
    {
        JsonValue props = JsonValue::make_object();
        props.set("x", schema_type("number"));
        props.set("y", schema_type("number"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("double_click", "Double-click the left mouse button at (x, y).",
                 make_schema_object(std::move(props), {"x", "y"}));
    }

    // 6. right_click
    {
        JsonValue props = JsonValue::make_object();
        props.set("x", schema_type("number"));
        props.set("y", schema_type("number"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("right_click", "Right-click at (x, y).", make_schema_object(std::move(props), {"x", "y"}));
    }

    // 7. mouse_move
    {
        JsonValue props = JsonValue::make_object();
        props.set("x", schema_type("number"));
        props.set("y", schema_type("number"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("mouse_move", "Move the mouse cursor to (x, y).",
                 make_schema_object(std::move(props), {"x", "y"}));
    }

    // 8. drag
    {
        JsonValue props = JsonValue::make_object();
        props.set("x1", schema_type("number"));
        props.set("y1", schema_type("number"));
        props.set("x2", schema_type("number"));
        props.set("y2", schema_type("number"));
        props.set("button", schema_button());
        props.set("duration", schema_type("number"));
        props.set("steps", schema_type("integer"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("drag", "Press and drag a mouse button from (x1, y1) to (x2, y2).",
                 make_schema_object(std::move(props), {"x1", "y1", "x2", "y2"}));
    }

    // 9. scroll
    {
        JsonValue props = JsonValue::make_object();
        props.set("x", schema_type("number"));
        props.set("y", schema_type("number"));
        props.set("dx", schema_type("integer"));
        props.set("dy", schema_type("integer"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("scroll", "Scroll horizontally (dx) and vertically (dy) at (x, y).",
                 make_schema_object(std::move(props), {"x", "y"}));
    }

    // 10. type_text
    {
        JsonValue props = JsonValue::make_object();
        props.set("text", schema_type("string"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("type_text", "Type Unicode text into the currently focused approved window.",
                 make_schema_object(std::move(props), {"text"}));
    }

    // 11. key
    {
        JsonValue props = JsonValue::make_object();
        props.set("combo", schema_type("string"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("key", "Press and release a key or shortcut combination (e.g., 'ctrl+c', 'enter').",
                 make_schema_object(std::move(props), {"combo"}));
    }

    // 12. wait
    {
        JsonValue props = JsonValue::make_object();
        props.set("seconds", schema_type("number"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("wait", "Pause for up to 10 seconds before capturing a fresh screenshot.",
                 make_schema_object(std::move(props), {"seconds"}));
    }

    // 13. cursor_position
    add_tool("cursor_position", "Return the current cursor position and a fresh screenshot.",
             make_schema_object(JsonValue::make_object()));

    // 14. zoom
    {
        JsonValue props = JsonValue::make_object();
        props.set("x1", schema_type("number"));
        props.set("y1", schema_type("number"));
        props.set("x2", schema_type("number"));
        props.set("y2", schema_type("number"));
        add_tool("zoom", "Capture a high-resolution zoomed crop of the box (x1, y1, x2, y2).",
                 make_schema_object(std::move(props), {"x1", "y1", "x2", "y2"}));
    }

    // 15. list_apps
    add_tool("list_apps", "List visible applications, their category, policy caps, and session approval tier.",
             make_schema_object(JsonValue::make_object()));

    // 16. request_app_access
    {
        JsonValue props = JsonValue::make_object();
        props.set("app_name", schema_type("string"));
        JsonValue tier = JsonValue::make_object();
        tier.set("type", "string");
        JsonValue te = JsonValue::make_array();
        te.push_back("view_only");
        te.push_back("click_only");
        te.push_back("full");
        tier.set("enum", std::move(te));
        props.set("tier", std::move(tier));
        add_tool("request_app_access",
                 "Request session-only user approval via native confirmation dialog for an app and tier (restores minimized windows).",
                 make_schema_object(std::move(props), {"app_name", "tier"}));
    }

    // 17. launch_app
    {
        JsonValue props = JsonValue::make_object();
        props.set("target", schema_type("string"));
        props.set("args", schema_type("string"));
        props.set("wait_seconds", schema_type("number"));
        props.set("include_screenshot", schema_include_screenshot());
        add_tool("launch_app",
                 "Launch a desktop app or open an http/https URL directly on the user's interactive desktop (or restore/focus it if already running), with native confirmation and session access.",
                 make_schema_object(std::move(props), {"target"}));
    }

    JsonValue out = JsonValue::make_object();
    out.set("tools", std::move(tools));
    return out;
}

std::optional<JsonValue> ComputerUseService::handle_jsonrpc_request(const JsonValue& msg) {
    if (!msg.is_object()) {
        return make_jsonrpc_error(JsonValue(nullptr), -32600, "Invalid Request");
    }

    const bool has_id = msg.contains("id");
    const JsonValue id = has_id ? msg.at("id") : JsonValue(nullptr);

    const JsonValue* method_val = msg.find("method");
    if (!method_val || !method_val->is_string()) {
        if (!has_id) {
            return std::nullopt;
        }
        return make_jsonrpc_error(id, -32600, "Invalid Request: missing method");
    }

    const std::string& method = method_val->as_string();

    // Notifications (no id) emit NO response!
    if (!has_id) {
        return std::nullopt;
    }

    const JsonValue* params = msg.find("params");

    if (method == "initialize") {
        std::string proto = std::string(DEFAULT_PROTOCOL_VERSION);
        if (params && params->is_object()) {
            const JsonValue* pv = params->find("protocolVersion");
            if (pv && pv->is_string() && !pv->as_string().empty()) {
                proto = pv->as_string();
            }
        }
        JsonValue tools_cap = JsonValue::make_object();
        tools_cap.set("listChanged", false);
        JsonValue caps = JsonValue::make_object();
        caps.set("tools", std::move(tools_cap));

        JsonValue info = JsonValue::make_object();
        info.set("name", std::string(SERVER_NAME));
        info.set("version", std::string(SERVER_VERSION));

        JsonValue result = JsonValue::make_object();
        result.set("protocolVersion", std::move(proto));
        result.set("capabilities", std::move(caps));
        result.set("serverInfo", std::move(info));
        return make_jsonrpc_result(id, std::move(result));
    }

    if (method == "ping") {
        return make_jsonrpc_result(id, JsonValue::make_object());
    }

    if (method == "resources/list") {
        JsonValue result = JsonValue::make_object();
        result.set("resources", JsonValue::make_array());
        return make_jsonrpc_result(id, std::move(result));
    }

    if (method == "prompts/list") {
        JsonValue result = JsonValue::make_object();
        result.set("prompts", JsonValue::make_array());
        return make_jsonrpc_result(id, std::move(result));
    }

    if (method == "tools/list") {
        return make_jsonrpc_result(id, list_tools_payload());
    }

    if (method == "tools/call") {
        if (!params || !params->is_object()) {
            return make_jsonrpc_error(id, -32602, "Invalid params: expected object");
        }
        const JsonValue* name_val = params->find("name");
        if (!name_val || !name_val->is_string() || name_val->as_string().empty()) {
            return make_jsonrpc_error(id, -32602, "Invalid params: missing tool name");
        }
        JsonValue tool_args = JsonValue::make_object();
        if (const JsonValue* av = params->find("arguments")) {
            if (!av->is_null()) {
                if (!av->is_object()) {
                    return make_jsonrpc_error(id, -32602, "Invalid params: 'arguments' must be an object");
                }
                tool_args = *av;
            }
        }
        ToolResult tr = call_tool(name_val->as_string(), tool_args);
        return make_jsonrpc_result(id, tr.to_mcp_result());
    }

    return make_jsonrpc_error(id, -32601, "Method not found: " + method);
}

void ComputerUseService::run_stdio_loop(std::istream& in, std::ostream& out) {
    std::string line;
    while (std::getline(in, line)) {
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (line.empty()) {
            continue;
        }
        JsonValue req;
        try {
            req = parse_json(line);
        } catch (const std::exception& exc) {
            JsonValue err = make_jsonrpc_error(
                JsonValue(nullptr), -32700, std::string("Parse error: ") + exc.what());
            out << dump_json(err) << '\n';
            out.flush();
            continue;
        }

        auto resp = handle_jsonrpc_request(req);
        if (resp.has_value()) {
            out << dump_json(*resp) << '\n';
            out.flush();
        }
    }
}

JsonValue write_startup_diagnostics(
    ComputerUseService& service,
    std::string_view lock_status,
    std::string_view lock_error,
    const std::string& explicit_log_path) {
    std::filesystem::path target_path;
    if (!explicit_log_path.empty()) {
        target_path = resolve_project_path(service.config(), explicit_log_path);
    } else {
        std::string env_path = get_env_utf8("AGY_CU_STARTUP_LOG");
        if (!env_path.empty()) {
            target_path = resolve_project_path(service.config(), env_path);
        } else {
            target_path = resolve_project_path(service.config(), service.config().safety.startup_log_path);
        }
    }

    auto chain = get_self_ancestor_chain();
    std::string desktop_name = get_current_desktop_name();
    std::string desktop_lower = desktop_name;
    std::transform(desktop_lower.begin(), desktop_lower.end(), desktop_lower.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    bool is_interactive_default = (desktop_lower == "default");

    JsonValue primary_geom = JsonValue(nullptr);
    std::string geom_error;
    try {
        primary_geom = service.capture().get_geometry(0).to_json();
    } catch (const std::exception& exc) {
        geom_error = exc.what();
    }

    const auto& excluded_ancestors = service.approval_manager().excluded_ancestor_entries();
    const auto& always_exclude = service.approval_manager().always_exclude_processes();
    auto exclusion_warnings = audit_exclusion_set(excluded_ancestors, always_exclude);

    JsonValue excluded_visible = JsonValue::make_array();
    try {
        auto visible = service.get_windows();
        auto excluded_hwnds = service.window_isolator().excluded_hwnds_for_capture(visible);
        for (const auto& w : visible) {
            if (excluded_hwnds.count(w.hwnd) > 0) {
                JsonValue ew = JsonValue::make_object();
                ew.set("hwnd", static_cast<int64_t>(w.hwnd));
                ew.set("pid", static_cast<int64_t>(w.pid));
                ew.set("process_name", w.process_name);
                ew.set("title", w.title);
                excluded_visible.push_back(std::move(ew));
            }
        }
    } catch (const std::exception& exc) {
        std::cerr << "[WARN] Failed enumerating visible windows during startup diagnostics: "
                  << exc.what() << "\n";
    }

    JsonValue parent_chain_json = JsonValue::make_array();
    for (const auto& [pid, name] : chain) {
        JsonValue item = JsonValue::make_object();
        item.set("pid", static_cast<int64_t>(pid));
        item.set("name", name);
        parent_chain_json.push_back(std::move(item));
    }

    JsonValue excluded_anc_json = JsonValue::make_array();
    for (const auto& [pid, name] : excluded_ancestors) {
        JsonValue item = JsonValue::make_object();
        item.set("pid", static_cast<int64_t>(pid));
        item.set("name", name);
        excluded_anc_json.push_back(std::move(item));
    }

    JsonValue always_excl_json = JsonValue::make_array();
    for (const auto& p : always_exclude) {
        always_excl_json.push_back(p);
    }

    JsonValue warnings_json = JsonValue::make_array();
    for (const auto& w : exclusion_warnings) {
        warnings_json.push_back(w);
        std::cerr << "[WARN] ALERT: " << w << "\n";
    }

    JsonValue cfg_sum = JsonValue::make_object();
    cfg_sum.set("dry_run", service.config().input.dry_run);
    cfg_sum.set("allow_unapproved", service.config().input.allow_unapproved);
    cfg_sum.set("coordinate_mode", service.config().capture.coordinate_mode);
    cfg_sum.set("window_isolation_mode", service.config().safety.window_isolation_mode);
    cfg_sum.set("max_actions_per_minute", service.config().safety.max_actions_per_minute);
    cfg_sum.set("max_approval_prompts_per_minute", service.config().safety.max_approval_prompts_per_minute);
    cfg_sum.set("max_actions_without_change", service.config().safety.max_actions_without_change);
    cfg_sum.set("audit_log_path", service.config().safety.audit_log_path);
    cfg_sum.set("save_screenshots", service.config().debug.save_screenshots);
    cfg_sum.set("screenshots_dir", service.config().debug.screenshots_dir);

    std::string ts = utc_iso8601_now();
    JsonValue payload = JsonValue::make_object();
    payload.set("timestamp", ts);
    payload.set("executable", get_executable_path_utf8());
    payload.set("server_version", std::string(SERVER_VERSION));
    payload.set("cwd", std::filesystem::current_path().string());
    payload.set("pid", static_cast<int64_t>(GetCurrentProcessId()));
    payload.set("parent_chain", std::move(parent_chain_json));
    payload.set("desktop_name", desktop_name);
    payload.set("is_interactive_default_desktop", is_interactive_default);
    payload.set("process_elevated", is_current_process_elevated());
    payload.set("awareness_enabled", service.capture().dpi_aware());
    payload.set("primary_monitor_geometry", std::move(primary_geom));
    if (!geom_error.empty()) {
        payload.set("primary_monitor_geometry_error", geom_error);
    }
    payload.set("excluded_ancestor_processes", std::move(excluded_anc_json));
    payload.set("always_exclude_processes", std::move(always_excl_json));
    payload.set("excluded_visible_windows", std::move(excluded_visible));
    payload.set("exclusion_warnings", std::move(warnings_json));
    payload.set("lock_path", service.session_lock().lock_path().string());
    payload.set("lock_status", std::string(lock_status));
    if (!lock_error.empty()) {
        payload.set("lock_error", std::string(lock_error));
    } else {
        payload.set("lock_error", JsonValue(nullptr));
    }
    payload.set("config_summary", std::move(cfg_sum));

    std::error_code ec;
    std::filesystem::create_directories(target_path.parent_path(), ec);
    std::ofstream ofs(target_path, std::ios::app | std::ios::binary);
    if (ofs) {
        ofs << "=== agy-computer-use startup diagnostics (" << ts << ") ===\n";
        ofs << "pid=" << GetCurrentProcessId()
            << " desktop='" << desktop_name << "'"
            << " interactive_default=" << (is_interactive_default ? "true" : "false")
            << " lock_status=" << lock_status << "\n";
        ofs << dump_json(payload, 2) << "\n\n";
        ofs.flush();
    }

    return payload;
}

}  // namespace agy
