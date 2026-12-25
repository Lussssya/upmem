#include "pruning_config.h"
#include <defs.h>
#include <float.h>
#include <mram.h>
#include <stdint.h>

#define VECTOR_DIMENSIONS 128U
#define MAX_CANDIDATES 2U
#define VECTOR_BYTES (VECTOR_DIMENSIONS * sizeof(float))
#define QUERY_OFFSET 0U
#define CANDIDATES_OFFSET VECTOR_BYTES

typedef struct {
    uint32_t position;
    uint32_t distance_bits;
#if PRUNE_COUNTERS
    uint32_t pruned_candidates;
    uint32_t dimensions_evaluated;
#endif
} search_output_t;

__host uint32_t candidate_count;
__host search_output_t search_output;

__dma_aligned float query_buffer[VECTOR_DIMENSIONS];
__dma_aligned float candidate_buffer[VECTOR_DIMENSIONS];

_Static_assert(VECTOR_BYTES == 512U, "SIFT vector must occupy 512 bytes");
_Static_assert(sizeof(search_output_t) == 8U + 8U * PRUNE_COUNTERS, "output must be eight bytes");

static uint32_t float_bits(float value)
{
    union {
        float floating;
        uint32_t bits;
    } converter;

    converter.floating = value;
    return converter.bits;
}

int main(void)
{
    uint32_t mram_base = (uint32_t)DPU_MRAM_HEAP_POINTER;
    float best_distance = FLT_MAX;
    uint32_t best_position = UINT32_MAX;

#if PRUNE_COUNTERS
    search_output.pruned_candidates = 0;
    search_output.dimensions_evaluated = 0;
#endif
    search_output.position = UINT32_MAX;
    search_output.distance_bits = float_bits(FLT_MAX);

    if (candidate_count == 0U || candidate_count > MAX_CANDIDATES) {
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
                (best_position != UINT32_MAX && distance > best_distance)) {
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

        // Host packing is ascending by original ID.
        if (distance < best_distance ||
            (distance == best_distance && candidate < best_position)) {
            best_distance = distance;
            best_position = candidate;
        }
    }

    search_output.position = best_position;
    search_output.distance_bits = float_bits(best_distance);
    return 0;
}
