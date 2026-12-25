#include "search_common.h"

#include <defs.h>
#include <float.h>
#include <mram.h>
#include <stdint.h>

#define VECTOR_BYTES (VECTOR_DIMENSIONS * sizeof(float))

__mram_noinit float mram_query[VECTOR_DIMENSIONS];
__mram_noinit float mram_candidates[MAX_CANDIDATES][VECTOR_DIMENSIONS];

__host search_config_t search_config;
__host search_output_t search_output;

__dma_aligned float query_buffer[VECTOR_DIMENSIONS];
__dma_aligned float candidate_buffer[VECTOR_DIMENSIONS];

_Static_assert(VECTOR_BYTES == 512U, "SIFT vector transfer must be 512 bytes");
_Static_assert(sizeof(search_config_t) == 8U, "configuration must be DMA aligned");
_Static_assert(sizeof(search_output_t) == 48U + 8U * PRUNE_COUNTERS, "output must be DMA aligned");

// Packing is ascending by original ID, so position ties preserve original-ID ties.
static int is_better(float distance, uint32_t candidate_position, uint32_t position) {
    return distance < search_output.distances[position] ||
           (distance == search_output.distances[position] &&
            candidate_position < search_output.positions[position]);
}

static void insert_neighbor(float distance, uint32_t candidate_position, uint32_t k) {
    uint32_t position = 0;
    while (position < k && !is_better(distance, candidate_position, position)) {
        ++position;
    }
    if (position == k) {
        return;
    }

    for (uint32_t current = k - 1U; current > position; --current) {
        search_output.distances[current] = search_output.distances[current - 1U];
        search_output.positions[current] = search_output.positions[current - 1U];
    }
    search_output.distances[position] = distance;
    search_output.positions[position] = candidate_position;
}

int main(void) {
#if PRUNE_COUNTERS
    search_output.pruned_candidates = 0;
    search_output.dimensions_evaluated = 0;
#endif
    search_output.result_count = 0U;
    search_output.status = SEARCH_STATUS_OK;
    for (uint32_t rank = 0; rank < MAX_K; ++rank) {
        search_output.positions[rank] = UINT32_MAX;
        search_output.distances[rank] = FLT_MAX;
    }

    if (search_config.candidate_count > MAX_CANDIDATES ||
        search_config.k == 0U || search_config.k > MAX_K) {
        search_output.status = SEARCH_STATUS_INVALID_CONFIG;
        return 0;
    }

    const uint32_t result_count =
        search_config.candidate_count < search_config.k
            ? search_config.candidate_count
            : search_config.k;
    search_output.result_count = result_count;
    if (result_count == 0U) {
        return 0;
    }

    mram_read(&mram_query[0], query_buffer, VECTOR_BYTES);

    for (uint32_t candidate = 0; candidate < search_config.candidate_count;
         ++candidate) {
        mram_read(&mram_candidates[candidate][0], candidate_buffer, VECTOR_BYTES);

#if PRUNE_INTERVAL == 0
        float distance = 0.0F;
        for (uint32_t dimension = 0; dimension < VECTOR_DIMENSIONS; ++dimension) {
            const float difference =
                query_buffer[dimension] - candidate_buffer[dimension];
            distance += difference * difference;
        }
#if PRUNE_COUNTERS
        search_output.dimensions_evaluated += VECTOR_DIMENSIONS;
#endif
#else
        float distance = 0.0F;
        int pruned = 0;
        for (uint32_t block = 0; block < VECTOR_DIMENSIONS; block += PRUNE_INTERVAL) {
            for (uint32_t dimension = block; dimension < block + PRUNE_INTERVAL; ++dimension) {
                const float difference = query_buffer[dimension] - candidate_buffer[dimension];
                distance += difference * difference;
            }
#if PRUNE_COUNTERS
            search_output.dimensions_evaluated += PRUNE_INTERVAL;
#endif
            // No remaining work after the last block; equality must never prune.
            if (block + PRUNE_INTERVAL < VECTOR_DIMENSIONS &&
                (search_output.positions[search_config.k - 1U] != UINT32_MAX &&
                 distance > search_output.distances[search_config.k - 1U])) {
                pruned = 1;
                break;
            }
        }
        if (pruned) {
#if PRUNE_COUNTERS
            ++search_output.pruned_candidates;
#endif
            continue;  // A partial distance must never enter top-K.
        }
#endif

        insert_neighbor(distance, candidate, result_count);
    }
    return 0;
}

