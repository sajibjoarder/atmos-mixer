cmake_minimum_required(VERSION 3.25)
project(atmos_out LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")   # runs on PCs without the Visual C++ runtime
add_compile_options(/W4 /permissive- /utf-8 /EHsc)
add_compile_definitions(NOMINMAX WIN32_LEAN_AND_MEAN UNICODE _UNICODE)

add_executable(atmos-out src/main.cpp src/device_info.cpp src/spatial_player.cpp src/wav_reader.cpp)
target_link_libraries(atmos-out PRIVATE ole32 avrt windowsapp)

enable_testing()
add_executable(unit-tests tests/unit_tests.cpp)
target_include_directories(unit-tests PRIVATE src)
target_link_libraries(unit-tests PRIVATE ole32)
add_test(NAME unit-tests COMMAND unit-tests)
