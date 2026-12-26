set(CMAKE_C_FLAGS "-w -O2 -S -ffp-contract=off -DNR_TASKLETS=${NR_TASKLETS}")
add_executable(SIFT_RESIDENT_SEARCH_device task.c)
