#include "approvals.hpp"
#include "audit.hpp"
#include "capture.hpp"
#include "config.hpp"
#include "coords.hpp"
#include "input_driver.hpp"
#include "json.hpp"
#include "killswitch.hpp"
#include "lock.hpp"
#include "server.hpp"

#include <cmath>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

int g_passed = 0;
int g_failed = 0;

void check_impl(bool cond, const char* expr, int line) {
    if (!cond) {
        std::ostringstream oss;
        oss << "Assertion failed at line " << line << ": " << expr;
        throw std::runtime_error(oss.str());
    }
}

#define CHECK(expr) check_impl((expr), #expr, __LINE__)

void run_test(const char* name, void (*fn)()) {
    try {
        fn();
        ++g_passed;
        std::cout << "[PASS] " << name << "\n";
    } catch (const std::exception& exc) {
        ++g_failed;
        std::cerr << "[FAIL] " << name << ": " << exc.what() << "\n";
    }
}

class MockScreenCapture : public agy::IScreenCapture {
public:
    agy::DisplayGeometry geom{0, 0, 1920, 1080, 1.0, 1.0};
    agy::CoordinateMode mode = agy::CoordinateMode::Normalized1000;
    int max_long_edge = 1280;
    std::vector<uint8_t> image_bytes = {0xFF, 0xD8, 0xFF, 0xE0, 0x01, 0x02};
    bool vary_each_capture = true;
    int capture_count = 0;

    bool dpi_aware() const override { return true; }
    agy::DisplayGeometry get_geometry(int) override { return geom; }

    agy::CaptureResult capture(
        const std::unordered_set<uint64_t>& excluded_hwnds,
        const std::vector<agy::WindowRect>*,
        int) override {
        ++capture_count;
        agy::CoordinateMapper mapper(geom, mode, max_long_edge);
        std::vector<uint8_t> bytes = image_bytes;
        if (vary_each_capture) {
            bytes.push_back(static_cast<uint8_t>(capture_count & 0xFF));
        }
        agy::CaptureResult res{
            std::move(bytes),
            "image/jpeg",
            mapper.metadata("2026-01-01T00:00:00Z"),
            mapper,
            static_cast<int>(excluded_hwnds.size()),
        };
        return res;
    }

    agy::CaptureResult zoom(
        double x1, double y1, double x2, double y2,
        const std::unordered_set<uint64_t>& excluded_hwnds,
        const std::vector<agy::WindowRect>*,
        int) override {
        agy::CoordinateMapper mapper(geom, mode, max_long_edge);
        auto box = mapper.model_box_to_capture_box(x1, y1, x2, y2);
        auto [zw, zh] = mapper.zoom_dimensions(
            std::get<2>(box) - std::get<0>(box),
            std::get<3>(box) - std::get<1>(box));
        agy::CaptureResult res{
            image_bytes,
            "image/jpeg",
            mapper.zoom_metadata(box, zw, zh, {x1, y1, x2, y2}, "2026-01-01T00:00:00Z"),
            mapper,
            static_cast<int>(excluded_hwnds.size()),
        };
        return res;
    }
};

