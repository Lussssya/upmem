#include <defs.h>
#include <float.h>
#include <mram.h>
#include <stdint.h>

#define VECTOR_DIMENSIONS 128U
#define MAX_CANDIDATES 2U
#define VECTOR_BYTES (VECTOR_DIMENSIONS * sizeof(float))
#define QUERY_OFFSET 0U
#define CANDIDATES_OFFSET VECTOR_BYTES
#define IDS_OFFSET (CANDIDATES_OFFSET + MAX_CANDIDATES * VECTOR_BYTES)

typedef struct {
    uint32_t id;
    uint32_t distance_bits;
} search_output_t;

__host uint32_t candidate_count;
__host search_output_t search_output;

__dma_aligned float query_buffer[VECTOR_DIMENSIONS];
__dma_aligned float candidate_buffer[VECTOR_DIMENSIONS];
__dma_aligned uint32_t id_buffer[MAX_CANDIDATES];

_Static_assert(VECTOR_BYTES == 512U, "SIFT vector must occupy 512 bytes");
_Static_assert(sizeof(id_buffer) == 8U, "ID buffer must be one DMA word");
_Static_assert(sizeof(search_output_t) == 8U, "output must be eight bytes");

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
    uint32_t best_id = UINT32_MAX;

    search_output.id = UINT32_MAX;
    search_output.distance_bits = float_bits(FLT_MAX);

    if (candidate_count == 0U || candidate_count > MAX_CANDIDATES) {
        return 0;
    }

    mram_read(
        (__mram_ptr void const *)(mram_base + QUERY_OFFSET),
        query_buffer,
        VECTOR_BYTES);
    mram_read(
        (__mram_ptr void const *)(mram_base + IDS_OFFSET),
        id_buffer,
        sizeof(id_buffer));

    for (uint32_t candidate = 0; candidate < candidate_count; ++candidate) {
        mram_read(
            (__mram_ptr void const *)(
                mram_base + CANDIDATES_OFFSET + candidate * VECTOR_BYTES),
            candidate_buffer,
            VECTOR_BYTES);

        float distance = 0.0F;
        for (uint32_t dimension = 0; dimension < VECTOR_DIMENSIONS; ++dimension) {
            float difference = query_buffer[dimension] - candidate_buffer[dimension];
            distance += difference * difference;
        }

        uint32_t original_id = id_buffer[candidate];
        if (distance < best_distance ||
            (distance == best_distance && original_id < best_id)) {
            best_distance = distance;
            best_id = original_id;
        }
    }

    search_output.id = best_id;
    search_output.distance_bits = float_bits(best_distance);
    return 0;
}
