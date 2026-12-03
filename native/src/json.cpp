#include "json.hpp"

#include <algorithm>
#include <array>
#include <charconv>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <limits>
#include <stdexcept>

namespace agy {

// ============================================================================
// JsonValue implementation
// ============================================================================

JsonValue::JsonValue() noexcept : type_(Type::Null), int_val_(0) {}

JsonValue::JsonValue(std::nullptr_t) noexcept : type_(Type::Null), int_val_(0) {}

JsonValue::JsonValue(bool value) noexcept : type_(Type::Bool), bool_val_(value) {}

JsonValue::JsonValue(int value) noexcept : type_(Type::Int), int_val_(static_cast<int64_t>(value)) {}

JsonValue::JsonValue(long value) noexcept : type_(Type::Int), int_val_(static_cast<int64_t>(value)) {}

JsonValue::JsonValue(int64_t value) noexcept : type_(Type::Int), int_val_(value) {}

JsonValue::JsonValue(uint32_t value) noexcept : type_(Type::Int), int_val_(static_cast<int64_t>(value)) {}

JsonValue::JsonValue(unsigned long value) noexcept : type_(Type::Int), int_val_(static_cast<int64_t>(value)) {}

JsonValue::JsonValue(uint64_t value) noexcept : type_(Type::Int), int_val_(static_cast<int64_t>(value)) {}

JsonValue::JsonValue(double value) noexcept : type_(Type::Double), double_val_(value) {}

JsonValue::JsonValue(const char* value)
    : type_(value ? Type::String : Type::Null), int_val_(0), str_val_(value ? value : "") {}

JsonValue::JsonValue(std::string value) noexcept
    : type_(Type::String), int_val_(0), str_val_(std::move(value)) {}

JsonValue::JsonValue(std::string_view value)
    : type_(Type::String), int_val_(0), str_val_(value) {}

JsonValue::JsonValue(JsonArray value)
    : type_(Type::Array), int_val_(0), arr_val_(std::make_unique<JsonArray>(std::move(value))) {}

JsonValue::JsonValue(JsonObject value)
    : type_(Type::Object), int_val_(0), obj_val_(std::make_unique<JsonObject>(std::move(value))) {}

JsonValue::JsonValue(const JsonValue& other) : type_(other.type_), int_val_(0) {
    switch (type_) {
        case Type::Null:
            break;
        case Type::Bool:
            bool_val_ = other.bool_val_;
            break;
        case Type::Int:
            int_val_ = other.int_val_;
            break;
        case Type::Double:
            double_val_ = other.double_val_;
            break;
        case Type::String:
            str_val_ = other.str_val_;
            break;
        case Type::Array:
            arr_val_ = std::make_unique<JsonArray>(*other.arr_val_);
            break;
        case Type::Object:
            obj_val_ = std::make_unique<JsonObject>(*other.obj_val_);
            break;
    }
}

JsonValue::JsonValue(JsonValue&& other) noexcept
    : type_(other.type_),
      int_val_(0),
      str_val_(std::move(other.str_val_)),
      arr_val_(std::move(other.arr_val_)),
      obj_val_(std::move(other.obj_val_)) {
    switch (type_) {
        case Type::Bool:
            bool_val_ = other.bool_val_;
            break;
        case Type::Int:
            int_val_ = other.int_val_;
            break;
        case Type::Double:
            double_val_ = other.double_val_;
            break;
        default:
            break;
    }
    other.type_ = Type::Null;
    other.int_val_ = 0;
}

JsonValue& JsonValue::operator=(const JsonValue& other) {
    if (this != &other) {
        JsonValue copy(other);
        *this = std::move(copy);
    }
    return *this;
}

JsonValue& JsonValue::operator=(JsonValue&& other) noexcept {
    if (this != &other) {
        type_ = other.type_;
        switch (type_) {
            case Type::Bool:
                bool_val_ = other.bool_val_;
                break;
            case Type::Int:
                int_val_ = other.int_val_;
                break;
            case Type::Double:
                double_val_ = other.double_val_;
                break;
            default:
                int_val_ = 0;
                break;
        }
        str_val_ = std::move(other.str_val_);
        arr_val_ = std::move(other.arr_val_);
        obj_val_ = std::move(other.obj_val_);
        other.type_ = Type::Null;
        other.int_val_ = 0;
    }
    return *this;
}

JsonValue::~JsonValue() = default;

JsonValue JsonValue::make_object() {
    return JsonValue(JsonObject{});
}

JsonValue JsonValue::make_array() {
    return JsonValue(JsonArray{});
}

bool JsonValue::as_bool() const {
    if (type_ != Type::Bool) {
        throw std::runtime_error("JsonValue is not a bool");
    }
    return bool_val_;
}

int64_t JsonValue::as_int() const {
    if (type_ == Type::Int) {
        return int_val_;
    }
    if (type_ == Type::Double) {
        return static_cast<int64_t>(double_val_);
    }
    throw std::runtime_error("JsonValue is not a number");
}

double JsonValue::as_double() const {
    if (type_ == Type::Double) {
        return double_val_;
    }
    if (type_ == Type::Int) {
        return static_cast<double>(int_val_);
    }
    throw std::runtime_error("JsonValue is not a number");
}

const std::string& JsonValue::as_string() const {
    if (type_ != Type::String) {
        throw std::runtime_error("JsonValue is not a string");
    }
    return str_val_;
}

std::string& JsonValue::as_string() {
    if (type_ != Type::String) {
        throw std::runtime_error("JsonValue is not a string");
    }
    return str_val_;
}

const JsonArray& JsonValue::as_array() const {
    if (type_ != Type::Array || !arr_val_) {
        throw std::runtime_error("JsonValue is not an array");
    }
    return *arr_val_;
}

JsonArray& JsonValue::as_array() {
    if (type_ != Type::Array || !arr_val_) {
        throw std::runtime_error("JsonValue is not an array");
    }
    return *arr_val_;
}

const JsonObject& JsonValue::as_object() const {
    if (type_ != Type::Object || !obj_val_) {
        throw std::runtime_error("JsonValue is not an object");
    }
    return *obj_val_;
}

JsonObject& JsonValue::as_object() {
    if (type_ != Type::Object || !obj_val_) {
        throw std::runtime_error("JsonValue is not an object");
    }
    return *obj_val_;
}

size_t JsonValue::size() const noexcept {
    switch (type_) {
        case Type::Array:
            return arr_val_ ? arr_val_->size() : 0;
        case Type::Object:
            return obj_val_ ? obj_val_->size() : 0;
        case Type::String:
            return str_val_.size();
        default:
            return 0;
    }
}

bool JsonValue::empty() const noexcept {
    return size() == 0;
}

void JsonValue::push_back(JsonValue val) {
    if (type_ == Type::Null) {
        type_ = Type::Array;
        arr_val_ = std::make_unique<JsonArray>();
    }
    if (type_ != Type::Array || !arr_val_) {
        throw std::runtime_error("JsonValue is not an array");
    }
    arr_val_->push_back(std::move(val));
}

const JsonValue* JsonValue::find(std::string_view key) const {
    if (type_ != Type::Object || !obj_val_) {
        return nullptr;
    }
    for (const auto& [k, v] : *obj_val_) {
        if (k == key) {
            return &v;
        }
    }
    return nullptr;
}

JsonValue* JsonValue::find(std::string_view key) {
    if (type_ != Type::Object || !obj_val_) {
        return nullptr;
    }
    for (auto& [k, v] : *obj_val_) {
        if (k == key) {
            return &v;
        }
    }
    return nullptr;
}

bool JsonValue::contains(std::string_view key) const {
    return find(key) != nullptr;
}

const JsonValue& JsonValue::at(std::string_view key) const {
    const JsonValue* ptr = find(key);
    if (!ptr) {
        throw std::out_of_range("JsonValue key not found: " + std::string(key));
    }
    return *ptr;
}

JsonValue& JsonValue::at(std::string_view key) {
    JsonValue* ptr = find(key);
    if (!ptr) {
        throw std::out_of_range("JsonValue key not found: " + std::string(key));
    }
    return *ptr;
}

JsonValue& JsonValue::operator[](std::string_view key) {
    if (type_ == Type::Null) {
        type_ = Type::Object;
        obj_val_ = std::make_unique<JsonObject>();
    }
    if (type_ != Type::Object || !obj_val_) {
        throw std::runtime_error("JsonValue is not an object");
    }
    for (auto& [k, v] : *obj_val_) {
        if (k == key) {
            return v;
        }
    }
    obj_val_->emplace_back(std::string(key), JsonValue{});
    return obj_val_->back().second;
}

void JsonValue::set(std::string key, JsonValue val) {
    if (type_ == Type::Null) {
        type_ = Type::Object;
        obj_val_ = std::make_unique<JsonObject>();
    }
    if (type_ != Type::Object || !obj_val_) {
        throw std::runtime_error("JsonValue is not an object");
    }
    for (auto& [k, v] : *obj_val_) {
        if (k == key) {
            v = std::move(val);
            return;
        }
    }
    obj_val_->emplace_back(std::move(key), std::move(val));
}

std::string JsonValue::get_string(std::string_view key, std::string def) const {
    const JsonValue* ptr = find(key);
    if (ptr && ptr->is_string()) {
        return ptr->as_string();
    }
    return def;
}

int64_t JsonValue::get_int(std::string_view key, int64_t def) const {
    const JsonValue* ptr = find(key);
    if (ptr && ptr->is_number()) {
        return ptr->as_int();
    }
    return def;
}

double JsonValue::get_double(std::string_view key, double def) const {
    const JsonValue* ptr = find(key);
    if (ptr && ptr->is_number()) {
        return ptr->as_double();
    }
    return def;
}

bool JsonValue::get_bool(std::string_view key, bool def) const {
    const JsonValue* ptr = find(key);
    if (ptr && ptr->is_bool()) {
        return ptr->as_bool();
    }
    return def;
}

bool JsonValue::operator==(const JsonValue& other) const {
    if (type_ != other.type_) {
        return false;
    }
    switch (type_) {
        case Type::Null:
            return true;
        case Type::Bool:
            return bool_val_ == other.bool_val_;
        case Type::Int:
            return int_val_ == other.int_val_;
        case Type::Double:
            return double_val_ == other.double_val_;
        case Type::String:
            return str_val_ == other.str_val_;
        case Type::Array:
            return *arr_val_ == *other.arr_val_;
        case Type::Object:
            return *obj_val_ == *other.obj_val_;
    }
    return false;
}

// ============================================================================
// RFC-8259 JSON Parser
// ============================================================================

namespace {

constexpr int kMaxParseDepth = 512;

class JsonParser {
public:
    explicit JsonParser(std::string_view input) : s_(input), pos_(0) {}

