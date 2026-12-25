cmake_minimum_required(VERSION 3.21)
project(RdpWrapper LANGUAGES CXX)

if(NOT MSVC OR NOT CMAKE_CXX_COMPILER_ARCHITECTURE_ID STREQUAL "x64")
    message(FATAL_ERROR "The RDP Wrapper candidate requires MSVC targeting x64")
endif()

add_library(rdpwrap SHARED
    dllmain.cpp
    IniFile.cpp
    RDPWrap.cpp
    stdafx.cpp
    Export.def
)
target_compile_definitions(rdpwrap PRIVATE UNICODE _UNICODE)
# Keep the layout and static CRT used by the upstream Release|x64 project.
# Windows SDK headers are included with default packing in stdafx.h.
target_compile_options(rdpwrap PRIVATE /Zp1 /source-charset:.1251)
set_property(TARGET rdpwrap PROPERTY MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
target_link_libraries(rdpwrap PRIVATE user32)
