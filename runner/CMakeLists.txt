# accrun: the Geant4 program behind Accelotl.
#   cmake -S runner -B runner/build -DGeant4_DIR=<geant4 prefix>/lib/cmake/Geant4 && cmake --build runner/build -j
# (or simply: ./acc build)
#
# Geant4's CMake config requires EVERY dependency Geant4 was built with (Qt for its GUI, Xerces-C for
# GDML, ...) even for programs that use none of them. accrun needs only the core libraries, so:
#  - all of them present (cluster, a full workstation install): the usual find_package(Geant4);
#  - some missing (e.g. a container with Geant4 but without Qt/Xerces-C): the core Geant4 libraries
#    are linked directly, located next to geant4-config. accrun is then built without GDML export.
cmake_minimum_required(VERSION 3.16)
project(accrun LANGUAGES CXX)

if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if(NOT Geant4_DIR)
  find_program(_g4config geant4-config)
  if(_g4config)
    get_filename_component(_g4prefix "${_g4config}/../.." ABSOLUTE)
    set(Geant4_DIR "${_g4prefix}/lib/cmake/Geant4" CACHE PATH "Geant4 CMake config")
  endif()
endif()
if(NOT EXISTS "${Geant4_DIR}/Geant4Config.cmake")
  message(FATAL_ERROR "Geant4 not found: pass -DGeant4_DIR=<geant4 prefix>/lib/cmake/Geant4 or put geant4-config on PATH")
endif()
get_filename_component(G4_PREFIX "${Geant4_DIR}/../../.." ABSOLUTE)

# which of Geant4's optional dependencies does its config demand, and are they here?
file(READ "${Geant4_DIR}/Geant4Config.cmake" _g4cfg)
set(_use_config ON)
set(ACCRUN_GDML OFF)
if(_g4cfg MATCHES "set\\(Geant4_qt_FOUND ON\\)")
  find_package(Qt6Core QUIET CONFIG)
  if(NOT Qt6Core_FOUND)
    set(_use_config OFF)
    list(APPEND _missing "Qt6")
  endif()
endif()
if(_g4cfg MATCHES "set\\(Geant4_gdml_FOUND ON\\)")
  find_package(XercesC 3.2.4 QUIET)
  if(XercesC_FOUND)
    set(ACCRUN_GDML ON)
  else()
    set(_use_config OFF)
    list(APPEND _missing "Xerces-C")
  endif()
endif()

add_executable(accrun accrun.cc src/Package.cc src/Detector.cc src/Sensitive.cc src/Actions.cc src/Checks.cc src/Fields.cc src/Trigger.cc)
target_include_directories(accrun PRIVATE ${PROJECT_SOURCE_DIR}/include)
target_compile_options(accrun PRIVATE -Wall -Wextra)

if(_use_config)
  find_package(Geant4 REQUIRED)
  include(${Geant4_USE_FILE})
  target_link_libraries(accrun ${Geant4_LIBRARIES})
else()
  string(REPLACE ";" ", " _missing_txt "${_missing}")
  message(WARNING "Geant4 was built with ${_missing_txt}, which is not installed here: linking the core Geant4 "
                  "libraries directly from ${G4_PREFIX}/lib (accrun needs no GUI; GDML export is "
                  "${ACCRUN_GDML}).")
  set(ACCRUN_GDML OFF)
  target_include_directories(accrun PRIVATE ${G4_PREFIX}/include/Geant4)
  target_compile_options(accrun PRIVATE -pthread -ftls-model=initial-exec)
  foreach(_lib G4analysis G4physicslists G4run G4event G4tracking G4parmodels G4processes_hadronic G4processes_core
               G4digits_hits G4track G4particles G4geometry G4materials G4graphics_reps G4intercoms G4global
               G4clhep G4zlib G4ptl)
    find_library(_path_${_lib} ${_lib} PATHS ${G4_PREFIX}/lib ${G4_PREFIX}/lib64 NO_DEFAULT_PATH)
    if(_path_${_lib})       # e.g. G4processes was split into _core/_hadronic in 11.3; take what exists
      target_link_libraries(accrun ${_path_${_lib}})
    endif()
  endforeach()
  find_package(Threads REQUIRED)
  target_link_libraries(accrun Threads::Threads)
endif()
if(ACCRUN_GDML)
  target_compile_definitions(accrun PRIVATE ACCRUN_GDML)
endif()
message(STATUS "accrun: Geant4 from ${G4_PREFIX}, GDML export ${ACCRUN_GDML}")