    JsonValue parse() {
        skip_ws();
        JsonValue val = parse_value(0);
        skip_ws();
        if (pos_ != s_.size()) {
            throw std::runtime_error("Trailing garbage after JSON value");
        }
        return val;
    }

private:
    std::string_view s_;
    size_t pos_;

    void skip_ws() {
        while (pos_ < s_.size()) {
            char c = s_[pos_];
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
                ++pos_;
            } else {
                break;
            }
        }
    }

    char peek() const {
        if (pos_ >= s_.size()) {
            throw std::runtime_error("Unexpected end of JSON input");
        }
        return s_[pos_];
    }

    char get() {
        char c = peek();
        ++pos_;
        return c;
    }

    JsonValue parse_value(int depth) {
        if (depth > kMaxParseDepth) {
            throw std::runtime_error("JSON nesting depth exceeded");
        }
        skip_ws();
        char c = peek();
        switch (c) {
            case 'n':
                return parse_null();
            case 't':
            case 'f':
                return parse_bool();
            case '"':
                return JsonValue(parse_string());
            case '[':
                return parse_array(depth + 1);
            case '{':
                return parse_object(depth + 1);
            default:
                if (c == '-' || (c >= '0' && c <= '9')) {
                    return parse_number();
                }
                throw std::runtime_error(std::string("Unexpected character in JSON: ") + c);
        }
    }

