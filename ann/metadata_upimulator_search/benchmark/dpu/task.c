#include "pruning_config.h"
#include <defs.h>
#include <float.h>
#include <mram.h>
#include <stdint.h>

#define VECTOR_DIMENSIONS 128U
#define MAX_CANDIDATES 10000U
#define MAX_K 5U
#define VECTOR_BYTES (VECTOR_DIMENSIONS * sizeof(float))
#define QUERY_OFFSET 0U
#define CANDIDATES_OFFSET VECTOR_BYTES

typedef struct {
    uint32_t result_count;
    uint32_t status;
    uint32_t positions[MAX_K];
    float distances[MAX_K];
#if PRUNE_COUNTERS
    uint32_t pruned_candidates;
    uint32_t dimensions_evaluated;
#endif
} search_output_t;

__host struct {
    uint32_t candidate_count;
    uint32_t k;
} search_config;
__host search_output_t search_output;

__dma_aligned float query_buffer[VECTOR_DIMENSIONS];
__dma_aligned float candidate_buffer[VECTOR_DIMENSIONS];

_Static_assert(VECTOR_BYTES == 512U, "SIFT vector must occupy 512 bytes");
_Static_assert(sizeof(search_config) == 8U, "configuration layout changed");
_Static_assert(sizeof(search_output_t) == 48U + 8U * PRUNE_COUNTERS, "output layout changed");

// Same sorted insertion as the SDK kernel.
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

int main(void)
{
    uint32_t mram_base = (uint32_t)DPU_MRAM_HEAP_POINTER;
    const uint32_t candidate_count = search_config.candidate_count;
    const uint32_t k = search_config.k;

#if PRUNE_COUNTERS
    search_output.pruned_candidates = 0;
    search_output.dimensions_evaluated = 0;
#endif
    search_output.result_count = 0U;
    search_output.status = 0U;
    // Use individual word stores for position sentinels. The simulator's
    // doubleword store with an immediate does not fill both words with -1.
    volatile uint32_t *positions = search_output.positions;
    for (uint32_t rank = 0; rank < MAX_K; ++rank) {
        positions[rank] = UINT32_MAX;
        search_output.distances[rank] = FLT_MAX;
    }
    if (candidate_count > MAX_CANDIDATES || k == 0U || k > MAX_K) {
        search_output.status = 1U;
        return 0;
    }
    const uint32_t result_count = candidate_count < k ? candidate_count : k;
    search_output.result_count = result_count;
    if (result_count == 0U) {
        return 0;
    }

    mram_read(
        (__mram_ptr void const *)(mram_base + QUERY_OFFSET),
        query_buffer,
        VECTOR_BYTES);

    for (uint32_t candidate = 0; candidate < candidate_count; ++candidate) {
        mram_read(
            (__mram_ptr void const *)(
                mram_base + CANDIDATES_OFFSET + candidate * VECTOR_BYTES),
            candidate_buffer,
            VECTOR_BYTES);

#if PRUNE_INTERVAL == 0
        float distance = 0.0F;
        for (uint32_t dimension = 0; dimension < VECTOR_DIMENSIONS; ++dimension) {
            float difference = query_buffer[dimension] - candidate_buffer[dimension];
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
                float difference = query_buffer[dimension] - candidate_buffer[dimension];
                distance += difference * difference;
            }
#if PRUNE_COUNTERS
            search_output.dimensions_evaluated += PRUNE_INTERVAL;
#endif
            // No remaining work after the last block; equality must never prune.
            if (block + PRUNE_INTERVAL < VECTOR_DIMENSIONS &&
                search_output.positions[k - 1U] != UINT32_MAX &&
                distance > search_output.distances[k - 1U]) {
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
