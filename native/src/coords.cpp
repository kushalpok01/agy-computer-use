#include "coords.hpp"

#include <algorithm>
#include <cmath>
#include <sstream>
#include <stdexcept>

namespace agy {

namespace {

inline int py_round_int(double v) noexcept {
    return static_cast<int>(std::nearbyint(v));
}

inline double py_round_3(double v) noexcept {
    double r = std::nearbyint(v * 1000.0) / 1000.0;
    return (r == 0.0) ? 0.0 : r;
}

}  // namespace

std::string to_string(CoordinateMode mode) {
    switch (mode) {
        case CoordinateMode::Normalized1000:
            return "normalized_1000";
        case CoordinateMode::Pixels:
            return "pixels";
    }
    throw std::invalid_argument("Unsupported CoordinateMode");
}

CoordinateMode parse_coordinate_mode(std::string_view s) {
    if (s == "normalized_1000") {
        return CoordinateMode::Normalized1000;
    }
    if (s == "pixels") {
        return CoordinateMode::Pixels;
    }
    throw std::invalid_argument("Unsupported coordinate mode: " + std::string(s));
}

double DisplayGeometry::screen_width() const {
    return static_cast<double>(capture_width) / dpi_scale;
}

double DisplayGeometry::screen_height() const {
    return static_cast<double>(capture_height) / dpi_scale;
}

JsonValue DisplayGeometry::to_json() const {
    JsonValue obj = JsonValue::make_object();
    obj.set("origin_x", origin_x);
    obj.set("origin_y", origin_y);
    obj.set("capture_width", capture_width);
    obj.set("capture_height", capture_height);
    obj.set("dpi_scale", dpi_scale);
    obj.set("display_dpi_scale", display_dpi_scale);
    obj.set("screen_width", screen_width());
    obj.set("screen_height", screen_height());
    return obj;
}

std::pair<int, int> compute_model_dimensions(
    int capture_w,
    int capture_h,
    int max_long_edge) {
    if (capture_w <= 0 || capture_h <= 0) {
        throw std::invalid_argument("capture_width and capture_height must be positive");
    }
    if (max_long_edge <= 0) {
        throw std::invalid_argument("max_long_edge must be positive");
    }

    int long_edge = std::max(capture_w, capture_h);
    if (long_edge <= max_long_edge) {
        return {capture_w, capture_h};
    }

    if (capture_w >= capture_h) {
        int model_w = max_long_edge;
        int model_h = std::max(
            1,
            py_round_int(static_cast<double>(capture_h) *
                         (static_cast<double>(max_long_edge) / static_cast<double>(capture_w))));
        return {model_w, model_h};
    } else {
        int model_h = max_long_edge;
        int model_w = std::max(
            1,
            py_round_int(static_cast<double>(capture_w) *
                         (static_cast<double>(max_long_edge) / static_cast<double>(capture_h))));
        return {model_w, model_h};
    }
}

CoordinateMapper::CoordinateMapper(
    DisplayGeometry geom,
    CoordinateMode mode,
    int max_long_edge)
    : geometry_(geom), mode_(mode), max_long_edge_(max_long_edge) {
    if (geometry_.capture_width <= 0 || geometry_.capture_height <= 0) {
        throw std::invalid_argument("capture_width and capture_height must be positive");
    }
    if (geometry_.dpi_scale <= 0.0 || !std::isfinite(geometry_.dpi_scale)) {
        throw std::invalid_argument("dpi_scale must be positive and finite");
    }
    if (geometry_.display_dpi_scale <= 0.0 || !std::isfinite(geometry_.display_dpi_scale)) {
        throw std::invalid_argument("display_dpi_scale must be positive and finite");
    }
    if (max_long_edge_ <= 0) {
        throw std::invalid_argument("max_long_edge must be positive");
    }
    auto [mw, mh] = compute_model_dimensions(
        geometry_.capture_width,
        geometry_.capture_height,
        max_long_edge_);
    model_width_ = mw;
    model_height_ = mh;
}

double CoordinateMapper::downscale_factor() const noexcept {
    return static_cast<double>(model_width_) / static_cast<double>(geometry_.capture_width);
}

double CoordinateMapper::scale() const noexcept {
    return static_cast<double>(model_width_) / geometry_.screen_width();
}

std::pair<double, double> CoordinateMapper::model_denominators() const noexcept {
    if (mode_ == CoordinateMode::Normalized1000) {
        return {NORMALIZED_GRID_SIZE, NORMALIZED_GRID_SIZE};
    }
    return {static_cast<double>(model_width_), static_cast<double>(model_height_)};
}

std::pair<double, double> CoordinateMapper::model_to_fraction(double x, double y) const noexcept {
    auto [denom_x, denom_y] = model_denominators();
    double fx = std::clamp(x / denom_x, 0.0, 1.0);
    double fy = std::clamp(y / denom_y, 0.0, 1.0);
    return {fx, fy};
}

std::pair<double, double> CoordinateMapper::fraction_to_model(double fx, double fy) const noexcept {
    auto [denom_x, denom_y] = model_denominators();
    double max_x = (mode_ == CoordinateMode::Normalized1000)
                       ? NORMALIZED_GRID_SIZE
                       : static_cast<double>(model_width_ - 1);
    double max_y = (mode_ == CoordinateMode::Normalized1000)
                       ? NORMALIZED_GRID_SIZE
                       : static_cast<double>(model_height_ - 1);

    double mx = std::clamp(py_round_3(fx * denom_x), 0.0, max_x);
    double my = std::clamp(py_round_3(fy * denom_y), 0.0, max_y);
    return {(mx == 0.0 ? 0.0 : mx), (my == 0.0 ? 0.0 : my)};
}

std::pair<int, int> CoordinateMapper::model_to_screen(double x, double y) const {
    auto [fx, fy] = model_to_fraction(x, y);
    double sw = geometry_.screen_width();
    double sh = geometry_.screen_height();

    int sx = geometry_.origin_x + py_round_int(fx * sw);
    int sy = geometry_.origin_y + py_round_int(fy * sh);

    int max_sx = geometry_.origin_x + std::max(1, py_round_int(sw)) - 1;
    int max_sy = geometry_.origin_y + std::max(1, py_round_int(sh)) - 1;
    sx = std::clamp(sx, geometry_.origin_x, max_sx);
    sy = std::clamp(sy, geometry_.origin_y, max_sy);
    return {sx, sy};
}

std::pair<double, double> CoordinateMapper::screen_to_model(int sx, int sy) const {
    double fx = (static_cast<double>(sx) - static_cast<double>(geometry_.origin_x)) /
                geometry_.screen_width();
    double fy = (static_cast<double>(sy) - static_cast<double>(geometry_.origin_y)) /
                geometry_.screen_height();
    return fraction_to_model(fx, fy);
}

std::pair<int, int> CoordinateMapper::model_to_capture(double x, double y) const {
    auto [fx, fy] = model_to_fraction(x, y);
    int cx = py_round_int(fx * static_cast<double>(geometry_.capture_width));
    int cy = py_round_int(fy * static_cast<double>(geometry_.capture_height));
    cx = std::clamp(cx, 0, geometry_.capture_width - 1);
    cy = std::clamp(cy, 0, geometry_.capture_height - 1);
    return {cx, cy};
}

std::pair<double, double> CoordinateMapper::capture_to_model(int cx, int cy) const {
    double fx = static_cast<double>(cx) / static_cast<double>(geometry_.capture_width);
    double fy = static_cast<double>(cy) / static_cast<double>(geometry_.capture_height);
    return fraction_to_model(fx, fy);
}

std::tuple<int, int, int, int> CoordinateMapper::model_box_to_capture_box(
    double x1,
    double y1,
    double x2,
    double y2) const {
    auto [cx1, cy1] = model_to_capture(x1, y1);
    auto [cx2, cy2] = model_to_capture(x2, y2);

    int left = std::min(cx1, cx2);
    int top = std::min(cy1, cy2);
    int right = std::max(cx1, cx2);
    int bottom = std::max(cy1, cy2);

    left = std::clamp(left, 0, geometry_.capture_width - 1);
    top = std::clamp(top, 0, geometry_.capture_height - 1);
    right = std::clamp(right, left + 1, geometry_.capture_width);
    bottom = std::clamp(bottom, top + 1, geometry_.capture_height);
    return {left, top, right, bottom};
}

std::optional<std::tuple<int, int, int, int>> CoordinateMapper::screen_rect_to_capture_rect(
    int left,
    int top,
    int right,
    int bottom) const {
    if (right <= left || bottom <= top) {
        return std::nullopt;
    }

    int cx1 = py_round_int(static_cast<double>(left - geometry_.origin_x) * geometry_.dpi_scale);
    int cy1 = py_round_int(static_cast<double>(top - geometry_.origin_y) * geometry_.dpi_scale);
    int cx2 = py_round_int(static_cast<double>(right - geometry_.origin_x) * geometry_.dpi_scale);
    int cy2 = py_round_int(static_cast<double>(bottom - geometry_.origin_y) * geometry_.dpi_scale);

    cx1 = std::clamp(cx1, 0, geometry_.capture_width);
    cy1 = std::clamp(cy1, 0, geometry_.capture_height);
    cx2 = std::clamp(cx2, 0, geometry_.capture_width);
    cy2 = std::clamp(cy2, 0, geometry_.capture_height);

    if (cx2 <= cx1 || cy2 <= cy1) {
        return std::nullopt;
    }
    return std::make_tuple(cx1, cy1, cx2, cy2);
}

std::pair<int, int> CoordinateMapper::zoom_dimensions(int crop_w, int crop_h) const {
    return compute_model_dimensions(crop_w, crop_h, max_long_edge_);
}

std::optional<std::string> CoordinateMapper::validate_point_bounds(
    double x,
    double y,
    std::string_view label) const {
    if (!std::isfinite(x) || !std::isfinite(y)) {
        std::ostringstream oss;
        oss << label << " must be finite numbers";
        return oss.str();
    }

    double max_x = (mode_ == CoordinateMode::Normalized1000)
                       ? NORMALIZED_GRID_SIZE
                       : static_cast<double>(model_width_);
    double max_y = (mode_ == CoordinateMode::Normalized1000)
                       ? NORMALIZED_GRID_SIZE
                       : static_cast<double>(model_height_);

    if (x < 0.0 || x > max_x || y < 0.0 || y > max_y) {
        std::ostringstream oss;
        oss << label << "=(" << x << ", " << y << ") is out of bounds for "
            << to_string(mode_) << " (expected x in [0, " << max_x
            << "], y in [0, " << max_y << "])";
        return oss.str();
    }
    return std::nullopt;
}

JsonValue CoordinateMapper::metadata(const std::string& timestamp) const {
    std::string ts = timestamp.empty() ? utc_iso8601_now() : timestamp;
    JsonValue obj = JsonValue::make_object();
    obj.set("scale", scale());
    obj.set("width", model_width_);
    obj.set("height", model_height_);
    obj.set("timestamp", std::move(ts));
    obj.set("coordinate_mode", to_string(mode_));
    obj.set("dpi_scale", geometry_.dpi_scale);
    obj.set("display_dpi_scale", geometry_.display_dpi_scale);
    obj.set("downscale_factor", downscale_factor());
    obj.set("capture_width", geometry_.capture_width);
    obj.set("capture_height", geometry_.capture_height);
    obj.set("screen_width", geometry_.screen_width());
    obj.set("screen_height", geometry_.screen_height());
    obj.set("origin_x", geometry_.origin_x);
    obj.set("origin_y", geometry_.origin_y);
    return obj;
}

JsonValue CoordinateMapper::zoom_metadata(
    std::tuple<int, int, int, int> crop_box,
    int zoomed_w,
    int zoomed_h,
    std::array<double, 4> crop_box_model,
    const std::string& timestamp) const {
    auto [left, top, right, bottom] = crop_box;
    int crop_capture_width = right - left;
    if (crop_capture_width <= 0) {
        throw std::invalid_argument("crop_box must have positive width");
    }
    double crop_screen_width = static_cast<double>(crop_capture_width) / geometry_.dpi_scale;

    JsonValue meta = metadata(timestamp);
    meta.set("width", zoomed_w);
    meta.set("height", zoomed_h);
    meta.set("scale", static_cast<double>(zoomed_w) / crop_screen_width);
    meta.set("full_screen_scale", scale());

    JsonValue crop_cap = JsonValue::make_array();
    crop_cap.push_back(left);
    crop_cap.push_back(top);
    crop_cap.push_back(right);
    crop_cap.push_back(bottom);
    meta.set("crop_box_capture", std::move(crop_cap));

    JsonValue crop_mod = JsonValue::make_array();
    for (double v : crop_box_model) {
        crop_mod.push_back(v);
    }
    meta.set("crop_box_model", std::move(crop_mod));

    return meta;
}

}  // namespace agy
