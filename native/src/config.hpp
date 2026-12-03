#pragma once

#include <filesystem>
#include <string>
#include <vector>

namespace agy {

struct CaptureConfig {
    int max_long_edge = 1280;
    std::string coordinate_mode = "normalized_1000";
    std::string image_format = "JPEG";
    int jpeg_quality = 80;
    int monitor_index = 0;
    std::vector<std::string> always_exclude_processes = {
        "antigravity.exe",
        "agy.exe",
    };
};

struct SafetyConfig {
    std::string killswitch_key = "esc";
    std::string killswitch_secondary_combo = "ctrl+shift+q";
    int max_actions_per_minute = 90;
    int max_approval_prompts_per_minute = 6;
    int max_actions_without_change = 5;
    std::string window_isolation_mode = "mask";
    std::string lock_file = "";
    double lock_heartbeat_seconds = 3.0;
    double lock_stale_seconds = 15.0;
    bool auto_prompt_on_first_action = true;
    std::string abort_reset_token_file = "";
    std::string audit_log_path = "logs/audit.jsonl";
    std::string startup_log_path = "logs/server_startup.log";
};

struct InputConfig {
    std::string driver = "auto";
    bool dry_run = false;
    bool allow_unapproved = false;
    double move_duration = 0.0;
    double drag_duration = 0.25;
    int drag_steps = 20;
    int type_chunk_size = 8;
    double type_chunk_delay = 0.015;
    double post_action_delay = 0.05;
    double batch_step_delay = 0.04;
};

struct DebugConfig {
    bool save_screenshots = false;
    std::string screenshots_dir = "logs/screenshots";
};

struct AppConfig {
    CaptureConfig capture;
    SafetyConfig safety;
    InputConfig input;
    DebugConfig debug;
    std::filesystem::path project_root;
};

AppConfig load_config(const std::string& explicit_path = "");

std::filesystem::path resolve_project_path(
    const AppConfig& cfg,
    const std::string& rel_or_abs);

}  // namespace agy
