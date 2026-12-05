set(CMAKE_C_FLAGS "-w -O2 -S -ffp-contract=off -DNR_TASKLETS=${NR_TASKLETS}")

file(GLOB_RECURSE SRCS *.c)

add_executable(FLOAT_DIAGNOSTIC_device ${SRCS})
