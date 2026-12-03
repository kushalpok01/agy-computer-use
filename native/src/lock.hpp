#pragma once

#include "json.hpp"

#include <atomic>
#include <condition_variable>
#include <filesystem>
#include <mutex>
#include <stdexcept>
#include <string>
#include <thread>

namespace agy {

class SessionLockHeldError : public std::runtime_error {
public:
    SessionLockHeldError(const std::string& message, JsonValue holder)
        : std::runtime_error(message), holder_info(std::move(holder)) {}

    JsonValue holder_info;
};

class SessionLock {
public:
    explicit SessionLock(
        std::string lock_path = "",
        double heartbeat_interval = 3.0,
        double stale_timeout = 15.0);

    ~SessionLock();

    SessionLock(const SessionLock&) = delete;
    SessionLock& operator=(const SessionLock&) = delete;
    SessionLock(SessionLock&&) = delete;
    SessionLock& operator=(SessionLock&&) = delete;

    void acquire();
    void release();

    bool is_held() const noexcept;
    std::filesystem::path lock_path() const;

private:
    void heartbeat_loop();
    bool refresh_heartbeat();
    JsonValue build_holder_json(double now_epoch, const std::string& started_at) const;
    bool is_existing_lock_stale(const JsonValue* holder) const;

    std::filesystem::path lock_path_;
    double heartbeat_interval_ = 3.0;
    double stale_timeout_ = 15.0;
    uint32_t pid_ = 0;
    std::string hostname_;
    std::string instance_id_;
    std::string started_at_;

    mutable std::mutex op_mutex_;
    std::mutex cv_mutex_;
    std::condition_variable stop_cv_;
    bool stop_requested_ = false;
    std::atomic<bool> held_{false};
    std::thread heartbeat_thread_;
};

}  // namespace agy
