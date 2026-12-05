#include "approvals.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <tlhelp32.h>

#include <algorithm>
#include <cctype>
#include <stdexcept>
#include <unordered_map>

namespace agy {
namespace {

std::string ascii_lower(std::string_view sv) {
    std::string out;
    out.reserve(sv.size());
    for (unsigned char c : sv) {
        out.push_back(static_cast<char>(std::tolower(c)));
    }
    return out;
}

std::string trim_ascii(std::string_view sv) {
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

std::wstring utf8_to_wide(std::string_view utf8) {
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

const std::unordered_set<std::string>& hardcoded_always_excluded() {
    static const std::unordered_set<std::string> kSet = {"antigravity", "agy"};
    return kSet;
}

const std::unordered_set<std::string>& never_exclude_shell_set() {
    static const std::unordered_set<std::string> kSet = {
        "explorer",
        "services",
        "winlogon",
        "dwm",
        "csrss",
        "smss",
        "wininit",
        "lsass",
        "svchost",
        "system",
        "system idle process",
        "registry",
        "fontdrvhost",
        "sihost",
        "taskhostw",
        "shellexperiencehost",
        "startmenuexperiencehost",
        "searchhost",
        "runtimebroker",
        "userinit",
    };
    return kSet;
}

const std::unordered_set<std::string>& expected_runtime_hosts() {
    static const std::unordered_set<std::string> kSet = {
        "python",
        "pythonw",
        "py",
        "uv",
        "agy-computer-use",
        "agy-computer-use-native",
    };
    return kSet;
}

const std::unordered_set<std::string>& browser_apps() {
    static const std::unordered_set<std::string> kSet = {
        "chrome",
        "msedge",
        "firefox",
        "brave",
        "opera",
        "vivaldi",
        "arc",
        "safari",
        "iexplore",
        "chromium",
        "waterfox",
        "tor",
    };
    return kSet;
}

const std::unordered_set<std::string>& finance_apps() {
    static const std::unordered_set<std::string> kSet = {
        "thinkorswim",
        "tws",
        "ibgateway",
        "metatrader",
        "mt4",
        "mt5",
        "terminal64",
        "ninjatrader",
        "tradingview",
        "coinbase",
        "binance",
        "robinhood",
        "fidelity",
        "schwab",
        "etrade",
        "quicken",
        "quickbooks",
        "gnucash",
        "ledger live",
        "trezor",
    };
    return kSet;
}

const std::unordered_set<std::string>& terminal_apps() {
    static const std::unordered_set<std::string> kSet = {
        "windowsterminal",
        "wt",
        "cmd",
        "powershell",
        "pwsh",
        "conhost",
        "mintty",
        "alacritty",
        "wezterm-gui",
        "kitty",
        "iterm2",
        "hyper",
        "tabby",
        "warp",
    };
    return kSet;
}

const std::unordered_set<std::string>& ide_apps() {
    static const std::unordered_set<std::string> kSet = {
        "code",
        "code-insiders",
        "cursor",
        "windsurf",
        "pycharm64",
        "idea64",
        "webstorm64",
        "clion64",
        "goland64",
        "rider64",
        "devenv",
        "sublime_text",
        "zed",
        "neovide",
        "emacs",
        "eclipse",
    };
    return kSet;
}

const std::unordered_set<std::string>& file_manager_apps() {
    static const std::unordered_set<std::string> kSet = {
        "explorer",
        "totalcmd",
        "totalcmd64",
        "doublecmd",
        "dopus",
        "files",
        "onecommander",
        "finder",
        "nautilus",
        "dolphin",
        "thunar",
    };
    return kSet;
}

const std::unordered_set<std::string>& system_settings_apps() {
    static const std::unordered_set<std::string> kSet = {
        "systemsettings",
        "control",
        "mmc",
        "regedit",
        "taskmgr",
        "services",
        "gpedit",
        "msconfig",
        "secpol",
        "perfmon",
        "compmgmt",
        "diskmgmt",
        "devmgmt",
    };
    return kSet;
}

bool is_antigravity_host_key(const std::string& app_key) {
    return hardcoded_always_excluded().count(app_key) > 0 ||
           app_key.rfind("language_server", 0) == 0;
}

bool is_terminal_host_key(const std::string& app_key) {
    if (never_exclude_shell_set().count(app_key) > 0) {
        return false;
    }
    return terminal_apps().count(app_key) > 0 || app_key == "openconsole";
}

bool is_expected_host_key(const std::string& app_key) {
    return expected_runtime_hosts().count(app_key) > 0 ||
           is_antigravity_host_key(app_key) ||
           is_terminal_host_key(app_key);
}

bool is_granted_tier(std::string_view tier) {
    return tier == "view_only" || tier == "click_only" || tier == "full";
}

std::string tier_description(std::string_view tier) {
    if (tier == "view_only") {
        return "View screenshots and zoomed regions only (no mouse or keyboard input).";
    }
    if (tier == "click_only") {
        return "View screenshots plus mouse movement, clicks, drags, and scrolling (no keyboard typing).";
    }
    return "View screenshots plus full mouse and keyboard input.";
}

std::string category_warning_text(
    const std::string& category,
    const std::string& display_name,
    std::string_view tier) {
    if (category == "browser") {
        return "HIGH-RISK WARNING (Browser): Granting interactive access allows the agent to "
               "click links, navigate pages, and interact with logged-in browser sessions. "
               "Do not approve on banking, password manager, or sensitive account tabs.";
    }
    if (category == "terminal") {
        return "HIGH-RISK WARNING (Terminal): Granting access allows the agent to interact "
               "with a command shell where arbitrary commands could be triggered. "
               "Keyboard typing remains blocked by policy.";
    }
    if (category == "ide") {
        return "HIGH-RISK WARNING (IDE / Editor): Granting access allows the agent to click "
               "controls inside an editor or integrated workspace that can run tasks or "
               "modify source files. Keyboard typing remains blocked by policy.";
    }
    if (category == "file_manager") {
        return "HIGH-RISK WARNING (File Manager): Granting access allows the agent to "
               "navigate, rename, move, or delete files and folders on this computer.";
    }
    if (category == "system_settings") {
        return "HIGH-RISK WARNING (System Settings / Admin Tool): Granting access allows the "
               "agent to inspect or alter OS configuration, registry, services, or system state.";
    }
    return "HIGH-RISK WARNING (" + category + "): Granting " + std::string(tier) +
           " access to " + display_name + " carries elevated system risk.";
}

std::pair<std::string, std::string> build_prompt_title_and_body(
    std::string_view app_name,
    std::string_view tier,
    const AppClassification& cls) {
    const std::string app_key = normalize_app_key(app_name);
    std::string display_name = trim_ascii(app_name);
    if (display_name.empty()) {
        display_name = app_key.empty() ? "unknown" : app_key;
    }

    const bool has_extra_warning =
        cls.needs_extra_warning ||
        cls.category == "browser" ||
        cls.category == "terminal" ||
        cls.category == "ide" ||
        cls.category == "file_manager" ||
        cls.category == "system_settings";

    std::string title = "Computer Use Approval: " + display_name + " [" + std::string(tier) + "]";
    std::string body;
    body += "Allow agy-computer-use to access '" + display_name + "'?\n\n";
    body += "Application: " + display_name + " (key: " + app_key + ")\n";
    body += "Category: " + cls.category + "\n";
    body += "Requested Tier: " + std::string(tier) + "\n";
    body += "Permissions: " + tier_description(tier) + "\n\n";
    body += "SESSION-ONLY NOTICE: This approval applies ONLY to the current session "
            "in memory and is never written to disk.\n";
    if (has_extra_warning) {
        body += "\n" + category_warning_text(cls.category, display_name, tier) + "\n";
    }
    body += "\nSelect Yes to approve for this session, or No to deny.";
    return {title, body};
}

bool native_confirmation_dialog(const std::string& title, const std::string& body) {
    const std::string desktop = ascii_lower(get_current_desktop_name());
    if (desktop != "default") {
        return false;
    }
    const std::wstring wtitle = utf8_to_wide(title);
    const std::wstring wbody = utf8_to_wide(body);
    const UINT flags =
        MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_TOPMOST | MB_SETFOREGROUND;
    const int res = MessageBoxW(nullptr, wbody.c_str(), wtitle.c_str(), flags);
    return res == IDYES;
}

std::vector<std::pair<uint32_t, std::string>> select_safe_host_ancestors(
    const std::vector<std::pair<uint32_t, std::string>>& raw_chain) {
    std::vector<std::pair<uint32_t, std::string>> safe_prefix;
    std::vector<std::string> keys;
    safe_prefix.reserve(raw_chain.size());
    keys.reserve(raw_chain.size());

    for (const auto& [pid, name] : raw_chain) {
        const std::string key = normalize_app_key(name);
        if (never_exclude_shell_set().count(key) > 0) {
            break;
        }
        safe_prefix.emplace_back(pid, name);
        keys.push_back(key);
    }

    if (safe_prefix.empty()) {
        return {};
    }

    int last_agent_idx = -1;
    for (int i = 0; i < static_cast<int>(keys.size()); ++i) {
        if (is_antigravity_host_key(keys[static_cast<size_t>(i)])) {
            last_agent_idx = i;
        }
    }

    size_t end_count = 1;
    if (last_agent_idx >= 0) {
        int end_idx = last_agent_idx;
        if (end_idx + 1 < static_cast<int>(keys.size()) &&
            is_terminal_host_key(keys[static_cast<size_t>(end_idx + 1)])) {
            ++end_idx;
        }
        end_count = static_cast<size_t>(end_idx + 1);
    } else {
        int last_term_idx = -1;
        for (int i = 0; i < static_cast<int>(keys.size()); ++i) {
            if (is_terminal_host_key(keys[static_cast<size_t>(i)])) {
                last_term_idx = i;
            }
        }
        if (last_term_idx >= 0) {
            end_count = static_cast<size_t>(last_term_idx + 1);
        }
    }

    std::vector<std::pair<uint32_t, std::string>> selected;
    selected.reserve(end_count);
    for (size_t i = 0; i < end_count; ++i) {
        if (never_exclude_shell_set().count(keys[i]) == 0) {
            selected.push_back(safe_prefix[i]);
        }
    }
    return selected;
}

}  // namespace

int tier_rank(std::string_view tier) {
    if (tier == "unapproved") return 0;
    if (tier == "view_only") return 1;
    if (tier == "click_only") return 2;
    if (tier == "full") return 3;
    return -1;
}

std::string required_tier_for_action(std::string_view action) {
    const std::string norm = ascii_lower(trim_ascii(action));
    if (norm == "screenshot" || norm == "zoom" || norm == "cursor_position" || norm == "wait") {
        return "view_only";
    }
    if (norm == "click" || norm == "double_click" || norm == "right_click" ||
        norm == "mouse_move" || norm == "drag" || norm == "scroll" || norm == "draw_strokes") {
        return "click_only";
    }
    if (norm == "type_text" || norm == "key") {
        return "full";
    }
    throw std::invalid_argument("Unknown action: " + std::string(action));
}

std::string normalize_app_key(std::string_view name) {
    std::string key = ascii_lower(trim_ascii(name));
    if (key.size() >= 4 && key.compare(key.size() - 4, 4, ".exe") == 0) {
        key.erase(key.size() - 4);
    }
    return key;
}

bool is_never_exclude_shell_process(std::string_view app_key) {
    return never_exclude_shell_set().count(normalize_app_key(app_key)) > 0;
}

std::vector<std::pair<uint32_t, std::string>> get_self_ancestor_chain() {
    struct ProcInfo {
        uint32_t parent_pid = 0;
        std::string exe_name;
    };

    std::unordered_map<uint32_t, ProcInfo> table;
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap != INVALID_HANDLE_VALUE) {
        PROCESSENTRY32W entry{};
        entry.dwSize = sizeof(PROCESSENTRY32W);
        if (Process32FirstW(snap, &entry)) {
            do {
                ProcInfo info;
                info.parent_pid = static_cast<uint32_t>(entry.th32ParentProcessID);
                info.exe_name = wide_to_utf8(entry.szExeFile);
                table[static_cast<uint32_t>(entry.th32ProcessID)] = std::move(info);
            } while (Process32NextW(snap, &entry));
        }
        CloseHandle(snap);
    }

    std::vector<std::pair<uint32_t, std::string>> chain;
    std::unordered_set<uint32_t> visited;
    uint32_t current_pid = static_cast<uint32_t>(GetCurrentProcessId());

    while (current_pid != 0 && visited.insert(current_pid).second) {
        auto it = table.find(current_pid);
        if (it == table.end()) {
            if (chain.empty()) {
                chain.emplace_back(current_pid, "agy-computer-use.exe");
            }
            break;
        }
        const std::string& exe_name = it->second.exe_name;
        const std::string key = normalize_app_key(exe_name);
        if (never_exclude_shell_set().count(key) > 0) {
            break;
        }
        chain.emplace_back(current_pid, exe_name);
        current_pid = it->second.parent_pid;
    }

    return chain;
}

std::vector<std::string> audit_exclusion_set(
    const std::vector<std::pair<uint32_t, std::string>>& ancestor_entries,
    const std::vector<std::string>& always_exclude) {
    std::vector<std::string> warnings;

    for (const auto& [pid, name] : ancestor_entries) {
        const std::string key = normalize_app_key(name);
        const std::string label = !name.empty() ? name : (!key.empty() ? key : ("pid=" + std::to_string(pid)));
        if (never_exclude_shell_set().count(key) > 0) {
            warnings.push_back(
                "CRITICAL: OS/shell process '" + label + "' (pid=" + std::to_string(pid) +
                ", key='" + key + "') is in excluded_ancestor_entries; shell processes must never be excluded.");
        } else if (!is_expected_host_key(key)) {
            warnings.push_back(
                "WARNING: Unexpected non-host process '" + label + "' (pid=" + std::to_string(pid) +
                ", key='" + key + "') is in excluded_ancestor_entries.");
        }
    }

    for (const auto& proc_name : always_exclude) {
        const std::string key = normalize_app_key(proc_name);
        if (key.empty()) {
            continue;
        }
        if (never_exclude_shell_set().count(key) > 0) {
            warnings.push_back(
                "CRITICAL: OS/shell process '" + proc_name + "' (key='" + key +
                "') is configured in always_exclude_processes; shell processes must never be excluded.");
        } else if (!is_expected_host_key(key)) {
            warnings.push_back(
                "WARNING: Unexpected non-host process '" + proc_name + "' (key='" + key +
                "') is configured in always_exclude_processes.");
        }
    }

    return warnings;
}

AppClassification classify_app(
    std::string_view process_name,
    const std::vector<std::string>& always_exclude_processes,
    uint32_t pid,
    const std::unordered_set<uint32_t>* self_ancestor_pids) {
    if (pid != 0 && self_ancestor_pids != nullptr && self_ancestor_pids->count(pid) > 0) {
        return {"always_excluded", "unapproved", true};
    }

    const std::string app_key = normalize_app_key(process_name);
    if (hardcoded_always_excluded().count(app_key) > 0) {
        return {"always_excluded", "unapproved", true};
    }
    for (const auto& entry : always_exclude_processes) {
        const std::string norm = normalize_app_key(entry);
        if (!norm.empty() && norm == app_key) {
            return {"always_excluded", "unapproved", true};
        }
    }

    if (browser_apps().count(app_key) > 0) {
        return {"browser", "full", true};
    }
    if (finance_apps().count(app_key) > 0) {
        return {"finance", "view_only", false};
    }
    if (terminal_apps().count(app_key) > 0) {
        return {"terminal", "click_only", true};
    }
    if (ide_apps().count(app_key) > 0) {
        return {"ide", "click_only", true};
    }
    if (file_manager_apps().count(app_key) > 0) {
        return {"file_manager", "full", true};
    }
    if (system_settings_apps().count(app_key) > 0) {
        return {"system_settings", "full", true};
    }

    return {"general", "full", false};
}

ApprovalManager::ApprovalManager(
    std::vector<std::string> always_exclude_processes,
    bool auto_prompt,
    int max_prompts_per_minute,
    DialogFn dialog_fn,
    std::optional<std::vector<std::pair<uint32_t, std::string>>> self_ancestors)
    : always_exclude_processes_(std::move(always_exclude_processes)),
      auto_prompt_(auto_prompt),
      max_prompts_per_minute_(max_prompts_per_minute),
      dialog_fn_(dialog_fn ? std::move(dialog_fn) : DialogFn(native_confirmation_dialog)) {
    if (max_prompts_per_minute_ <= 0) {
        throw std::invalid_argument("max_prompts_per_minute must be > 0");
    }

    if (self_ancestors.has_value()) {
        for (const auto& [pid, name] : *self_ancestors) {
            const std::string key = normalize_app_key(name);
            if (never_exclude_shell_set().count(key) > 0) {
                break;
            }
            excluded_ancestor_entries_.emplace_back(pid, name);
            if (pid != 0) {
                self_ancestor_pids_.insert(pid);
            }
        }
    } else {
        excluded_ancestor_entries_ = select_safe_host_ancestors(get_self_ancestor_chain());
        for (const auto& [pid, _] : excluded_ancestor_entries_) {
            if (pid != 0) {
                self_ancestor_pids_.insert(pid);
            }
        }
    }
}

AppClassification ApprovalManager::classify_internal(
    std::string_view process_name,
    uint32_t pid) const {
    return classify_app(process_name, always_exclude_processes_, pid, &self_ancestor_pids_);
}

void ApprovalManager::grant_for_testing(std::string_view app_name, std::string_view tier) {
    const std::string key = normalize_app_key(app_name);
    if (key.empty()) {
        return;
    }
    std::lock_guard<std::recursive_mutex> lock(state_mutex_);
    if (tier == "unapproved") {
        approvals_.erase(key);
        return;
    }
    if (!is_granted_tier(tier)) {
        throw std::invalid_argument("Invalid tier for grant_for_testing: " + std::string(tier));
    }
    session_denied_.erase(key);
    approvals_[key] = std::string(tier);
}

void ApprovalManager::revoke_all() {
    std::lock_guard<std::recursive_mutex> lock(state_mutex_);
    approvals_.clear();
    session_denied_.clear();
    prompt_timestamps_.clear();
}

std::string ApprovalManager::get_tier(std::string_view app_name) const {
    const std::string key = normalize_app_key(app_name);
    if (key.empty()) {
        return "unapproved";
    }
    std::lock_guard<std::recursive_mutex> lock(state_mutex_);
    auto it = approvals_.find(key);
    return it == approvals_.end() ? "unapproved" : it->second;
}

bool ApprovalManager::is_window_always_excluded(const WindowRect& win) const {
    const auto cls = classify_internal(win.process_name, win.pid);
    return cls.category == "always_excluded";
}

bool ApprovalManager::is_window_approved_for_view(const WindowRect& win) const {
    if (is_window_always_excluded(win)) {
        return false;
    }
    return get_tier(win.process_name) != "unapproved";
}

bool ApprovalManager::is_window_excluded_from_capture(const WindowRect& win) const {
    return !is_window_approved_for_view(win);
}

std::optional<WindowRect> ApprovalManager::resolve_window_at_screen_point(
    int sx,
    int sy,
    const std::vector<WindowRect>& windows) const {
    const WindowRect* best = nullptr;
    for (const auto& win : windows) {
        if (win.minimized || win.right <= win.left || win.bottom <= win.top) {
            continue;
        }
        if (win.left <= sx && sx < win.right && win.top <= sy && sy < win.bottom) {
            if (best == nullptr || win.z_order < best->z_order) {
                best = &win;
            }
        }
    }
    if (best == nullptr) {
        return std::nullopt;
    }
    return *best;
}

std::string ApprovalManager::grant_session_tier(
    std::string_view app_name,
    std::string_view tier,
    uint32_t pid) {
    const std::string app_key = normalize_app_key(app_name);
    if (app_key.empty() || !is_granted_tier(tier)) {
        return "unapproved";
    }
    const AppClassification cls = classify_internal(app_name, pid);
    if (cls.category == "always_excluded" || cls.max_tier == "unapproved") {
        return "unapproved";
    }

    std::string effective_tier(tier);
    if (tier_rank(effective_tier) > tier_rank(cls.max_tier)) {
        effective_tier = cls.max_tier;
    }

    std::lock_guard<std::recursive_mutex> lock(state_mutex_);
    if (session_denied_.count(app_key) > 0) {
        return get_tier(app_name);
    }
    auto it = approvals_.find(app_key);
    if (it == approvals_.end() || tier_rank(effective_tier) > tier_rank(it->second)) {
        approvals_[app_key] = effective_tier;
        return effective_tier;
    }
    return it->second;
}

ApprovalManager::CustomPromptResult ApprovalManager::prompt_user_dialog(
    const std::string& title,
    const std::string& body) {
    std::lock_guard<std::recursive_mutex> prompt_guard(prompt_mutex_);
    {
        std::lock_guard<std::recursive_mutex> state_guard(state_mutex_);
        const auto now = std::chrono::steady_clock::now();
        const auto cutoff = now - std::chrono::seconds(60);
        while (!prompt_timestamps_.empty() && prompt_timestamps_.front() <= cutoff) {
            prompt_timestamps_.pop_front();
        }
        if (static_cast<int>(prompt_timestamps_.size()) >= max_prompts_per_minute_) {
            CustomPromptResult r;
            r.approved = false;
            r.rate_limited = true;
            r.reason = "Approval prompt limit reached (" +
                       std::to_string(max_prompts_per_minute_) +
                       " dialogs per minute). Try again later.";
            return r;
        }
        prompt_timestamps_.push_back(now);
    }

    bool ok = false;
    try {
        ok = dialog_fn_ ? dialog_fn_(title, body) : false;
    } catch (...) {
        ok = false;
    }
    CustomPromptResult r;
    r.approved = ok;
    r.rate_limited = false;
    r.reason = ok ? "User approved." : "User denied.";
    return r;
}

ApprovalDecision ApprovalManager::prompt_for_tier(
    std::string_view app_name,
    std::string_view requested_tier,
    uint32_t pid) {
    const std::string app_str(app_name);
    const std::string tier_str(requested_tier);
    const std::string app_key = normalize_app_key(app_name);

    if (!is_granted_tier(requested_tier)) {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "denied";
        d.reason = "Invalid requested tier: '" + tier_str + "'.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = "unapproved";
        d.required_tier = tier_str;
        d.category = "general";
        return d;
    }

    if (app_key.empty()) {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "denied";
        d.reason = "Cannot approve an empty application name.";
        d.app_name = app_str;
        d.app_key = "";
        d.current_tier = "unapproved";
        d.required_tier = tier_str;
        d.category = "general";
        return d;
    }

    const AppClassification cls = classify_internal(app_name, pid);
    if (cls.category == "always_excluded") {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "always_excluded";
        d.reason = "Application '" + app_str + "' is always excluded from automation.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = "unapproved";
        d.required_tier = tier_str;
        d.category = "always_excluded";
        return d;
    }

    std::lock_guard<std::recursive_mutex> prompt_guard(prompt_mutex_);
    const std::string current_tier = get_tier(app_name);

    if (tier_rank(requested_tier) > tier_rank(cls.max_tier)) {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "policy_blocked";
        d.reason = "Requested tier '" + tier_str + "' exceeds policy maximum '" +
                   cls.max_tier + "' for category '" + cls.category + "'.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = tier_str;
        d.category = cls.category;
        return d;
    }

    if (tier_rank(current_tier) >= tier_rank(requested_tier)) {
        ApprovalDecision d;
        d.allowed = true;
        d.status = "approved";
        d.reason = "Application '" + app_str + "' is already approved at '" + current_tier + "'.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = tier_str;
        d.category = cls.category;
        return d;
    }

    {
        std::lock_guard<std::recursive_mutex> state_guard(state_mutex_);
        if (session_denied_.count(app_key) > 0) {
            ApprovalDecision d;
            d.allowed = false;
            d.status = "denied";
            d.reason = "Application '" + app_str +
                       "' was already denied in this session; re-prompting is refused until the server is restarted.";
            d.app_name = app_str;
            d.app_key = app_key;
            d.current_tier = current_tier;
            d.required_tier = tier_str;
            d.category = cls.category;
            return d;
        }

        const auto now = std::chrono::steady_clock::now();
        const auto cutoff = now - std::chrono::seconds(60);
        while (!prompt_timestamps_.empty() && prompt_timestamps_.front() <= cutoff) {
            prompt_timestamps_.pop_front();
        }
        if (static_cast<int>(prompt_timestamps_.size()) >= max_prompts_per_minute_) {
            ApprovalDecision d;
            d.allowed = false;
            d.status = "rate_limited";
            d.reason = "Approval prompt limit reached (" +
                       std::to_string(max_prompts_per_minute_) +
                       " dialogs per minute). Try again later.";
            d.app_name = app_str;
            d.app_key = app_key;
            d.current_tier = current_tier;
            d.required_tier = tier_str;
            d.category = cls.category;
            return d;
        }
        prompt_timestamps_.push_back(now);
    }

    const auto [title, body] = build_prompt_title_and_body(app_name, requested_tier, cls);
    bool approved = false;
    try {
        approved = dialog_fn_ ? dialog_fn_(title, body) : false;
    } catch (...) {
        approved = false;
    }

    if (!approved) {
        {
            std::lock_guard<std::recursive_mutex> state_guard(state_mutex_);
            session_denied_[app_key] = utc_iso8601_now();
        }
        ApprovalDecision d;
        d.allowed = false;
        d.status = "denied";
        d.reason = "User denied '" + tier_str + "' access for '" + app_str + "'.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = tier_str;
        d.category = cls.category;
        return d;
    }

    {
        std::lock_guard<std::recursive_mutex> state_guard(state_mutex_);
        approvals_[app_key] = tier_str;
    }

    ApprovalDecision d;
    d.allowed = true;
    d.status = "approved";
    d.reason = "User approved '" + app_str + "' at tier '" + tier_str + "' for this session.";
    d.app_name = app_str;
    d.app_key = app_key;
    d.current_tier = tier_str;
    d.required_tier = tier_str;
    d.category = cls.category;
    return d;
}

ApprovalDecision ApprovalManager::check_or_prompt_action(
    std::string_view process_name,
    std::string_view action,
    uint32_t pid,
    bool allow_unapproved) {
    const std::string required_tier = required_tier_for_action(action);
    const std::string app_str(process_name);
    const std::string app_key = normalize_app_key(process_name);
    const AppClassification cls = classify_internal(process_name, pid);

    if (cls.category == "always_excluded") {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "always_excluded";
        d.reason = "Application '" + app_str + "' is always excluded from automation.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = "unapproved";
        d.required_tier = required_tier;
        d.category = "always_excluded";
        return d;
    }

    const std::string current_tier = get_tier(process_name);

    if (tier_rank(required_tier) > tier_rank(cls.max_tier)) {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "policy_blocked";
        d.reason = "Action '" + std::string(action) + "' requires tier '" + required_tier +
                   "', which exceeds policy maximum '" + cls.max_tier +
                   "' for category '" + cls.category + "'.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = required_tier;
        d.category = cls.category;
        return d;
    }

    if (tier_rank(current_tier) >= tier_rank(required_tier)) {
        ApprovalDecision d;
        d.allowed = true;
        d.status = "approved";
        d.reason = "Session approval '" + current_tier + "' permits action '" + std::string(action) + "'.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = required_tier;
        d.category = cls.category;
        return d;
    }

    if (allow_unapproved) {
        ApprovalDecision d;
        d.allowed = true;
        d.status = "approved";
        d.reason = "Action '" + std::string(action) + "' allowed via allow_unapproved override.";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = required_tier;
        d.category = cls.category;
        return d;
    }

    if (!auto_prompt_) {
        ApprovalDecision d;
        d.allowed = false;
        d.status = "unapproved";
        d.reason = "Action '" + std::string(action) + "' requires tier '" + required_tier +
                   "' (current: '" + current_tier + "').";
        d.app_name = app_str;
        d.app_key = app_key;
        d.current_tier = current_tier;
        d.required_tier = required_tier;
        d.category = cls.category;
        return d;
    }

    return prompt_for_tier(process_name, required_tier, pid);
}

ApprovalDecision ApprovalManager::request_access(
    std::string_view app_name,
    std::string_view requested_tier,
    const std::vector<WindowRect>& windows) {
    const std::string app_key = normalize_app_key(app_name);
    uint32_t matched_excluded_pid = 0;
    bool has_match = false;
    bool all_matches_excluded = true;

    if (!app_key.empty()) {
        for (const auto& win : windows) {
            if (normalize_app_key(win.process_name) == app_key) {
                has_match = true;
                if (is_window_always_excluded(win)) {
                    if (matched_excluded_pid == 0 && win.pid != 0) {
                        matched_excluded_pid = win.pid;
                    }
                } else {
                    all_matches_excluded = false;
                }
            }
        }
    }

    const uint32_t pid_for_check = (has_match && all_matches_excluded) ? matched_excluded_pid : 0;
    return prompt_for_tier(app_name, requested_tier, pid_for_check);
}

JsonValue ApprovalManager::list_apps_summary(const std::vector<WindowRect>& windows) const {
    std::vector<std::string> group_order;
    std::unordered_map<std::string, std::vector<const WindowRect*>> grouped;
    for (const auto& win : windows) {
        const std::string app_key = normalize_app_key(win.process_name);
        auto [it, inserted] = grouped.emplace(app_key, std::vector<const WindowRect*>{});
        if (inserted) {
            group_order.push_back(app_key);
        }
        it->second.push_back(&win);
    }

    std::unordered_set<std::string> denied_keys;
    {
        std::lock_guard<std::recursive_mutex> lock(state_mutex_);
        for (const auto& [k, _] : session_denied_) {
            denied_keys.insert(k);
        }
    }

    JsonValue result = JsonValue::make_array();
    for (const auto& app_key : group_order) {
        const auto& app_windows = grouped.at(app_key);
        std::string display_name = app_key;
        for (const auto* w : app_windows) {
            if (!trim_ascii(w->process_name).empty()) {
                display_name = w->process_name;
                break;
            }
        }

        bool any_excluded = false;
        bool all_excluded = !app_windows.empty();
        for (const auto* w : app_windows) {
            if (is_window_always_excluded(*w)) {
                any_excluded = true;
            } else {
                all_excluded = false;
            }
        }

        AppClassification cls = classify_internal(display_name, 0);
        if (all_excluded) {
            cls.category = "always_excluded";
            cls.max_tier = "unapproved";
            cls.needs_extra_warning = true;
        }

        const std::string current_tier = all_excluded ? "unapproved" : get_tier(display_name);

        JsonValue pids = JsonValue::make_array();
        std::unordered_set<uint32_t> seen_pids;
        JsonValue titles = JsonValue::make_array();
        int visible_count = 0;
        int minimized_count = 0;
        for (const auto* w : app_windows) {
            if (w->minimized) {
                ++minimized_count;
            } else {
                ++visible_count;
            }
            if (seen_pids.insert(w->pid).second) {
                pids.as_array().emplace_back(static_cast<int64_t>(w->pid));
            }
            titles.as_array().emplace_back(w->title);
        }

        JsonValue untrusted = JsonValue::make_object();
        untrusted.set("data_classification", std::string(DATA_CLASSIFICATION_UNTRUSTED));
        untrusted.set("titles", std::move(titles));

        JsonValue entry = JsonValue::make_object();
        entry.set("app_name", display_name);
        entry.set("app_key", app_key);
        entry.set("category", cls.category);
        entry.set("current_tier", current_tier);
        entry.set("max_allowed_tier", cls.max_tier);
        entry.set("always_excluded", any_excluded);
        entry.set("session_denied", denied_keys.count(app_key) > 0);
        entry.set("needs_extra_warning", cls.needs_extra_warning);
        entry.set("window_count", static_cast<int64_t>(app_windows.size()));
        entry.set("visible_window_count", static_cast<int64_t>(visible_count));
        entry.set("minimized_window_count", static_cast<int64_t>(minimized_count));
        entry.set("minimized", visible_count == 0 && minimized_count > 0);
        entry.set("pids", std::move(pids));
        entry.set("untrusted_window_titles", std::move(untrusted));

        result.as_array().push_back(std::move(entry));
    }

    return result;
}

WindowIsolator::WindowIsolator(ApprovalManager& mgr, std::string mode)
    : mgr_(mgr), mode_(std::move(mode)) {
    if (mode_ != "mask" && mode_ != "hide" && mode_ != "off") {
        throw std::invalid_argument("Unsupported isolation mode: " + mode_);
    }
}

std::unordered_set<uint64_t> WindowIsolator::excluded_hwnds_for_capture(
    const std::vector<WindowRect>& windows) {
    std::unordered_set<uint64_t> excluded;
    for (const auto& win : windows) {
        if (mgr_.is_window_always_excluded(win)) {
            excluded.insert(win.hwnd);
        } else if (mode_ != "off" && !mgr_.is_window_approved_for_view(win)) {
            excluded.insert(win.hwnd);
        }
    }
    return excluded;
}

void WindowIsolator::restore_hidden_windows(bool send_window_commands) {
    std::vector<uint64_t> hwnds;
    {
        std::lock_guard<std::recursive_mutex> lock(mutex_);
        hwnds.swap(hidden_hwnds_);
        command_hidden_hwnds_.clear();
    }

    if (!send_window_commands || hwnds.empty()) {
        return;
    }

    for (uint64_t hwnd_val : hwnds) {
        HWND hwnd = reinterpret_cast<HWND>(static_cast<uintptr_t>(hwnd_val));
        if (hwnd != nullptr) {
            ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        }
    }
}

}  // namespace agy