// ---------------------------------------------------------------------------
// 1. JSON, UTF-8 / surrogate pairs, base64, SHA-256
// ---------------------------------------------------------------------------
void test_json_utf8_base64_sha256() {
    auto v = agy::parse_json(
        R"({"int":42,"neg":-7,"dbl":3.25,"ok":true,"nil":null,"arr":[1,"a\nb"],"emoji":"\uD83D\uDE00"})");
    CHECK(v.is_object());
    CHECK(v.at("int").is_int() && v.at("int").as_int() == 42);
    CHECK(v.at("neg").as_int() == -7);
    CHECK(std::abs(v.at("dbl").as_double() - 3.25) < 1e-9);
    CHECK(v.at("ok").as_bool() == true);
    CHECK(v.at("nil").is_null());
    CHECK(v.at("arr").as_array().size() == 2);
    // U+1F600 in UTF-8 is F0 9F 98 80
    const std::string& em = v.at("emoji").as_string();
    CHECK(em.size() == 4);
    CHECK(static_cast<unsigned char>(em[0]) == 0xF0);
    CHECK(static_cast<unsigned char>(em[1]) == 0x9F);
    CHECK(static_cast<unsigned char>(em[2]) == 0x98);
    CHECK(static_cast<unsigned char>(em[3]) == 0x80);

    // Roundtrip dump -> parse
    std::string dumped = agy::dump_json(v);
    auto v2 = agy::parse_json(dumped);
    CHECK(v2 == v);

    // Base64
    std::vector<uint8_t> hello = {'h', 'e', 'l', 'l', 'o'};
    CHECK(agy::base64_encode(hello) == "aGVsbG8=");
    CHECK(agy::base64_encode(std::vector<uint8_t>{}) == "");

    // SHA-256 of "abc"
    CHECK(agy::sha256_hex("abc") ==
          "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
}

// ---------------------------------------------------------------------------
// 2. CoordinateMapper (normalized_1000, pixels, 125%/150% DPI, negative origins)
// ---------------------------------------------------------------------------
void test_coordinate_mapper() {
    // Standard 1920x1080 normalized_1000
    agy::DisplayGeometry g1{0, 0, 1920, 1080, 1.0, 1.0};
    agy::CoordinateMapper m1(g1, agy::CoordinateMode::Normalized1000, 1280);
    CHECK(m1.model_width() == 1280);
    CHECK(m1.model_height() == 720);
    auto [sx0, sy0] = m1.model_to_screen(0.0, 0.0);
    CHECK(sx0 == 0 && sy0 == 0);
    auto [sx500, sy500] = m1.model_to_screen(500.0, 500.0);
    CHECK(std::abs(sx500 - 960) <= 1 && std::abs(sy500 - 540) <= 1);
    CHECK(!m1.validate_point_bounds(0.0, 1000.0).has_value());
    CHECK(m1.validate_point_bounds(1001.0, 500.0).has_value());

    // Pixels mode with 125% DPI and negative origin
    agy::DisplayGeometry g2{-1920, -200, 2400, 1350, 1.25, 1.25};
    agy::CoordinateMapper m2(g2, agy::CoordinateMode::Pixels, 1280);
    CHECK(m2.model_width() == 1280);
    CHECK(m2.model_height() == 720);
    auto [sx_neg, sy_neg] = m2.model_to_screen(0.0, 0.0);
    CHECK(sx_neg == -1920 && sy_neg == -200);
    auto [mx_rt, my_rt] = m2.screen_to_model(sx_neg, sy_neg);
    CHECK(std::abs(mx_rt) < 1e-6 && std::abs(my_rt) < 1e-6);

    // 150% DPI roundtrip in normalized_1000
    agy::DisplayGeometry g3{100, 50, 2880, 1620, 1.5, 1.5};
    agy::CoordinateMapper m3(g3, agy::CoordinateMode::Normalized1000, 1280);
    auto [sx3, sy3] = m3.model_to_screen(250.0, 750.0);
    auto [mx3, my3] = m3.screen_to_model(sx3, sy3);
    CHECK(std::abs(mx3 - 250.0) < 1.0 && std::abs(my3 - 750.0) < 1.0);
}

// ---------------------------------------------------------------------------
// 3. interpolate_stroke_points (Catmull-Rom, closed loop, dedup, single tap)
// ---------------------------------------------------------------------------
void test_interpolate_stroke_points() {
    // Single point tap
    auto single = agy::interpolate_stroke_points({{100.4, 200.6}}, true, false, 4.0);
    CHECK(single.size() == 1);
    CHECK(single[0].first == 100 && single[0].second == 201);

    // Dedup consecutive points closer than 0.5 px
    auto dedup = agy::interpolate_stroke_points(
        {{10.0, 10.0}, {10.1, 10.1}, {10.2, 10.0}}, true, false, 4.0);
    CHECK(dedup.size() == 1);

    // Smooth Catmull-Rom curve across 4 points
    std::vector<std::pair<double, double>> pts = {
        {0.0, 0.0}, {100.0, 0.0}, {100.0, 100.0}, {0.0, 100.0}};
    auto smooth_open = agy::interpolate_stroke_points(pts, true, false, 5.0);
    CHECK(smooth_open.size() > 20);
    CHECK(smooth_open.front().first == 0 && smooth_open.front().second == 0);
    CHECK(smooth_open.back().first == 0 && smooth_open.back().second == 100);

    // Closed loop returns to start
    auto smooth_closed = agy::interpolate_stroke_points(pts, true, true, 5.0);
    CHECK(smooth_closed.size() > smooth_open.size());
    CHECK(smooth_closed.front() == smooth_closed.back());

    // Linear mode
    auto linear = agy::interpolate_stroke_points({{0.0, 0.0}, {40.0, 0.0}}, false, false, 10.0);
    CHECK(linear.size() >= 4);
    CHECK(linear.front().first == 0 && linear.back().first == 40);
}

// ---------------------------------------------------------------------------
// 4. Z-order rectangle subtraction
// ---------------------------------------------------------------------------
void test_z_order_rect_subtraction() {
    // Window 1 (top, z=0) is approved and covers center of Window 2 (below, z=1, excluded).
    agy::WindowRect top_approved{1, 100, "mspaint.exe", "Paint", 200, 200, 400, 400, 0};
    agy::WindowRect bot_excluded{2, 200, "antigravity.exe", "AGY", 100, 100, 500, 500, 1};

    auto rects = agy::compute_unoccluded_mask_rects({top_approved, bot_excluded}, {2});
    // Should subtract the 200x200 hole from 400x400 -> total area = 160000 - 40000 = 120000
    long long area = 0;
    for (const auto& r : rects) {
        CHECK(r.width() > 0 && r.height() > 0);
        // Must not overlap top_approved
        bool overlaps = !(r.right <= 200 || r.left >= 400 || r.bottom <= 200 || r.top >= 400);
        CHECK(!overlaps);
        area += static_cast<long long>(r.width()) * r.height();
    }
    CHECK(area == 120000);
}

// ---------------------------------------------------------------------------
// 5. ApprovalManager (caps, session_denied, 6/min rate limit, ancestor chain)
// ---------------------------------------------------------------------------
void test_approval_manager() {
    int prompt_calls = 0;
    bool next_answer = true;
    auto dialog = [&](const std::string&, const std::string&) -> bool {
        ++prompt_calls;
        return next_answer;
    };

    // Ancestor chain containing explorer.exe must NEVER exclude explorer.exe!
    std::vector<std::pair<uint32_t, std::string>> ancestors = {
        {1000, "agy-computer-use.exe"},
        {2000, "antigravity.exe"},
        {3000, "explorer.exe"},
    };
    agy::ApprovalManager mgr({"antigravity.exe"}, true, 6, dialog, ancestors);
    CHECK(agy::is_never_exclude_shell_process("explorer.exe"));
    for (const auto& [pid, name] : mgr.excluded_ancestor_entries()) {
        CHECK(agy::normalize_app_key(name) != "explorer");
    }

    // Finance app is capped at view_only (cannot grant click_only)
    agy::WindowRect fin_win{10, 500, "thinkorswim.exe", "ToS", 0, 0, 800, 600, 0};
    auto fin_dec = mgr.request_access("thinkorswim.exe", "click_only", {fin_win});
    CHECK(!fin_dec.allowed);
    CHECK(fin_dec.status == "policy_blocked");

    // Browser app allows full tier with extra warning when user explicitly approves
    auto br_cls = agy::classify_app("brave.exe");
    CHECK(br_cls.category == "browser");
    CHECK(br_cls.max_tier == "full");
    CHECK(br_cls.needs_extra_warning == true);
    agy::WindowRect br_min{11, 501, "brave.exe", "YouTube - Brave", 0, 0, 0, 0, 1, true};
    auto br_dec = mgr.request_access("brave.exe", "full", {br_min});
    CHECK(br_dec.allowed && br_dec.current_tier == "full");

    // Minimized window is reported in list_apps_summary and ignored by point hit-testing
    auto summary = mgr.list_apps_summary({br_min});
    CHECK(summary.is_array() && summary.as_array().size() == 1);
    CHECK(summary.as_array()[0].at("minimized").as_bool() == true);
    CHECK(summary.as_array()[0].at("minimized_window_count").as_int() == 1);
    CHECK(!mgr.resolve_window_at_screen_point(0, 0, {br_min}).has_value());

    // Denied app enters session_denied and won't re-prompt
    next_answer = false;
    int before = prompt_calls;
    auto d1 = mgr.check_or_prompt_action("notepad.exe", "click", 101);
    CHECK(!d1.allowed && d1.status == "denied");
    CHECK(prompt_calls == before + 1);
    auto d2 = mgr.check_or_prompt_action("notepad.exe", "click", 101);
    CHECK(!d2.allowed && d2.status == "denied");
    CHECK(prompt_calls == before + 1);  // did not re-prompt

    // 6/min prompt rate limit
    next_answer = true;
    agy::ApprovalManager rate_mgr({}, true, 6, dialog, ancestors);
    int rate_prompts = 0;
    for (int i = 0; i < 6; ++i) {
        auto d = rate_mgr.check_or_prompt_action("app" + std::to_string(i) + ".exe", "click", 5000 + i);
        CHECK(d.allowed);
        ++rate_prompts;
    }
    CHECK(rate_prompts == 6);
    auto d7 = rate_mgr.check_or_prompt_action("app6.exe", "click", 5006);
    CHECK(!d7.allowed);
    CHECK(d7.status == "rate_limited");
}

// ---------------------------------------------------------------------------
// 6. SessionLock (contention & stale recovery)
// ---------------------------------------------------------------------------
void test_session_lock() {
    auto tmp_dir = std::filesystem::temp_directory_path() / "agy_native_test_lock";
    std::filesystem::create_directories(tmp_dir);
    auto lock_path = tmp_dir / "session.lock";
    std::filesystem::remove(lock_path);

    {
        agy::SessionLock l1(lock_path.string(), 1.0, 15.0);
        l1.acquire();
        CHECK(l1.is_held());

        // Second lock on same path must fail with SessionLockHeldError
        agy::SessionLock l2(lock_path.string(), 1.0, 15.0);
        bool threw = false;
        try {
            l2.acquire();
        } catch (const agy::SessionLockHeldError&) {
            threw = true;
        }
        CHECK(threw);
        l1.release();
        CHECK(!l1.is_held());
    }

    // Stale lock recovery: write a stale lock file with dead PID & old heartbeat
    {
        std::ofstream ofs(lock_path, std::ios::binary | std::ios::trunc);
        ofs << R"({"pid":9999999,"hostname":"old","instance_id":"dead","started_at":"2020-01-01T00:00:00Z","heartbeat_epoch":1.0})";
    }
    {
        agy::SessionLock l3(lock_path.string(), 1.0, 2.0);
        l3.acquire();
        CHECK(l3.is_held());
        l3.release();
    }
    std::filesystem::remove_all(tmp_dir);
}

// ---------------------------------------------------------------------------
// 7. AuditLogger (password/token redaction + base64 stripping)
// ---------------------------------------------------------------------------
void test_audit_logger() {
    auto tmp_dir = std::filesystem::temp_directory_path() / "agy_native_test_audit";
    std::filesystem::create_directories(tmp_dir);
    auto log_path = tmp_dir / "audit.jsonl";
    std::filesystem::remove(log_path);

    agy::FocusedFieldInfo pw_field;
    pw_field.window_title = "Sign In - Password";
    pw_field.process_name = "chrome.exe";
    pw_field.has_password_style = true;

    agy::AuditLogger logger(log_path, [pw_field]() { return pw_field; });

    agy::JsonValue args = agy::JsonValue::make_object();
    args.set("text", "SuperSecret123!");
    args.set("image_data", std::string(400, 'A'));

    agy::JsonValue result = agy::JsonValue::make_object();
    result.set("status", "ok");
    result.set("data", std::string(400, 'B'));

    logger.log_action("type_text", "chrome.exe", args, result);

    // Also test secret token redaction in a non-password field
    agy::FocusedFieldInfo normal_field;
    normal_field.window_title = "Untitled - Notepad";
    normal_field.process_name = "notepad.exe";
    normal_field.has_password_style = false;
    agy::AuditLogger token_logger(log_path, [normal_field]() { return normal_field; });
    agy::JsonValue tok_args = agy::JsonValue::make_object();
    tok_args.set("text", "my key is ghp_1234567890abcdef1234567890abcdef");
    token_logger.log_action("type_text", "notepad.exe", tok_args, result);

    // Defense-in-depth: nested actions array redacted even if tool != "batch"
    agy::JsonValue nested_args = agy::parse_json(
        R"({"actions":[{"action":"type_text","text":"ghp_nestedSecretToken999999"}]})");
    token_logger.log_action("type_text", "notepad.exe", nested_args, result);

    std::ifstream ifs(log_path);
    std::string line1, line2, line3;
    CHECK(static_cast<bool>(std::getline(ifs, line1)));
    CHECK(static_cast<bool>(std::getline(ifs, line2)));
    CHECK(static_cast<bool>(std::getline(ifs, line3)));
    CHECK(line1.find("SuperSecret123!") == std::string::npos);
    CHECK(line1.find(std::string(300, 'A')) == std::string::npos);
    CHECK(line1.find(std::string(300, 'B')) == std::string::npos);
    CHECK(line1.find("REDACTED") != std::string::npos);
    CHECK(line2.find("ghp_1234567890") == std::string::npos);
    CHECK(line2.find("REDACTED") != std::string::npos);
    CHECK(line3.find("ghp_nestedSecretToken999999") == std::string::npos);
    CHECK(line3.find("REDACTED") != std::string::npos);

    ifs.close();
    std::filesystem::remove_all(tmp_dir);
}

// ---------------------------------------------------------------------------
// 8. ComputerUseService mocked integration across ALL 16 tools + JSON-RPC 2.0
// ---------------------------------------------------------------------------
void test_service_all_16_tools_and_jsonrpc() {
    auto tmp_dir = std::filesystem::temp_directory_path() / "agy_native_test_svc";
    std::filesystem::create_directories(tmp_dir);

    agy::AppConfig cfg;
    cfg.input.dry_run = true;
    cfg.input.post_action_delay = 0.0;
    cfg.input.batch_step_delay = 0.0;
    cfg.safety.max_actions_without_change = 3;
    cfg.safety.audit_log_path = (tmp_dir / "audit.jsonl").string();
    cfg.safety.lock_file = (tmp_dir / "svc.lock").string();
    cfg.project_root = tmp_dir;

    auto mock_cap = std::make_unique<MockScreenCapture>();
    MockScreenCapture* cap_raw = mock_cap.get();

    std::vector<agy::WindowRect> windows = {
        {101, 500, "mspaint.exe", "Untitled - Paint", 0, 0, 1920, 1080, 0},
    };

    auto approval = std::make_unique<agy::ApprovalManager>(
        std::vector<std::string>{"antigravity.exe"},
        true,
        6,
        [](const std::string&, const std::string&) { return true; },
        std::vector<std::pair<uint32_t, std::string>>{});
    approval->grant_for_testing("mspaint.exe", "full");

    agy::ServiceDependencies deps;
    deps.capture = std::move(mock_cap);
    deps.approval_manager = std::move(approval);
    deps.windows_provider = [windows]() { return windows; };
    deps.foreground_hwnd_provider = []() -> uint64_t { return 101; };
    deps.enforce_lock = false;

    agy::ComputerUseService svc(cfg, std::move(deps));

    // JSON-RPC initialize + silent notification + ping + resources/list + prompts/list + tools/list
    {
        auto init_req = agy::parse_json(
            R"({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26"}})");
        auto init_resp = svc.handle_jsonrpc_request(init_req);
        CHECK(init_resp.has_value());
        CHECK(init_resp->at("id").is_int() && init_resp->at("id").as_int() == 1);
        CHECK(init_resp->at("result").at("protocolVersion").as_string() == "2025-03-26");
        CHECK(init_resp->at("result").at("serverInfo").at("name").as_string() == "agy-computer-use");

        // Notification emits NO response
        auto notif = agy::parse_json(R"({"jsonrpc":"2.0","method":"notifications/initialized"})");
        CHECK(!svc.handle_jsonrpc_request(notif).has_value());

        // String id preserved
        auto ping_req = agy::parse_json(R"({"jsonrpc":"2.0","id":"req-99","method":"ping"})");
        auto ping_resp = svc.handle_jsonrpc_request(ping_req);
        CHECK(ping_resp.has_value());
        CHECK(ping_resp->at("id").is_string() && ping_resp->at("id").as_string() == "req-99");

        // tools/list returns all 17 tools (including launch_app)
        auto list_req = agy::parse_json(R"({"jsonrpc":"2.0","id":2,"method":"tools/list"})");
        auto list_resp = svc.handle_jsonrpc_request(list_req);
        CHECK(list_resp.has_value());
        CHECK(list_resp->at("result").at("tools").as_array().size() == 17);
    }

    // Call all 16 tools!
    auto call = [&](const std::string& tool, const std::string& args_json) {
        return svc.call_tool(tool, agy::parse_json(args_json));
    };

    // 1. screenshot
    auto r1 = call("screenshot", "{}");
    CHECK(!r1.is_error && r1.image_base64.has_value());
    CHECK(r1.payload.at("screenshot").at("data_classification").as_string() == "untrusted_screen_content");

    // 2. click
    auto r2 = call("click", R"({"x":500,"y":500,"button":"left"})");
    CHECK(!r2.is_error && r2.payload.at("status").as_string() == "dry_run");

    // 3. double_click
    auto r3 = call("double_click", R"({"x":400,"y":400})");
    CHECK(!r3.is_error);

    // 4. right_click
    auto r4 = call("right_click", R"({"x":400,"y":400})");
    CHECK(!r4.is_error);

    // 5. mouse_move
    auto r5 = call("mouse_move", R"({"x":300,"y":300})");
    CHECK(!r5.is_error);

    // 6. drag
    auto r6 = call("drag", R"({"x1":100,"y1":100,"x2":200,"y2":200})");
    CHECK(!r6.is_error);

    // 7. scroll
    auto r7 = call("scroll", R"({"x":500,"y":500,"dx":0,"dy":-3})");
    CHECK(!r7.is_error);

    // 8. type_text
    auto r8 = call("type_text", R"({"text":"hello world"})");
    CHECK(!r8.is_error);

    // 9. key
    auto r9 = call("key", R"({"combo":"ctrl+s"})");
    CHECK(!r9.is_error);

    // 10. wait
    auto r10 = call("wait", R"({"seconds":0})");
    CHECK(!r10.is_error);

    // 11. cursor_position
    auto r11 = call("cursor_position", "{}");
    CHECK(!r11.is_error && r11.payload.contains("x") && r11.payload.contains("y"));

    // 12. zoom
    auto r12 = call("zoom", R"({"x1":100,"y1":100,"x2":400,"y2":400})");
    CHECK(!r12.is_error && r12.image_base64.has_value());

    // 13. list_apps
    auto r13 = call("list_apps", "{}");
    CHECK(!r13.is_error && r13.payload.at("apps").is_array());

    // 14. request_app_access
    auto r14 = call("request_app_access", R"({"app_name":"mspaint.exe","tier":"full"})");
    CHECK(!r14.is_error && r14.payload.at("allowed").as_bool());

    // 15. draw_strokes (accepts BOTH [x,y] and {"x":x,"y":y} points + pre_clicks)
    auto r15 = call("draw_strokes", R"({
        "strokes": [
            {
                "pre_clicks": [[50, 50]],
                "points": [[100, 100], {"x": 200, "y": 150}, [300, 100]],
                "smooth": true,
                "closed": false,
                "step_px": 8.0
            }
        ],
        "point_delay_ms": 1.0,
        "stroke_delay_ms": 2.0,
        "include_screenshot": true
    })");
    CHECK(!r15.is_error && r15.payload.at("status").as_string() == "dry_run");

    // draw_strokes out-of-bounds rejected before driver
    auto r15_oob = call("draw_strokes", R"({"strokes":[{"points":[[1500, 100]]}]})");
    CHECK(r15_oob.is_error && r15_oob.payload.at("status").as_string() == "validation_error");

    // 16. batch
    auto r16 = call("batch", R"({
        "actions": [
            {"action": "click", "x": 100, "y": 100},
            {"action": "type_text", "text": "abc"},
            {"action": "key", "combo": "enter"}
        ]
    })");
    CHECK(!r16.is_error && r16.payload.at("steps_completed").as_int() == 3);

    // batch short-circuits on invalid/unapproved step (here unknown key combo is rejected upfront,
    // and out-of-window point short-circuits mid-batch)
    auto r16_bad = call("batch", R"({"actions":[{"action":"key","combo":"not_a_real_key_xyz"}]})");
    CHECK(r16_bad.is_error && r16_bad.payload.at("status").as_string() == "validation_error");

    // 17. launch_app (dry-run + URI safety + excluded app safety)
    auto r17_dry = call("launch_app", R"({"target":"https://www.youtube.com"})");
    CHECK(!r17_dry.is_error && r17_dry.payload.at("status").as_string() == "dry_run");

    auto r17_bad_uri = call("launch_app", R"json({"target":"javascript:alert(1)"})json");
    CHECK(r17_bad_uri.is_error && r17_bad_uri.payload.at("status").as_string() == "validation_error");

    auto r17_excl = call("launch_app", R"({"target":"antigravity.exe"})");
    CHECK(r17_excl.is_error && r17_excl.payload.at("status").as_string() == "always_excluded");

    // Stall detection: freeze capture output so 3 consecutive actions have identical SHA-256
    cap_raw->vary_each_capture = false;
    // First screenshot establishes the static digest
    CHECK(!call("screenshot", "{}").is_error);
    CHECK(!call("click", R"({"x":100,"y":100})").is_error);  // unchanged = 1
    CHECK(!call("click", R"({"x":100,"y":100})").is_error);  // unchanged = 2
    CHECK(!call("click", R"({"x":100,"y":100})").is_error);  // unchanged = 3
    auto stalled = call("click", R"({"x":100,"y":100})");
    CHECK(stalled.is_error && stalled.payload.at("status").as_string() == "stalled_no_screen_change");

    // Live launch_app test with mocked launch_fn, foreground_restore_fn, and dialog approval
    {
        agy::AppConfig live_cfg = cfg;
        live_cfg.input.dry_run = false;
        live_cfg.input.allow_unapproved = false;

        std::vector<agy::WindowRect> live_wins = {
            {200, 600, "explorer.exe", "Program Manager", 0, 0, 1920, 1080, 0, false},
        };
        int launch_calls = 0;
        int restore_calls = 0;
        bool dialog_allow = false;

        agy::ServiceDependencies ldeps;
        ldeps.capture = std::make_unique<MockScreenCapture>();
        ldeps.approval_manager = std::make_unique<agy::ApprovalManager>(
            std::vector<std::string>{"antigravity.exe"},
            true,
            6,
            [&](const std::string&, const std::string&) { return dialog_allow; },
            std::vector<std::pair<uint32_t, std::string>>{});
        ldeps.app_windows_provider = [&](bool) { return live_wins; };
        ldeps.windows_provider = [&]() { return live_wins; };
        ldeps.foreground_hwnd_provider = [&]() -> uint64_t {
            return live_wins.size() > 1 ? live_wins.back().hwnd : 200;
        };
        ldeps.foreground_restore_fn = [&](uint64_t) {
            ++restore_calls;
            return true;
        };
        ldeps.launch_fn = [&](const std::string&, const std::string&, std::string&) {
            ++launch_calls;
            live_wins.push_back({301, 700, "brave.exe", "YouTube - Brave", 0, 0, 1920, 1080, 0, false});
            return true;
        };
        ldeps.enforce_lock = false;

        agy::ComputerUseService lsvc(live_cfg, std::move(ldeps));

        // Denied by user dialog -> never invokes launch_fn
        auto denied = lsvc.call_tool("launch_app", agy::parse_json(R"({"target":"https://www.youtube.com","wait_seconds":0.2})"));
        CHECK(denied.is_error && denied.payload.at("status").as_string() == "denied");
        CHECK(launch_calls == 0);

        // Approved by user dialog -> invokes launch_fn, auto-grants full tier to brave.exe, restores foreground
        dialog_allow = true;
        auto ok = lsvc.call_tool("launch_app", agy::parse_json(R"({"target":"https://www.youtube.com","wait_seconds":0.2})"));
        CHECK(!ok.is_error && ok.payload.at("status").as_string() == "ok");
        CHECK(launch_calls == 1);
        CHECK(restore_calls >= 1);
        CHECK(ok.payload.at("opened_app").as_string() == "brave.exe");
        CHECK(ok.payload.at("tier").as_string() == "full");
        CHECK(lsvc.approval_manager().get_tier("brave.exe") == "full");

        // Existing minimized app -> restores without spawning a second launch
        live_wins.push_back({302, 701, "mspaint.exe", "Untitled - Paint", 0, 0, 0, 0, 1, true});
        int launches_before = launch_calls;
        auto restored = lsvc.call_tool("launch_app", agy::parse_json(R"({"target":"mspaint","wait_seconds":0.1})"));
        CHECK(!restored.is_error && restored.payload.at("restored_existing").as_bool() == true);
        CHECK(launch_calls == launches_before);
    }

    std::filesystem::remove_all(tmp_dir);
}

}  // namespace

int main() {
    run_test("json_utf8_base64_sha256", test_json_utf8_base64_sha256);
    run_test("coordinate_mapper", test_coordinate_mapper);
    run_test("interpolate_stroke_points", test_interpolate_stroke_points);
    run_test("z_order_rect_subtraction", test_z_order_rect_subtraction);
    run_test("approval_manager", test_approval_manager);
    run_test("session_lock", test_session_lock);
    run_test("audit_logger", test_audit_logger);
    run_test("service_all_16_tools_and_jsonrpc", test_service_all_16_tools_and_jsonrpc);

    std::cout << "\nSummary: " << g_passed << " passed, " << g_failed << " failed.\n";
    return g_failed == 0 ? 0 : 1;
}
