#ifndef METADATA_DPU_SEARCH_COMMON_H
#define METADATA_DPU_SEARCH_COMMON_H

#include <stdint.h>
#include "pruning_config.h"

#define VECTOR_DIMENSIONS 128U
#define MAX_CANDIDATES 10000U
#define MAX_K 5U

#define SEARCH_STATUS_OK 0U
#define SEARCH_STATUS_INVALID_CONFIG 1U

typedef struct {
    uint32_t candidate_count;
    uint32_t k;
} search_config_t;

typedef struct {
    uint32_t result_count;
    uint32_t status;
    uint32_t positions[MAX_K];  /* Indices into the host-packed candidate array. */
    float distances[MAX_K];
#if PRUNE_COUNTERS
    uint32_t pruned_candidates;
    uint32_t dimensions_evaluated;
#endif
} search_output_t;

#endif

