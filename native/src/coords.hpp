#pragma once

#include "json.hpp"

#include <array>
#include <optional>
#include <string>
#include <string_view>
#include <tuple>
#include <utility>

namespace agy {

enum class CoordinateMode {
    Normalized1000,
    Pixels
};

std::string to_string(CoordinateMode mode);
CoordinateMode parse_coordinate_mode(std::string_view s);

constexpr double NORMALIZED_GRID_SIZE = 1000.0;

struct DisplayGeometry {
    int origin_x = 0;
    int origin_y = 0;
    int capture_width = 1920;
    int capture_height = 1080;
    double dpi_scale = 1.0;
    double display_dpi_scale = 1.0;

    double screen_width() const;
    double screen_height() const;
    JsonValue to_json() const;
};

std::pair<int, int> compute_model_dimensions(
    int capture_w,
    int capture_h,
    int max_long_edge = 1280);

class CoordinateMapper {
public:
    explicit CoordinateMapper(
        DisplayGeometry geom,
        CoordinateMode mode = CoordinateMode::Normalized1000,
        int max_long_edge = 1280);

    const DisplayGeometry& geometry() const noexcept { return geometry_; }
    CoordinateMode mode() const noexcept { return mode_; }
    int max_long_edge() const noexcept { return max_long_edge_; }
    int model_width() const noexcept { return model_width_; }
    int model_height() const noexcept { return model_height_; }
    double downscale_factor() const noexcept;
    double scale() const noexcept;

    std::pair<int, int> model_to_screen(double x, double y) const;
    std::pair<double, double> screen_to_model(int sx, int sy) const;
    std::pair<int, int> model_to_capture(double x, double y) const;
    std::pair<double, double> capture_to_model(int cx, int cy) const;

    std::tuple<int, int, int, int> model_box_to_capture_box(
        double x1,
        double y1,
        double x2,
        double y2) const;

    std::optional<std::tuple<int, int, int, int>> screen_rect_to_capture_rect(
        int left,
        int top,
        int right,
        int bottom) const;

    std::pair<int, int> zoom_dimensions(int crop_w, int crop_h) const;

    std::optional<std::string> validate_point_bounds(
        double x,
        double y,
        std::string_view label = "(x, y)") const;

    JsonValue metadata(const std::string& timestamp = "") const;

    JsonValue zoom_metadata(
        std::tuple<int, int, int, int> crop_box,
        int zoomed_w,
        int zoomed_h,
        std::array<double, 4> crop_box_model,
        const std::string& timestamp = "") const;

private:
    std::pair<double, double> model_denominators() const noexcept;
    std::pair<double, double> model_to_fraction(double x, double y) const noexcept;
    std::pair<double, double> fraction_to_model(double fx, double fy) const noexcept;

    DisplayGeometry geometry_;
    CoordinateMode mode_;
    int max_long_edge_;
    int model_width_;
    int model_height_;
};

}  // namespace agy