    JsonValue parse_null() {
        if (s_.substr(pos_, 4) == "null") {
            pos_ += 4;
            return JsonValue(nullptr);
        }
        throw std::runtime_error("Invalid literal in JSON (expected null)");
    }

    JsonValue parse_bool() {
        if (s_.substr(pos_, 4) == "true") {
            pos_ += 4;
            return JsonValue(true);
        }
        if (s_.substr(pos_, 5) == "false") {
            pos_ += 5;
            return JsonValue(false);
        }
        throw std::runtime_error("Invalid boolean literal in JSON");
    }

    static uint32_t parse_hex4(std::string_view sv) {
        if (sv.size() != 4) {
            throw std::runtime_error("Truncated \\uXXXX escape in JSON string");
        }
        uint32_t value = 0;
        for (char c : sv) {
            value <<= 4;
            if (c >= '0' && c <= '9') {
                value |= static_cast<uint32_t>(c - '0');
            } else if (c >= 'a' && c <= 'f') {
                value |= static_cast<uint32_t>(c - 'a' + 10);
            } else if (c >= 'A' && c <= 'F') {
                value |= static_cast<uint32_t>(c - 'A' + 10);
            } else {
                throw std::runtime_error("Invalid hex digit in \\uXXXX escape");
            }
        }
        return value;
    }

