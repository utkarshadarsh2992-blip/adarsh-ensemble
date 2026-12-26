cmake_minimum_required(VERSION 3.22.1)
project(adarsh_open_models LANGUAGES C CXX)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Official llama.cpp v1.1.0, commit 171527522610996f5f0acf12334e185156ca8f44.
# The archive hash is checked by FetchContent before any source is configured.
include(FetchContent)
set(BUILD_SHARED_LIBS ON CACHE BOOL "" FORCE)
set(LLAMA_BUILD_COMMON OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_SERVER OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_TOOLS OFF CACHE BOOL "" FORCE)
set(LLAMA_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(LLAMA_OPENSSL OFF CACHE BOOL "" FORCE)
set(LLAMA_CURL OFF CACHE BOOL "" FORCE)
set(GGML_NATIVE OFF CACHE BOOL "" FORCE)
set(GGML_OPENMP OFF CACHE BOOL "" FORCE)
set(GGML_LLAMAFILE OFF CACHE BOOL "" FORCE)
set(GGML_BACKEND_DL OFF CACHE BOOL "" FORCE)
# CPU_ALL_VARIANTS requires BACKEND_DL and is not portable for the phone APK.
# Keep the minimum arm64-v8a/x86_64 baseline; runtime dispatch is not assumed.
set(GGML_CPU_ALL_VARIANTS OFF CACHE BOOL "" FORCE)

FetchContent_Declare(
    llama_cpp
    URL https://github.com/ggml-org/llama.cpp/archive/refs/tags/v1.1.0.tar.gz
    URL_HASH SHA256=370603b8d973f4c02cd68ff2b815859c0f71878a57075cf2758015ceb7fc7990
)
FetchContent_MakeAvailable(llama_cpp)

add_library(adarsh_open_models SHARED open_models_jni.cpp)
target_include_directories(adarsh_open_models PRIVATE
    ${llama_cpp_SOURCE_DIR}/include
    ${llama_cpp_SOURCE_DIR}/ggml/include
    ${llama_cpp_SOURCE_DIR}/vendor
)
target_compile_definitions(adarsh_open_models PRIVATE
    GGML_NATIVE=0
    GGML_OPENMP=0
    GGML_LLAMAFILE=0
)
target_link_libraries(adarsh_open_models PRIVATE llama log android)
set_target_properties(adarsh_open_models PROPERTIES
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN YES
)
