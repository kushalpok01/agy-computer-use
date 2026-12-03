cmake_minimum_required(VERSION 3.20)
project(agy_computer_use_native LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Static MSVC runtime (/MT in Release, /MTd in Debug) so the binary has zero
# VC++ redistributable DLL dependencies.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

set(AGY_CORE_SOURCES
    src/json.cpp
    src/coords.cpp
    src/config.cpp
    src/capture.cpp
    src/killswitch.cpp
    src/input_driver.cpp
    src/approvals.cpp
    src/lock.cpp
    src/audit.cpp
    src/server.cpp
)

add_library(agy_cu_core STATIC ${AGY_CORE_SOURCES})

target_include_directories(agy_cu_core PUBLIC
    ${CMAKE_CURRENT_SOURCE_DIR}/src
)

target_compile_definitions(agy_cu_core PUBLIC
    WIN32_LEAN_AND_MEAN
    NOMINMAX
    UNICODE
    _UNICODE
)

if(MSVC)
    target_compile_options(agy_cu_core PUBLIC
        /std:c++20
        /EHsc
        /utf-8
        /W3
        $<$<CONFIG:Release>:/O2>
    )
endif()

target_link_libraries(agy_cu_core PUBLIC
    user32
    gdi32
    dwmapi
    windowscodecs
    ole32
    oleaut32
    advapi32
    shcore
    shell32
    bcrypt
)

add_executable(agy-computer-use src/main.cpp)
target_link_libraries(agy-computer-use PRIVATE agy_cu_core)

add_custom_command(TARGET agy-computer-use POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E make_directory "${CMAKE_SOURCE_DIR}/../bin"
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
        "$<TARGET_FILE:agy-computer-use>"
        "${CMAKE_SOURCE_DIR}/../bin/agy-computer-use.exe"
    COMMENT "Copying agy-computer-use.exe to ${CMAKE_SOURCE_DIR}/../bin/agy-computer-use.exe"
)

add_executable(test_native tests/test_native.cpp)
target_link_libraries(test_native PRIVATE agy_cu_core)
