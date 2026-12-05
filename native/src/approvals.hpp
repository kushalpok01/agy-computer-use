#pragma once

#include "capture.hpp"
#include "json.hpp"

#include <chrono>
#include <cstdint>
#include <deque>
#include <functional>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace agy {

constexpr std::string_view DATA_CLASSIFICATION_UNTRUSTED = "untrusted_screen_content";

struct AppClassification {
    std::string category = "general";
    std::string max_tier = "full";
    bool needs_extra_warning = false;
};

struct ApprovalDecision {
    bool allowed = false;
    std::string status;
    std::string reason;
    std::string app_name;
    std::string app_key;
    std::string current_tier = "unapproved";
    std::string required_tier = "view_only";
    std::string category = "general";
};

using DialogFn = std::function<bool(const std::string& title, const std::string& body)>;

int tier_rank(std::string_view tier);
std::string required_tier_for_action(std::string_view action);
std::string normalize_app_key(std::string_view name);
bool is_never_exclude_shell_process(std::string_view app_key);

std::vector<std::pair<uint32_t, std::string>> get_self_ancestor_chain();
std::vector<std::string> audit_exclusion_set(
    const std::vector<std::pair<uint32_t, std::string>>& ancestor_entries,
    const std::vector<std::string>& always_exclude);

AppClassification classify_app(
    std::string_view process_name,
    const std::vector<std::string>& always_exclude_processes = {},
    uint32_t pid = 0,
    const std::unordered_set<uint32_t>* self_ancestor_pids = nullptr);

class ApprovalManager {
public:
    explicit ApprovalManager(
        std::vector<std::string> always_exclude_processes = {},
        bool auto_prompt = true,
        int max_prompts_per_minute = 6,
        DialogFn dialog_fn = nullptr,
        std::optional<std::vector<std::pair<uint32_t, std::string>>> self_ancestors = std::nullopt);

    void grant_for_testing(std::string_view app_name, std::string_view tier);
    std::string grant_session_tier(std::string_view app_name, std::string_view tier, uint32_t pid = 0);
    void revoke_all();

    struct CustomPromptResult {
        bool approved = false;
        bool rate_limited = false;
        std::string reason;
    };
    CustomPromptResult prompt_user_dialog(const std::string& title, const std::string& body);

    std::string get_tier(std::string_view app_name) const;
    bool is_window_always_excluded(const WindowRect& win) const;
    bool is_window_approved_for_view(const WindowRect& win) const;
    bool is_window_excluded_from_capture(const WindowRect& win) const;

    std::optional<WindowRect> resolve_window_at_screen_point(
        int sx,
        int sy,
        const std::vector<WindowRect>& windows) const;

    ApprovalDecision check_or_prompt_action(
        std::string_view process_name,
        std::string_view action,
        uint32_t pid = 0,
        bool allow_unapproved = false);

    ApprovalDecision request_access(
        std::string_view app_name,
        std::string_view requested_tier,
        const std::vector<WindowRect>& windows);

    JsonValue list_apps_summary(const std::vector<WindowRect>& windows) const;

    const std::vector<std::pair<uint32_t, std::string>>& excluded_ancestor_entries() const noexcept {
        return excluded_ancestor_entries_;
    }

    const std::vector<std::string>& always_exclude_processes() const noexcept {
        return always_exclude_processes_;
    }

private:
    AppClassification classify_internal(std::string_view process_name, uint32_t pid) const;
    ApprovalDecision prompt_for_tier(
        std::string_view app_name,
        std::string_view requested_tier,
        uint32_t pid);

    std::vector<std::string> always_exclude_processes_;
    bool auto_prompt_ = true;
    int max_prompts_per_minute_ = 6;
    DialogFn dialog_fn_;

    std::vector<std::pair<uint32_t, std::string>> excluded_ancestor_entries_;
    std::unordered_set<uint32_t> self_ancestor_pids_;

    mutable std::recursive_mutex state_mutex_;
    std::recursive_mutex prompt_mutex_;
    std::unordered_map<std::string, std::string> approvals_;
    std::unordered_map<std::string, std::string> session_denied_;
    std::deque<std::chrono::steady_clock::time_point> prompt_timestamps_;
};

class WindowIsolator {
public:
    explicit WindowIsolator(ApprovalManager& mgr, std::string mode = "mask");

    const std::string& mode() const noexcept { return mode_; }

    std::unordered_set<uint64_t> excluded_hwnds_for_capture(
        const std::vector<WindowRect>& windows);

    void restore_hidden_windows(bool send_window_commands = false);

private:
    ApprovalManager& mgr_;
    std::string mode_;
    mutable std::recursive_mutex mutex_;
    std::vector<uint64_t> hidden_hwnds_;
    std::unordered_set<uint64_t> command_hidden_hwnds_;
};

}  // namespace agy
