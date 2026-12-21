cmake_minimum_required(VERSION 3.22)
project(ccbuffet LANGUAGES C CXX)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_VISIBILITY_INLINES_HIDDEN ON)
set(CMAKE_POSITION_INDEPENDENT_CODE ON)

add_library(ort SHARED IMPORTED)
set_target_properties(ort PROPERTIES IMPORTED_LOCATION
    "${DEPS}/ort/jni/${ANDROID_ABI}/libonnxruntime.so")
add_library(python SHARED IMPORTED)
set_target_properties(python PROPERTIES IMPORTED_LOCATION
    "${DEPS}/jniLibs/${ANDROID_ABI}/libpython3.13.so")
add_library(ft SHARED IMPORTED)
set_target_properties(ft PROPERTIES IMPORTED_LOCATION "${DEPS}/opt/lib/libfreetype.so")

add_library(hb STATIC "${HB}/src/harfbuzz.cc")
target_compile_definitions(hb PRIVATE HB_NO_MT=1 HB_NO_SUBSET=1 HB_NO_DEPRECATED=1
    HB_NO_GRAPHITE2=1 HB_NO_AAT=1 HB_NO_CFF=1 HB_NO_DRAW=1 HB_NO_STYLE=1)
target_include_directories(hb PUBLIC "${HB}/src")

add_library(ccruntime MODULE runtime.cpp)
set_target_properties(ccruntime PROPERTIES PREFIX "")
target_include_directories(ccruntime PRIVATE "${DEPS}/include/python3.13"
    "${DEPS}/pybind11/include" "${DEPS}/ort/headers" "${DEPS}/opt/include")
target_compile_options(ccruntime PRIVATE -Wall -Wextra)
target_link_libraries(ccruntime PRIVATE hb ft python ort)
target_link_options(ccruntime PRIVATE -Wl,--exclude-libs,ALL)
