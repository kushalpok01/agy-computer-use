#include "lock.hpp"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include <chrono>
#include <cstdint>
#include <iomanip>
#include <optional>
#include <random>
#include <sstream>
#include <string_view>

namespace agy {
namespace {

constexpr int kMaxAcquireAttempts = 6;
constexpr const wchar_t* kDefaultLockFilename = L"agy-computer-use.lock";

double epoch_seconds_now() {
    const auto now = std::chrono::system_clock::now().time_since_epoch();
    return std::chrono::duration<double>(now).count();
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

std::string get_local_hostname() {
    wchar_t buf[MAX_COMPUTERNAME_LENGTH + 1] = {};
    DWORD size = MAX_COMPUTERNAME_LENGTH + 1;
    if (GetComputerNameW(buf, &size)) {
        return wide_to_utf8(std::wstring_view(buf, size));
    }
    return "localhost";
}

std::string generate_instance_id() {
    std::random_device rd;
    std::mt19937_64 gen(
        (static_cast<uint64_t>(rd()) << 32) ^
        static_cast<uint64_t>(rd()) ^
        static_cast<uint64_t>(GetCurrentProcessId()) ^
        static_cast<uint64_t>(std::chrono::steady_clock::now().time_since_epoch().count()));
    std::uniform_int_distribution<uint64_t> dist;
    std::ostringstream oss;
    oss << std::hex << std::setfill('0') << std::setw(16) << dist(gen)
        << std::setw(16) << dist(gen);
    return oss.str();
}

std::filesystem::path resolve_default_lock_path(const std::string& lock_path) {
    bool all_ws = true;
    for (unsigned char c : lock_path) {
        if (!std::isspace(c)) {
            all_ws = false;
            break;
        }
    }
    if (!lock_path.empty() && !all_ws) {
        return std::filesystem::path(lock_path);
    }

    wchar_t temp_buf[MAX_PATH + 1] = {};
    DWORD len = GetTempPathW(MAX_PATH + 1, temp_buf);
    if (len > 0 && len <= MAX_PATH) {
        return std::filesystem::path(std::wstring(temp_buf, len)) / kDefaultLockFilename;
    }
    return std::filesystem::temp_directory_path() / kDefaultLockFilename;
}

bool is_pid_alive_windows(uint32_t pid) {
    if (pid == 0) {
        return false;
    }
    HANDLE proc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, static_cast<DWORD>(pid));
    if (proc == nullptr) {
        const DWORD err = GetLastError();
        return err == ERROR_ACCESS_DENIED;
    }
    DWORD exit_code = 0;
    const BOOL ok = GetExitCodeProcess(proc, &exit_code);
    CloseHandle(proc);
    return ok && exit_code == STILL_ACTIVE;
}

std::optional<std::string> read_file_shared(const std::filesystem::path& path) {
    const std::wstring wpath = path.wstring();
    HANDLE h = CreateFileW(
        wpath.c_str(),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr,
        OPEN_EXISTING,
        FILE_ATTRIBUTE_NORMAL,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        return std::nullopt;
    }

    std::string content;
    char buf[4096];
    DWORD read_bytes = 0;
    while (ReadFile(h, buf, sizeof(buf), &read_bytes, nullptr) && read_bytes > 0) {
        content.append(buf, read_bytes);
    }
    CloseHandle(h);
    return content;
}

std::optional<JsonValue> read_holder_json(const std::filesystem::path& path) {
    auto raw = read_file_shared(path);
    if (!raw.has_value()) {
        return std::nullopt;
    }
    bool all_ws = true;
    for (unsigned char c : *raw) {
        if (!std::isspace(c)) {
            all_ws = false;
            break;
        }
    }
    if (all_ws) {
        return std::nullopt;
    }
    try {
        JsonValue parsed = parse_json(*raw);
        if (!parsed.is_object()) {
            return std::nullopt;
        }
        return parsed;
    } catch (...) {
        return std::nullopt;
    }
}

bool write_all_handle(HANDLE h, std::string_view data) {
    size_t written_total = 0;
    while (written_total < data.size()) {
        DWORD chunk = 0;
        const DWORD to_write = static_cast<DWORD>(
            std::min<size_t>(data.size() - written_total, 65536));
        if (!WriteFile(h, data.data() + written_total, to_write, &chunk, nullptr)) {
            return false;
        }
        written_total += chunk;
    }
    FlushFileBuffers(h);
    return true;
}

std::string format_held_error_message(
    const std::filesystem::path& lock_path,
    const JsonValue* holder) {
    if (holder != nullptr && holder->is_object()) {
        const int64_t pid = holder->get_int("pid", 0);
        const std::string host = holder->get_string("hostname", "");
        const std::string started = holder->get_string("started_at", "");
        return "Session lock is already held at " + lock_path.string() +
               " by pid=" + std::to_string(pid) +
               " hostname='" + host + "' started_at=" + started;
    }
    return "Session lock is already held at " + lock_path.string();
}

}  // namespace

SessionLock::SessionLock(
    std::string lock_path,
    double heartbeat_interval,
    double stale_timeout)
    : lock_path_(resolve_default_lock_path(lock_path)),
      heartbeat_interval_(heartbeat_interval),
      stale_timeout_(stale_timeout),
      pid_(static_cast<uint32_t>(GetCurrentProcessId())),
      hostname_(get_local_hostname()),
      instance_id_(generate_instance_id()) {
    if (heartbeat_interval_ <= 0.0) {
        throw std::invalid_argument("heartbeat_interval must be > 0");
    }
    if (stale_timeout_ <= 0.0) {
        throw std::invalid_argument("stale_timeout must be > 0");
    }
}

SessionLock::~SessionLock() {
    try {
        release();
    } catch (...) {
    }
}

bool SessionLock::is_held() const noexcept {
    return held_.load(std::memory_order_acquire);
}

std::filesystem::path SessionLock::lock_path() const {
    return lock_path_;
}

JsonValue SessionLock::build_holder_json(
    double now_epoch,
    const std::string& started_at) const {
    JsonValue obj = JsonValue::make_object();
    obj.set("pid", static_cast<int64_t>(pid_));
    obj.set("hostname", hostname_);
    obj.set("started_at", started_at);
    obj.set("heartbeat_at", now_epoch);
    obj.set("heartbeat", now_epoch);
    obj.set("heartbeat_iso", utc_iso8601_now());
    obj.set("instance_id", instance_id_);
    return obj;
}

bool SessionLock::is_existing_lock_stale(const JsonValue* holder) const {
    std::error_code ec;
    if (!std::filesystem::exists(lock_path_, ec)) {
        return true;
    }

    if (holder == nullptr || !holder->is_object()) {
        auto raw = read_file_shared(lock_path_);
        if (!raw.has_value()) {
            return true;
        }
        bool all_ws = true;
        for (unsigned char c : *raw) {
            if (!std::isspace(c)) {
                all_ws = false;
                break;
            }
        }
        if (!all_ws) {
            // Corrupt non-empty lock file cannot represent a valid active holder.
            return true;
        }
        // Brief grace window in case another process just created the file and is writing.
        Sleep(20);
        auto retry_holder = read_holder_json(lock_path_);
        if (retry_holder.has_value()) {
            return is_existing_lock_stale(&(*retry_holder));
        }
        return true;
    }

    const int64_t holder_pid = holder->get_int("pid", 0);
    if (holder_pid <= 0 || !is_pid_alive_windows(static_cast<uint32_t>(holder_pid))) {
        return true;
    }

    double hb = 0.0;
    if (const JsonValue* hb_at = holder->find("heartbeat_at"); hb_at != nullptr && hb_at->is_number()) {
        hb = hb_at->as_double();
    } else if (const JsonValue* hb_legacy = holder->find("heartbeat"); hb_legacy != nullptr && hb_legacy->is_number()) {
        hb = hb_legacy->as_double();
    } else {
        return true;
    }

    const double age = epoch_seconds_now() - hb;
    if (age > stale_timeout_) {
        return true;
    }
    return false;
}

void SessionLock::acquire() {
    std::lock_guard<std::mutex> lock(op_mutex_);

    if (held_.load(std::memory_order_acquire)) {
        auto existing = read_holder_json(lock_path_);
        if (existing.has_value() && existing->get_string("instance_id", "") == instance_id_) {
            return;
        }
        held_.store(false, std::memory_order_release);
    }

    if (lock_path_.has_parent_path()) {
        std::error_code ec;
        std::filesystem::create_directories(lock_path_.parent_path(), ec);
    }

    const std::wstring wpath = lock_path_.wstring();

    for (int attempt = 0; attempt < kMaxAcquireAttempts; ++attempt) {
        const double now = epoch_seconds_now();
        const std::string started = utc_iso8601_now();
        const JsonValue holder = build_holder_json(now, started);
        const std::string payload = dump_json(holder);

        HANDLE h = CreateFileW(
            wpath.c_str(),
            GENERIC_WRITE,
            FILE_SHARE_READ,
            nullptr,
            CREATE_NEW,
            FILE_ATTRIBUTE_NORMAL,
            nullptr);

        if (h == INVALID_HANDLE_VALUE) {
            const DWORD err = GetLastError();
            if (err == ERROR_FILE_EXISTS) {
                auto existing = read_holder_json(lock_path_);
                if (is_existing_lock_stale(existing ? &(*existing) : nullptr)) {
                    DeleteFileW(wpath.c_str());
                    continue;
                }
                throw SessionLockHeldError(
                    format_held_error_message(lock_path_, existing ? &(*existing) : nullptr),
                    existing.value_or(JsonValue(nullptr)));
            }
            throw std::runtime_error(
                "Failed to create session lock file '" + lock_path_.string() +
                "' (Win32 error " + std::to_string(err) + ")");
        }

        const bool wrote = write_all_handle(h, payload);
        CloseHandle(h);
        if (!wrote) {
            DeleteFileW(wpath.c_str());
            throw std::runtime_error("Failed to write session lock payload to " + lock_path_.string());
        }

        started_at_ = started;
        held_.store(true, std::memory_order_release);

        if (heartbeat_thread_.joinable()) {
            {
                std::lock_guard<std::mutex> cv_lock(cv_mutex_);
                stop_requested_ = true;
            }
            stop_cv_.notify_all();
            heartbeat_thread_.join();
        }
        {
            std::lock_guard<std::mutex> cv_lock(cv_mutex_);
            stop_requested_ = false;
        }
        heartbeat_thread_ = std::thread(&SessionLock::heartbeat_loop, this);
        return;
    }

    auto existing = read_holder_json(lock_path_);
    throw SessionLockHeldError(
        format_held_error_message(lock_path_, existing ? &(*existing) : nullptr),
        existing.value_or(JsonValue(nullptr)));
}

bool SessionLock::refresh_heartbeat() {
    std::lock_guard<std::mutex> lock(op_mutex_);
    if (!held_.load(std::memory_order_acquire)) {
        return false;
    }

    auto existing = read_holder_json(lock_path_);
    if (!existing.has_value() || existing->get_string("instance_id", "") != instance_id_) {
        held_.store(false, std::memory_order_release);
        return false;
    }

    const double now = epoch_seconds_now();
    const std::string started = existing->get_string("started_at", started_at_);
    const JsonValue updated = build_holder_json(now, started);
    const std::string payload = dump_json(updated);

    std::filesystem::path tmp_path = lock_path_;
    tmp_path += ".tmp." + instance_id_.substr(0, 8);
    const std::wstring wtmp = tmp_path.wstring();
    const std::wstring wdest = lock_path_.wstring();

    HANDLE h = CreateFileW(
        wtmp.c_str(),
        GENERIC_WRITE,
        0,
        nullptr,
        CREATE_ALWAYS,
        FILE_ATTRIBUTE_NORMAL,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        return false;
    }
    const bool wrote = write_all_handle(h, payload);
    CloseHandle(h);
    if (!wrote) {
        DeleteFileW(wtmp.c_str());
        return false;
    }

    if (!MoveFileExW(wtmp.c_str(), wdest.c_str(), MOVEFILE_REPLACE_EXISTING)) {
        DeleteFileW(wtmp.c_str());
        return false;
    }
    return true;
}

void SessionLock::heartbeat_loop() {
    const auto interval = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::duration<double>(heartbeat_interval_));
    const auto wait_dur = interval.count() > 0 ? interval : std::chrono::milliseconds(10);

    std::unique_lock<std::mutex> cv_lock(cv_mutex_);
    while (!stop_requested_) {
        if (stop_cv_.wait_for(cv_lock, wait_dur, [this]() { return stop_requested_; })) {
            break;
        }
        cv_lock.unlock();
        try {
            if (!refresh_heartbeat()) {
                break;
            }
        } catch (...) {
        }
        cv_lock.lock();
    }
}

void SessionLock::release() {
    std::thread to_join;
    {
        std::lock_guard<std::mutex> lock(op_mutex_);
        {
            std::lock_guard<std::mutex> cv_lock(cv_mutex_);
            stop_requested_ = true;
        }
        stop_cv_.notify_all();
        if (heartbeat_thread_.joinable() &&
            heartbeat_thread_.get_id() != std::this_thread::get_id()) {
            to_join = std::move(heartbeat_thread_);
        }
    }

    if (to_join.joinable()) {
        to_join.join();
    }

    std::lock_guard<std::mutex> lock(op_mutex_);
    auto existing = read_holder_json(lock_path_);
    if (existing.has_value() && existing->get_string("instance_id", "") == instance_id_) {
        DeleteFileW(lock_path_.wstring().c_str());
    }
    held_.store(false, std::memory_order_release);
}

}  // namespace agy
