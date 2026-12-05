set(CMAKE_C_FLAGS "-w -O2 -S -ffp-contract=off -DNR_TASKLETS=${NR_TASKLETS}")

file(GLOB_RECURSE SRCS *.c)

add_executable(SIFT_METADATA_SEARCH_device ${SRCS})
