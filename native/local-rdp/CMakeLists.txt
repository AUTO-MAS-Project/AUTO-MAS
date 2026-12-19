cmake_minimum_required(VERSION 3.20)
project(AutoMasLocalRdp LANGUAGES C CXX)

if(NOT MSVC OR NOT WIN32 OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
  message(FATAL_ERROR "AUTO-MAS local RDP requires x64 Windows and MSVC")
endif()

set(RDP_RUNTIME_SDK "" CACHE PATH "Verified win-x64 experimental RDP runtime SDK")
if(RDP_RUNTIME_SDK)
  get_filename_component(RDP_RUNTIME_ROOT "${RDP_RUNTIME_SDK}" DIRECTORY)
  if(NOT EXISTS "${RDP_RUNTIME_ROOT}/runtime/ycn_rdp.dll")
    message(FATAL_ERROR "Verified shared bridge DLL is missing")
  endif()
  foreach(component IN ITEMS ycn_rdp cjson)
    if(NOT EXISTS "${RDP_RUNTIME_SDK}/lib/${component}.lib")
      message(FATAL_ERROR "Missing shared import library: ${component}")
    endif()
  endforeach()
  add_library(ycn_rdp SHARED IMPORTED)
  set_target_properties(ycn_rdp PROPERTIES
    IMPORTED_IMPLIB "${RDP_RUNTIME_SDK}/lib/ycn_rdp.lib"
    IMPORTED_LOCATION "${RDP_RUNTIME_ROOT}/runtime/ycn_rdp.dll"
    INTERFACE_INCLUDE_DIRECTORIES "${RDP_RUNTIME_SDK}/include")
  set(MAS_RDP_HEADERS "${RDP_RUNTIME_SDK}/include")
  set(MAS_CJSON_IMPORT "${RDP_RUNTIME_SDK}/lib/cjson.lib")
else()
  set(YCN_BUILD_DIRTY_DIAG_TESTS OFF CACHE BOOL "Build Yomori test executables")
  set(YCN_VERIFY_TOOL "${CMAKE_CURRENT_SOURCE_DIR}/yomori/verify_native_runtime.py"
      CACHE FILEPATH "Yomori PE runtime verifier")
  add_subdirectory(yomori/RdpNative)
  set(MAS_RDP_HEADERS "${CMAKE_CURRENT_SOURCE_DIR}/yomori/RdpNative" "${VCPKG_INST}/include")
  set(MAS_CJSON_IMPORT "${VCPKG_INST}/lib/cjson.lib")
endif()

add_executable(auto-mas-local-rdp host.cpp)
target_compile_features(auto-mas-local-rdp PRIVATE cxx_std_17)
target_compile_definitions(auto-mas-local-rdp PRIVATE _WIN32_WINNT=0x0A00)
target_compile_options(auto-mas-local-rdp PRIVATE /utf-8)
target_include_directories(auto-mas-local-rdp PRIVATE
    ${MAS_RDP_HEADERS})
target_link_libraries(auto-mas-local-rdp PRIVATE ycn_rdp "${MAS_CJSON_IMPORT}"
    user32 gdi32 ole32 d3d11 dxgi dcomp)