    static void append_utf8(std::string& out, uint32_t cp) {
        if (cp <= 0x7F) {
            out.push_back(static_cast<char>(cp));
        } else if (cp <= 0x7FF) {
            out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp <= 0xFFFF) {
            out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else if (cp <= 0x10FFFF) {
            out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
            out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
        } else {
            throw std::runtime_error("Invalid Unicode code point");
        }
    }

    std::string parse_string() {
        if (get() != '"') {
            throw std::runtime_error("Expected '\"' at start of JSON string");
        }
        std::string out;
        while (pos_ < s_.size()) {
            unsigned char uc = static_cast<unsigned char>(s_[pos_++]);
            if (uc == '"') {
                return out;
            }
            if (uc < 0x20) {
                throw std::runtime_error("Unescaped control character in JSON string");
            }
            if (uc != '\\') {
                out.push_back(static_cast<char>(uc));
                continue;
            }
            if (pos_ >= s_.size()) {
                throw std::runtime_error("Unterminated escape sequence in JSON string");
            }
            char esc = s_[pos_++];
            switch (esc) {
                case '"':
                    out.push_back('"');
                    break;
                case '\\':
                    out.push_back('\\');
                    break;
                case '/':
                    out.push_back('/');
                    break;
                case 'b':
                    out.push_back('\b');
                    break;
                case 'f':
                    out.push_back('\f');
                    break;
                case 'n':
                    out.push_back('\n');
                    break;
                case 'r':
                    out.push_back('\r');
                    break;
                case 't':
                    out.push_back('\t');
                    break;
                case 'u': {
                    if (pos_ + 4 > s_.size()) {
                        throw std::runtime_error("Truncated \\uXXXX escape in JSON string");
                    }
                    uint32_t cp = parse_hex4(s_.substr(pos_, 4));
                    pos_ += 4;
                    if (cp >= 0xD800 && cp <= 0xDBFF) {
                        // High surrogate must be followed by low surrogate.
                        if (pos_ + 6 > s_.size() || s_[pos_] != '\\' || s_[pos_ + 1] != 'u') {
                            throw std::runtime_error("Unpaired UTF-16 high surrogate in JSON string");
                        }
                        uint32_t low = parse_hex4(s_.substr(pos_ + 2, 4));
                        if (low < 0xDC00 || low > 0xDFFF) {
                            throw std::runtime_error("Invalid UTF-16 low surrogate in JSON string");
                        }
                        pos_ += 6;
                        uint32_t full = 0x10000 + (((cp - 0xD800) << 10) | (low - 0xDC00));
                        append_utf8(out, full);
                    } else if (cp >= 0xDC00 && cp <= 0xDFFF) {
                        throw std::runtime_error("Unexpected UTF-16 low surrogate in JSON string");
                    } else {
                        append_utf8(out, cp);
                    }
                    break;
                }
                default:
                    throw std::runtime_error("Invalid escape character in JSON string");
            }
        }
        throw std::runtime_error("Unterminated JSON string");
    }

    JsonValue parse_number() {
        size_t start = pos_;
        bool is_float = false;

        if (pos_ < s_.size() && s_[pos_] == '-') {
            ++pos_;
        }
        if (pos_ >= s_.size()) {
            throw std::runtime_error("Invalid number in JSON");
        }
        if (s_[pos_] == '0') {
            ++pos_;
            if (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') {
                throw std::runtime_error("Leading zero not allowed in JSON number");
            }
        } else if (s_[pos_] >= '1' && s_[pos_] <= '9') {
            ++pos_;
            while (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') {
                ++pos_;
            }
        } else {
            throw std::runtime_error("Invalid number in JSON");
        }

        if (pos_ < s_.size() && s_[pos_] == '.') {
            is_float = true;
            ++pos_;
            if (pos_ >= s_.size() || s_[pos_] < '0' || s_[pos_] > '9') {
                throw std::runtime_error("Expected digit after decimal point in JSON number");
            }
            while (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') {
                ++pos_;
            }
        }

        if (pos_ < s_.size() && (s_[pos_] == 'e' || s_[pos_] == 'E')) {
            is_float = true;
            ++pos_;
            if (pos_ < s_.size() && (s_[pos_] == '+' || s_[pos_] == '-')) {
                ++pos_;
            }
            if (pos_ >= s_.size() || s_[pos_] < '0' || s_[pos_] > '9') {
                throw std::runtime_error("Expected digit in exponent of JSON number");
            }
            while (pos_ < s_.size() && s_[pos_] >= '0' && s_[pos_] <= '9') {
                ++pos_;
            }
        }

        std::string_view token = s_.substr(start, pos_ - start);
        if (!is_float) {
            int64_t ival = 0;
            auto res = std::from_chars(token.data(), token.data() + token.size(), ival);
            if (res.ec == std::errc() && res.ptr == token.data() + token.size()) {
                return JsonValue(ival);
            }
            // Fall through to double for integers outside int64_t range.
        }

        double dval = 0.0;
        auto res = std::from_chars(token.data(), token.data() + token.size(), dval);
        if (res.ec != std::errc() || res.ptr != token.data() + token.size() || !std::isfinite(dval)) {
            throw std::runtime_error("Invalid or out-of-range floating-point number in JSON");
        }
        return JsonValue(dval);
    }

    JsonValue parse_array(int depth) {
        get();  // '['
        JsonArray arr;
        skip_ws();
        if (pos_ < s_.size() && s_[pos_] == ']') {
            ++pos_;
            return JsonValue(std::move(arr));
        }
        while (true) {
            arr.push_back(parse_value(depth));
            skip_ws();
            char c = get();
            if (c == ']') {
                break;
            }
            if (c != ',') {
                throw std::runtime_error("Expected ',' or ']' in JSON array");
            }
        }
        return JsonValue(std::move(arr));
    }

    JsonValue parse_object(int depth) {
        get();  // '{'
        JsonObject obj;
        skip_ws();
        if (pos_ < s_.size() && s_[pos_] == '}') {
            ++pos_;
            return JsonValue(std::move(obj));
        }
        while (true) {
            skip_ws();
            if (peek() != '"') {
                throw std::runtime_error("Expected string key in JSON object");
            }
            std::string key = parse_string();
            skip_ws();
            if (get() != ':') {
                throw std::runtime_error("Expected ':' after key in JSON object");
            }
            JsonValue val = parse_value(depth);
            bool replaced = false;
            for (auto& [k, v] : obj) {
                if (k == key) {
                    v = std::move(val);
                    replaced = true;
                    break;
                }
            }
            if (!replaced) {
                obj.emplace_back(std::move(key), std::move(val));
            }
            skip_ws();
            char c = get();
            if (c == '}') {
                break;
            }
            if (c != ',') {
                throw std::runtime_error("Expected ',' or '}' in JSON object");
            }
        }
        return JsonValue(std::move(obj));
    }
};

void escape_json_string(const std::string& s, std::string& out) {
    out.push_back('"');
    for (unsigned char c : s) {
        switch (c) {
            case '"':
                out += "\\\"";
                break;
            case '\\':
                out += "\\\\";
                break;
            case '\b':
                out += "\\b";
                break;
            case '\f':
                out += "\\f";
                break;
            case '\n':
                out += "\\n";
                break;
            case '\r':
                out += "\\r";
                break;
            case '\t':
                out += "\\t";
                break;
            default:
                if (c < 0x20) {
                    static constexpr char kHex[] = "0123456789abcdef";
                    out += "\\u00";
                    out.push_back(kHex[(c >> 4) & 0x0F]);
                    out.push_back(kHex[c & 0x0F]);
                } else {
                    out.push_back(static_cast<char>(c));
                }
                break;
        }
    }
    out.push_back('"');
}

void dump_json_impl(const JsonValue& v, int indent, int level, std::string& out) {
    switch (v.type()) {
        case JsonValue::Type::Null:
            out += "null";
            return;
        case JsonValue::Type::Bool:
            out += v.as_bool() ? "true" : "false";
            return;
        case JsonValue::Type::Int: {
            char buf[32];
            auto res = std::to_chars(buf, buf + sizeof(buf), v.as_int());
            out.append(buf, res.ptr);
            return;
        }
        case JsonValue::Type::Double: {
            double d = v.as_double();
            if (!std::isfinite(d)) {
                out += "null";
                return;
            }
            if (d == 0.0) {
                d = 0.0;  // Avoid "-0.0"
            }
            char buf[64];
            auto res = std::to_chars(buf, buf + sizeof(buf), d, std::chars_format::general);
            std::string_view sv(buf, static_cast<size_t>(res.ptr - buf));
            out.append(sv);
            if (sv.find('.') == std::string_view::npos &&
                sv.find('e') == std::string_view::npos &&
                sv.find('E') == std::string_view::npos) {
                out += ".0";
            }
            return;
        }
        case JsonValue::Type::String:
            escape_json_string(v.as_string(), out);
            return;
        case JsonValue::Type::Array: {
            const auto& arr = v.as_array();
            if (arr.empty()) {
                out += "[]";
                return;
            }
            out.push_back('[');
            for (size_t i = 0; i < arr.size(); ++i) {
                if (i > 0) {
                    out.push_back(',');
                }
                if (indent >= 0) {
                    out.push_back('\n');
                    out.append(static_cast<size_t>((level + 1) * indent), ' ');
                }
                dump_json_impl(arr[i], indent, level + 1, out);
            }
            if (indent >= 0) {
                out.push_back('\n');
                out.append(static_cast<size_t>(level * indent), ' ');
            }
            out.push_back(']');
            return;
        }
        case JsonValue::Type::Object: {
            const auto& obj = v.as_object();
            if (obj.empty()) {
                out += "{}";
                return;
            }
            out.push_back('{');
            for (size_t i = 0; i < obj.size(); ++i) {
                if (i > 0) {
                    out.push_back(',');
                }
                if (indent >= 0) {
                    out.push_back('\n');
                    out.append(static_cast<size_t>((level + 1) * indent), ' ');
                }
                escape_json_string(obj[i].first, out);
                out += (indent >= 0) ? ": " : ":";
                dump_json_impl(obj[i].second, indent, level + 1, out);
            }
            if (indent >= 0) {
                out.push_back('\n');
                out.append(static_cast<size_t>(level * indent), ' ');
            }
            out.push_back('}');
            return;
        }
    }
}

}  // namespace

JsonValue parse_json(std::string_view input) {
    JsonParser parser(input);
    return parser.parse();
}

std::string dump_json(const JsonValue& v, int indent) {
    std::string out;
    out.reserve(128);
    dump_json_impl(v, indent, 0, out);
    return out;
}

// ============================================================================
// Base64 encoding
// ============================================================================

std::string base64_encode(const uint8_t* data, size_t len) {
    static constexpr char kTable[] =
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    if (!data || len == 0) {
        return {};
    }
    std::string out;
    out.reserve(((len + 2) / 3) * 4);

    size_t i = 0;
    while (i + 3 <= len) {
        uint32_t n = (static_cast<uint32_t>(data[i]) << 16) |
                     (static_cast<uint32_t>(data[i + 1]) << 8) |
                     static_cast<uint32_t>(data[i + 2]);
        out.push_back(kTable[(n >> 18) & 0x3F]);
        out.push_back(kTable[(n >> 12) & 0x3F]);
        out.push_back(kTable[(n >> 6) & 0x3F]);
        out.push_back(kTable[n & 0x3F]);
        i += 3;
    }

    size_t rem = len - i;
    if (rem == 1) {
        uint32_t n = static_cast<uint32_t>(data[i]) << 16;
        out.push_back(kTable[(n >> 18) & 0x3F]);
        out.push_back(kTable[(n >> 12) & 0x3F]);
        out.push_back('=');
        out.push_back('=');
    } else if (rem == 2) {
        uint32_t n = (static_cast<uint32_t>(data[i]) << 16) |
                     (static_cast<uint32_t>(data[i + 1]) << 8);
        out.push_back(kTable[(n >> 18) & 0x3F]);
        out.push_back(kTable[(n >> 12) & 0x3F]);
        out.push_back(kTable[(n >> 6) & 0x3F]);
        out.push_back('=');
    }
    return out;
}

std::string base64_encode(const std::vector<uint8_t>& data) {
    return base64_encode(data.data(), data.size());
}

// ============================================================================
// UTC ISO-8601 Timestamp
// ============================================================================

std::string utc_iso8601_now() {
    using namespace std::chrono;
    auto now = system_clock::now();
    auto us = duration_cast<microseconds>(now.time_since_epoch());
    auto secs = duration_cast<seconds>(us);
    int64_t frac_us = (us - secs).count();
    if (frac_us < 0) {
        secs -= seconds(1);
        frac_us += 1'000'000;
    }

    std::time_t tt = static_cast<std::time_t>(secs.count());
    std::tm utc_tm{};
#if defined(_WIN32)
    gmtime_s(&utc_tm, &tt);
#else
    gmtime_r(&tt, &utc_tm);
#endif

    char buf[40];
    std::snprintf(
        buf,
        sizeof(buf),
        "%04d-%02d-%02dT%02d:%02d:%02d.%06lldZ",
        utc_tm.tm_year + 1900,
        utc_tm.tm_mon + 1,
        utc_tm.tm_mday,
        utc_tm.tm_hour,
        utc_tm.tm_min,
        utc_tm.tm_sec,
        static_cast<long long>(frac_us));
    return std::string(buf);
}

// ============================================================================
// FIPS-180-4 SHA-256
// ============================================================================

namespace {

inline uint32_t rotr32(uint32_t x, uint32_t n) noexcept {
    return (x >> n) | (x << (32 - n));
}

constexpr std::array<uint32_t, 64> kSha256K = {
    0x428a2f98u, 0x71374491u, 0xb5c0fbcfu, 0xe9b5dba5u,
    0x3956c25bu, 0x59f111f1u, 0x923f82a4u, 0xab1c5ed5u,
    0xd807aa98u, 0x12835b01u, 0x243185beu, 0x550c7dc3u,
    0x72be5d74u, 0x80deb1feu, 0x9bdc06a7u, 0xc19bf174u,
    0xe49b69c1u, 0xefbe4786u, 0x0fc19dc6u, 0x240ca1ccu,
    0x2de92c6fu, 0x4a7484aau, 0x5cb0a9dcu, 0x76f988dau,
    0x983e5152u, 0xa831c66du, 0xb00327c8u, 0xbf597fc7u,
    0xc6e00bf3u, 0xd5a79147u, 0x06ca6351u, 0x14292967u,
    0x27b70a85u, 0x2e1b2138u, 0x4d2c6dfcu, 0x53380d13u,
    0x650a7354u, 0x766a0abbu, 0x81c2c92eu, 0x92722c85u,
    0xa2bfe8a1u, 0xa81a664bu, 0xc24b8b70u, 0xc76c51a3u,
    0xd192e819u, 0xd6990624u, 0xf40e3585u, 0x106aa070u,
    0x19a4c116u, 0x1e376c08u, 0x2748774cu, 0x34b0bcb5u,
    0x391c0cb3u, 0x4ed8aa4au, 0x5b9cca4fu, 0x682e6ff3u,
    0x748f82eeu, 0x78a5636fu, 0x84c87814u, 0x8cc70208u,
    0x90befffau, 0xa4506cebu, 0xbef9a3f7u, 0xc67178f2u
};

void sha256_transform(uint32_t state[8], const uint8_t block[64]) noexcept {
    uint32_t w[64];
    for (int i = 0; i < 16; ++i) {
        w[i] = (static_cast<uint32_t>(block[i * 4]) << 24) |
               (static_cast<uint32_t>(block[i * 4 + 1]) << 16) |
               (static_cast<uint32_t>(block[i * 4 + 2]) << 8) |
               static_cast<uint32_t>(block[i * 4 + 3]);
    }
    for (int i = 16; i < 64; ++i) {
        uint32_t s0 = rotr32(w[i - 15], 7) ^ rotr32(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = rotr32(w[i - 2], 17) ^ rotr32(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }

    uint32_t a = state[0];
    uint32_t b = state[1];
    uint32_t c = state[2];
    uint32_t d = state[3];
    uint32_t e = state[4];
    uint32_t f = state[5];
    uint32_t g = state[6];
    uint32_t h = state[7];

    for (int i = 0; i < 64; ++i) {
        uint32_t S1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t temp1 = h + S1 + ch + kSha256K[i] + w[i];
        uint32_t S0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t temp2 = S0 + maj;

        h = g;
        g = f;
        f = e;
        e = d + temp1;
        d = c;
        c = b;
        b = a;
        a = temp1 + temp2;
    }

    state[0] += a;
    state[1] += b;
    state[2] += c;
    state[3] += d;
    state[4] += e;
    state[5] += f;
    state[6] += g;
    state[7] += h;
}

}  // namespace

std::string sha256_hex(const uint8_t* data, size_t len) {
    uint32_t state[8] = {
        0x6a09e667u, 0xbb67ae85u, 0x3c6ef372u, 0xa54ff53au,
        0x510e527fu, 0x9b05688cu, 0x1f83d9abu, 0x5be0cd19u
    };

    uint8_t block[64];
    size_t offset = 0;
    while (offset + 64 <= len) {
        sha256_transform(state, data + offset);
        offset += 64;
    }

    size_t rem = len - offset;
    std::memset(block, 0, sizeof(block));
    if (rem > 0 && data) {
        std::memcpy(block, data + offset, rem);
    }
    block[rem] = 0x80;

    if (rem >= 56) {
        sha256_transform(state, block);
        std::memset(block, 0, sizeof(block));
    }

    uint64_t bit_len = static_cast<uint64_t>(len) * 8ULL;
    for (int i = 0; i < 8; ++i) {
        block[56 + i] = static_cast<uint8_t>((bit_len >> ((7 - i) * 8)) & 0xFFu);
    }
    sha256_transform(state, block);

    static constexpr char kHex[] = "0123456789abcdef";
    std::string hex;
    hex.resize(64);
    for (int i = 0; i < 8; ++i) {
        uint32_t v = state[i];
        for (int j = 0; j < 8; ++j) {
            hex[static_cast<size_t>(i * 8 + j)] = kHex[(v >> ((7 - j) * 4)) & 0x0Fu];
        }
    }
    return hex;
}

std::string sha256_hex(std::string_view data) {
    return sha256_hex(reinterpret_cast<const uint8_t*>(data.data()), data.size());
}

}  // namespace agy
