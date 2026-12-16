cmake_minimum_required(VERSION 3.20)
project(AutoMasLocalRdp LANGUAGES C CXX)

if(NOT MSVC OR NOT WIN32 OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR "AUTO-MAS local RDP requires x64 Windows and MSVC")
endif()

set(YCN_BUILD_DIRTY_DIAG_TESTS OFF CACHE BOOL "Build Yomori test executables")
set(YCN_VERIFY_TOOL "${CMAKE_CURRENT_SOURCE_DIR}/yomori/verify_native_runtime.py"
    CACHE FILEPATH "Yomori PE runtime verifier")
add_subdirectory(yomori/RdpNative)

add_executable(auto-mas-local-rdp host.cpp)
target_compile_features(auto-mas-local-rdp PRIVATE cxx_std_17)
target_compile_definitions(auto-mas-local-rdp PRIVATE _WIN32_WINNT=0x0A00)
target_compile_options(auto-mas-local-rdp PRIVATE /utf-8)
target_include_directories(auto-mas-local-rdp PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/yomori/RdpNative" "${VCPKG_INST}/include")
target_link_libraries(auto-mas-local-rdp PRIVATE ycn_rdp "${VCPKG_INST}/lib/cjson.lib"
    user32 gdi32 ole32 d3d11 dxgi dcomp)
