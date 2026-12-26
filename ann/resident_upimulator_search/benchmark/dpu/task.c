#include <defs.h>
#include <float.h>
#include <mram.h>
#include <stdint.h>

#define DIMENSIONS 128U
#define VECTOR_BYTES (DIMENSIONS * sizeof(float))
#define MAX_RECORDS 10000U
#define BLOCK 128U
#define MAX_K 5U

enum { DATE = 1U, SIZE = 2U, ALL_TAGS = 4U, ANY_TAGS = 8U };

__host struct {
    uint32_t k, enabled;
    uint32_t min_day, max_day, min_size, max_size, all_tags, any_tags;
    float query[DIMENSIONS];
} resident_query;

__host uint32_t resident_partition_count;

__host struct {
    uint32_t count, status;
    uint32_t positions[MAX_K];
    float distances[MAX_K];
    uint32_t examined, eligible;
    uint32_t day_bytes, size_bytes, tag_bytes, vector_bytes;
} resident_result;

__dma_aligned uint32_t days[BLOCK], sizes[BLOCK], tags[BLOCK];
__dma_aligned float vector[DIMENSIONS];

_Static_assert(sizeof(resident_query) == 544U, "query ABI");
_Static_assert(sizeof(resident_result) == 72U, "result ABI");
_Static_assert(((MAX_RECORDS + 1U) & ~1U) * 12U + MAX_RECORDS * VECTOR_BYTES
               <= 8U * 1024U * 1024U, "database exceeds the MRAM budget");

static int is_better(float distance, uint32_t candidate, uint32_t rank) {
    return distance < resident_result.distances[rank] ||
           (distance == resident_result.distances[rank] &&
            candidate < resident_result.positions[rank]);
}

static void insert_neighbor(float distance, uint32_t candidate, uint32_t k) {
    uint32_t rank = 0;
    while (rank < k && !is_better(distance, candidate, rank)) {
        ++rank;
    }
    if (rank == k) {
        return;
    }
    for (uint32_t current = k - 1U; current > rank; --current) {
        resident_result.distances[current] = resident_result.distances[current - 1U];
        resident_result.positions[current] = resident_result.positions[current - 1U];
    }
    resident_result.distances[rank] = distance;
    resident_result.positions[rank] = candidate;
}

int main(void) {
    const uint32_t count = resident_partition_count;
    const uint32_t k = resident_query.k;
    const uint32_t enabled = resident_query.enabled;
    resident_result.count = 0;
    resident_result.status = 0;
    resident_result.examined = 0;
    resident_result.eligible = 0;
    resident_result.day_bytes = 0;
    resident_result.size_bytes = 0;
    resident_result.tag_bytes = 0;
    resident_result.vector_bytes = 0;
    // Individual word stores preserve the sentinel on this simulator.
    volatile uint32_t *positions = resident_result.positions;
    for (uint32_t rank = 0; rank < MAX_K; ++rank) {
        positions[rank] = UINT32_MAX;
        resident_result.distances[rank] = FLT_MAX;
    }
    if (count > MAX_RECORDS || k == 0 || k > MAX_K ||
        (enabled & ~15U) != 0) {
        resident_result.status = 1;
        return 0;
    }

    const uint32_t column_bytes = ((count + 1U) & ~1U) * sizeof(uint32_t);
    __mram_ptr const uint8_t *base = (__mram_ptr const uint8_t *)DPU_MRAM_HEAP_POINTER;
    __mram_ptr const uint8_t *vectors = base + 3U * column_bytes;

    for (uint32_t start = 0; start < count; start += BLOCK) {
        uint32_t remaining = count - start;
        uint32_t length = remaining < BLOCK ? remaining : BLOCK;
        uint32_t bytes = ((length + 1U) & ~1U) * sizeof(uint32_t);
        __mram_ptr const uint8_t *column = base + start * sizeof(uint32_t);
        if (enabled & DATE) {
            mram_read(column, days, bytes);
            resident_result.day_bytes += bytes;
        }
        if (enabled & SIZE) {
            mram_read(column + column_bytes, sizes, bytes);
            resident_result.size_bytes += bytes;
        }
        if (enabled & (ALL_TAGS | ANY_TAGS)) {
            mram_read(column + 2U * column_bytes, tags, bytes);
            resident_result.tag_bytes += bytes;
        }
        resident_result.examined += length;
        for (uint32_t offset = 0; offset < length; ++offset) {
            if ((enabled & DATE) &&
                (days[offset] < resident_query.min_day || days[offset] > resident_query.max_day)) {
                continue;
            }
            if ((enabled & SIZE) &&
                (sizes[offset] < resident_query.min_size || sizes[offset] > resident_query.max_size)) {
                continue;
            }
            if ((enabled & ALL_TAGS) &&
                (tags[offset] & resident_query.all_tags) != resident_query.all_tags) {
                continue;
            }
            if ((enabled & ANY_TAGS) && !(tags[offset] & resident_query.any_tags)) {
                continue;
            }
            uint32_t candidate = start + offset;
            mram_read(vectors + candidate * VECTOR_BYTES, vector, VECTOR_BYTES);
            ++resident_result.eligible;

            float distance = 0.0f;
            for (uint32_t d = 0; d < DIMENSIONS; ++d) {
                float difference = resident_query.query[d] - vector[d];
                distance += difference * difference;
            }
            insert_neighbor(distance, candidate, k);
        }
    }
    uint32_t eligible = resident_result.eligible;
    resident_result.count = eligible < k ? eligible : k;
    resident_result.vector_bytes = eligible * VECTOR_BYTES;
    return 0;
}
