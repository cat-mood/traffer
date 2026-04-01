cmake_minimum_required(VERSION 3.15 FATAL_ERROR)
project(traffer LANGUAGES CXX C)

# Valhalla build options: only what trace_attributes + data tools need
set(ENABLE_DATA_TOOLS ON CACHE BOOL "Enable Valhalla data tools (mjolnir)" FORCE)
set(ENABLE_PYTHON_BINDINGS ON CACHE BOOL "Enable Python bindings" FORCE)
set(ENABLE_TOOLS ON CACHE BOOL "Enable Valhalla CLI tools" FORCE)

set(ENABLE_SERVICES OFF CACHE BOOL "Disable prime_server HTTP workers" FORCE)
set(ENABLE_TESTS OFF CACHE BOOL "Disable test targets" FORCE)
set(ENABLE_NODE_BINDINGS OFF CACHE BOOL "Disable Node.js bindings" FORCE)
set(ENABLE_SINGLE_FILES_WERROR OFF CACHE BOOL "Disable strict per-file warnings" FORCE)

add_subdirectory(valhalla)
