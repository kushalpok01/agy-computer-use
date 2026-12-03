#pragma once

#include <cstddef>
#include <cstdint>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace agy {

class JsonValue;
using JsonArray = std::vector<JsonValue>;
using JsonObject = std::vector<std::pair<std::string, JsonValue>>;

class JsonValue {
public:
    enum class Type {
        Null,
        Bool,
        Int,
        Double,
        String,
        Array,
        Object
    };

    JsonValue() noexcept;
    JsonValue(std::nullptr_t) noexcept;
    JsonValue(bool value) noexcept;
    JsonValue(int value) noexcept;
    JsonValue(long value) noexcept;
    JsonValue(int64_t value) noexcept;
    JsonValue(uint32_t value) noexcept;
    JsonValue(unsigned long value) noexcept;
    JsonValue(uint64_t value) noexcept;
    JsonValue(double value) noexcept;
    JsonValue(const char* value);
    JsonValue(std::string value) noexcept;
    JsonValue(std::string_view value);
    JsonValue(JsonArray value);
    JsonValue(JsonObject value);

    JsonValue(const JsonValue& other);
    JsonValue(JsonValue&& other) noexcept;
    JsonValue& operator=(const JsonValue& other);
    JsonValue& operator=(JsonValue&& other) noexcept;
    ~JsonValue();

    static JsonValue make_object();
    static JsonValue make_array();

    Type type() const noexcept { return type_; }
    bool is_null() const noexcept { return type_ == Type::Null; }
    bool is_bool() const noexcept { return type_ == Type::Bool; }
    bool is_int() const noexcept { return type_ == Type::Int; }
    bool is_double() const noexcept { return type_ == Type::Double; }
    bool is_number() const noexcept { return type_ == Type::Int || type_ == Type::Double; }
    bool is_string() const noexcept { return type_ == Type::String; }
    bool is_array() const noexcept { return type_ == Type::Array; }
    bool is_object() const noexcept { return type_ == Type::Object; }

    bool as_bool() const;
    int64_t as_int() const;
    double as_double() const;
    const std::string& as_string() const;
    std::string& as_string();
    const JsonArray& as_array() const;
    JsonArray& as_array();
    const JsonObject& as_object() const;
    JsonObject& as_object();

    size_t size() const noexcept;
    bool empty() const noexcept;
    void push_back(JsonValue val);

    bool contains(std::string_view key) const;
    const JsonValue& at(std::string_view key) const;
    JsonValue& at(std::string_view key);
    JsonValue& operator[](std::string_view key);
    void set(std::string key, JsonValue val);

    std::string get_string(std::string_view key, std::string def = "") const;
    int64_t get_int(std::string_view key, int64_t def = 0) const;
    double get_double(std::string_view key, double def = 0.0) const;
    bool get_bool(std::string_view key, bool def = false) const;

    const JsonValue* find(std::string_view key) const;
    JsonValue* find(std::string_view key);

    bool operator==(const JsonValue& other) const;
    bool operator!=(const JsonValue& other) const { return !(*this == other); }

private:
    Type type_ = Type::Null;
    union {
        bool bool_val_;
        int64_t int_val_;
        double double_val_;
    };
    std::string str_val_;
    std::unique_ptr<JsonArray> arr_val_;
    std::unique_ptr<JsonObject> obj_val_;
};

JsonValue parse_json(std::string_view input);
std::string dump_json(const JsonValue& v, int indent = -1);

std::string base64_encode(const uint8_t* data, size_t len);
std::string base64_encode(const std::vector<uint8_t>& data);

std::string utc_iso8601_now();

std::string sha256_hex(const uint8_t* data, size_t len);
std::string sha256_hex(std::string_view data);

}  // namespace agy
