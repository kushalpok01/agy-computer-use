#pragma once

#include "coords.hpp"
#include "json.hpp"

#include <cstdint>
#include <mutex>
#include <string>
#include <unordered_set>
#include <vector>

namespace agy {

struct IntRect {
    int left = 0;
    int top = 0;
    int right = 0;
    int bottom = 0;

    int width() const { return right - left; }
    int height() const { return bottom - top; }
};

struct WindowRect {
    uint64_t hwnd = 0;
    uint32_t pid = 0;
    std::string process_name;
    std::string title;
    int left = 0;
    int top = 0;
    int right = 0;
    int bottom = 0;
    int z_order = 0;
    bool minimized = false;

    JsonValue to_json() const;
};

bool enable_per_monitor_dpi_awareness();
std::string get_current_desktop_name();
std::vector<WindowRect> list_visible_windows();
std::vector<WindowRect> list_app_windows(bool include_minimized = true);
bool bring_window_to_foreground(uint64_t hwnd);
std::vector<IntRect> compute_unoccluded_mask_rects(
    const std::vector<WindowRect>& windows,
    const std::unordered_set<uint64_t>& excluded_hwnds);

struct CaptureResult {
    std::vector<uint8_t> image_bytes;
    std::string mime_type;
    JsonValue metadata;
    CoordinateMapper mapper;
    int excluded_window_count = 0;
};

class IScreenCapture {
public:
    virtual ~IScreenCapture() = default;
    virtual bool dpi_aware() const = 0;
    virtual DisplayGeometry get_geometry(int monitor_index = -1) = 0;
    virtual CaptureResult capture(
        const std::unordered_set<uint64_t>& excluded_hwnds = {},
        const std::vector<WindowRect>* windows = nullptr,
        int monitor_index = -1) = 0;
    virtual CaptureResult zoom(
        double x1,
        double y1,
        double x2,
        double y2,
        const std::unordered_set<uint64_t>& excluded_hwnds = {},
        const std::vector<WindowRect>* windows = nullptr,
        int monitor_index = -1) = 0;
};

class ScreenCapture : public IScreenCapture {
public:
    explicit ScreenCapture(
        CoordinateMode mode = CoordinateMode::Normalized1000,
        int max_long_edge = 1280,
        std::string image_format = "JPEG",
        int jpeg_quality = 80,
        int monitor_index = 0);

    ~ScreenCapture() override;

    ScreenCapture(const ScreenCapture&) = delete;
    ScreenCapture& operator=(const ScreenCapture&) = delete;

    bool dpi_aware() const override;
    DisplayGeometry get_geometry(int monitor_index = -1) override;
    CaptureResult capture(
        const std::unordered_set<uint64_t>& excluded_hwnds = {},
        const std::vector<WindowRect>* windows = nullptr,
        int monitor_index = -1) override;
    CaptureResult zoom(
        double x1,
        double y1,
        double x2,
        double y2,
        const std::unordered_set<uint64_t>& excluded_hwnds = {},
        const std::vector<WindowRect>* windows = nullptr,
        int monitor_index = -1) override;

private:
    void release_gdi_locked() noexcept;
    void ensure_dib_locked(void* screen_dc, int width, int height);
    DisplayGeometry grab_native_locked(int monitor_index);
    int mask_excluded_locked(
        const CoordinateMapper& mapper,
        const std::unordered_set<uint64_t>& excluded_hwnds,
        const std::vector<WindowRect>* windows);
    std::pair<std::vector<uint8_t>, std::string> encode_wic_locked(
        int src_width,
        int src_height,
        int crop_left,
        int crop_top,
        int crop_width,
        int crop_height,
        int target_width,
        int target_height) const;

    CoordinateMode mode_;
    int max_long_edge_;
    std::string image_format_;
    int jpeg_quality_;
    int monitor_index_;
    bool dpi_aware_ = false;

    mutable std::mutex capture_mutex_;
    void* mem_dc_ = nullptr;
    void* dib_bitmap_ = nullptr;
    void* old_bitmap_ = nullptr;
    uint32_t* dib_bits_ = nullptr;
    int cached_width_ = 0;
    int cached_height_ = 0;
};

}  // namespace agy
