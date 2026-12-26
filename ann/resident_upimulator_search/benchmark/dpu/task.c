#include <defs.h>
#include <float.h>
#include <mram.h>
#include <stdint.h>

#if NR_TASKLETS > 1
#include <barrier.h>
#endif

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

typedef struct {
    uint32_t count, status;
    uint32_t positions[MAX_K];
    float distances[MAX_K];
    uint32_t examined, eligible;
    uint32_t day_bytes, size_bytes, tag_bytes, vector_bytes;
#if RESIDENT_METADATA_EARLY_STOP
    uint32_t metadata_column_reads_skipped, metadata_blocks_terminated_early;
#endif
} result_t;

#if RESIDENT_TASKLET_DIAGNOSTICS && NR_TASKLETS > 1
typedef struct {
    uint32_t assigned, examined, eligible, distances;
    uint32_t day_bytes, size_bytes, tag_bytes, vector_bytes;
} tasklet_stats_t;

__host struct {
    result_t result;
    tasklet_stats_t stats[NR_TASKLETS];
} resident_result;
#define FINAL_RESULT resident_result.result
#else
__host result_t resident_result;
#define FINAL_RESULT resident_result
#endif

#if RESIDENT_REUSE_BUFFER || RESIDENT_PARTIAL_BUFFER
typedef union {
    uint32_t metadata[BLOCK];
    float vector[DIMENSIONS];
} dma_scratch_t;

static uint32_t eligibility_maps[NR_TASKLETS][BLOCK / 32U];

_Static_assert(sizeof(dma_scratch_t) == 512U, "scratch DMA buffer must occupy 512 bytes");
_Static_assert(sizeof(eligibility_maps[0]) == 16U, "eligibility map must occupy 128 bits");
#endif

#if RESIDENT_REUSE_BUFFER
__dma_aligned dma_scratch_t scratch_buffers[NR_TASKLETS];
#elif RESIDENT_PARTIAL_BUFFER
typedef struct {
    dma_scratch_t day_or_vector;
    uint32_t sizes[BLOCK], tags[BLOCK];
} partial_buffers_t;

__dma_aligned partial_buffers_t partial_buffers[NR_TASKLETS];
_Static_assert(sizeof(partial_buffers_t) == 1536U && sizeof(partial_buffers_t) % 8U == 0,
               "partial mode requires three aligned DMA buffers");
#elif NR_TASKLETS > 1
typedef struct {
    uint32_t days[BLOCK], sizes[BLOCK], tags[BLOCK];
    float vector[DIMENSIONS];
} dma_buffers_t;

__dma_aligned dma_buffers_t buffers[NR_TASKLETS];
_Static_assert(sizeof(dma_buffers_t) == 2048U && sizeof(dma_buffers_t) % 8U == 0,
               "private DMA buffers must preserve alignment");
#else
__dma_aligned uint32_t days[BLOCK], sizes[BLOCK], tags[BLOCK];
__dma_aligned float vector[DIMENSIONS];
#endif

#if NR_TASKLETS > 1
static result_t local_results[NR_TASKLETS];
BARRIER_INIT(resident_done, NR_TASKLETS);

#define RESULT_ARG result_t *result,
#define RESULT_PASS result,
#define RESULT (*result)
#else
#define RESULT_ARG
#define RESULT_PASS
#define RESULT FINAL_RESULT
#endif

_Static_assert(sizeof(resident_query) == 544U, "query ABI");
#if RESIDENT_METADATA_EARLY_STOP
_Static_assert(RESIDENT_REUSE_BUFFER, "early stop requires full buffer reuse");
_Static_assert(sizeof(result_t) == 80U, "early-stop result ABI");
#else
_Static_assert(sizeof(result_t) == 72U, "result ABI");
#endif
_Static_assert(NR_TASKLETS == 1 || NR_TASKLETS == 2 || NR_TASKLETS == 4 ||
               NR_TASKLETS == 8 || NR_TASKLETS == 16, "unsupported tasklet count");
_Static_assert(((MAX_RECORDS + 1U) & ~1U) * 12U + MAX_RECORDS * VECTOR_BYTES
               <= 8U * 1024U * 1024U, "database exceeds the MRAM budget");

static int is_better(RESULT_ARG float distance, uint32_t candidate, uint32_t rank) {
    return distance < RESULT.distances[rank] ||
           (distance == RESULT.distances[rank] &&
            candidate < RESULT.positions[rank]);
}

static void insert_neighbor(RESULT_ARG float distance, uint32_t candidate, uint32_t k) {
    uint32_t rank = 0;
    while (rank < k && !is_better(RESULT_PASS distance, candidate, rank)) {
        ++rank;
    }
    if (rank == k) {
        return;
    }
    for (uint32_t current = k - 1U; current > rank; --current) {
        RESULT.distances[current] = RESULT.distances[current - 1U];
        RESULT.positions[current] = RESULT.positions[current - 1U];
    }
    RESULT.distances[rank] = distance;
    RESULT.positions[rank] = candidate;
}

#if RESIDENT_METADATA_EARLY_STOP
static inline int bitmap_empty(const uint32_t *eligibility) {
    return !(eligibility[0] | eligibility[1] | eligibility[2] | eligibility[3]);
}
#endif

#if RESIDENT_REUSE_BUFFER
static void clear_ineligible_range(uint32_t *eligibility, const uint32_t *values,
                                   uint32_t length, uint32_t minimum, uint32_t maximum) {
    for (uint32_t i = 0; i < length; ++i) {
        uint32_t value = values[i];
        if (value < minimum || value > maximum) {
            eligibility[i / 32U] &= ~(1U << (i % 32U));
        }
    }
}
#endif

int main(void) {
    const uint32_t count = resident_partition_count;
    const uint32_t k = resident_query.k;
    const uint32_t enabled = resident_query.enabled;
#if NR_TASKLETS > 1
    const uint32_t tid = me();
    result_t *result = &local_results[tid];
#endif
#if (RESIDENT_REUSE_BUFFER || RESIDENT_PARTIAL_BUFFER) && NR_TASKLETS == 1
    const uint32_t tid = 0;
#endif
#if RESIDENT_REUSE_BUFFER || RESIDENT_PARTIAL_BUFFER
    uint32_t *eligibility = eligibility_maps[tid];
#endif
#if RESIDENT_REUSE_BUFFER
    dma_scratch_t *scratch = &scratch_buffers[tid];
    float *vector = scratch->vector;
#elif RESIDENT_PARTIAL_BUFFER
    partial_buffers_t *dma = &partial_buffers[tid];
    uint32_t *days = dma->day_or_vector.metadata;
    uint32_t *sizes = dma->sizes;
    uint32_t *tags = dma->tags;
    float *vector = dma->day_or_vector.vector;
#elif NR_TASKLETS > 1
    dma_buffers_t *dma = &buffers[tid];
    uint32_t *days = dma->days;
    uint32_t *sizes = dma->sizes;
    uint32_t *tags = dma->tags;
    float *vector = dma->vector;
#endif
    RESULT.count = 0;
    RESULT.status = 0;
    RESULT.examined = 0;
    RESULT.eligible = 0;
    RESULT.day_bytes = 0;
    RESULT.size_bytes = 0;
    RESULT.tag_bytes = 0;
    RESULT.vector_bytes = 0;
#if RESIDENT_METADATA_EARLY_STOP
    RESULT.metadata_column_reads_skipped = 0;
    RESULT.metadata_blocks_terminated_early = 0;
#endif
    // Individual word stores preserve the sentinel on this simulator.
    volatile uint32_t *positions = RESULT.positions;
    for (uint32_t rank = 0; rank < MAX_K; ++rank) {
        positions[rank] = UINT32_MAX;
        RESULT.distances[rank] = FLT_MAX;
    }
    if (count > MAX_RECORDS || k == 0 || k > MAX_K ||
        (enabled & ~15U) != 0) {
#if NR_TASKLETS > 1
        if (tid == 0) {
            FINAL_RESULT = RESULT;
            FINAL_RESULT.status = 1;
        }
#else
        RESULT.status = 1;
#endif
        return 0;
    }

    const uint32_t column_bytes = ((count + 1U) & ~1U) * sizeof(uint32_t);
    __mram_ptr const uint8_t *base = (__mram_ptr const uint8_t *)DPU_MRAM_HEAP_POINTER;
    __mram_ptr const uint8_t *vectors = base + 3U * column_bytes;

#if NR_TASKLETS > 1
    // Partition 8-byte pairs so every tasklet starts at an aligned record.
    // The one odd tail (if present) belongs to the final nonempty range.
    const uint32_t pairs = (count + 1U) / 2U;
    const uint32_t width = pairs / NR_TASKLETS;
    const uint32_t extra = pairs % NR_TASKLETS;
    uint32_t first = 2U * (tid * width + (tid < extra ? tid : extra));
    uint32_t end = first + 2U * (width + (tid < extra));
    first = first < count ? first : count;
    end = end < count ? end : count;
#else
    const uint32_t first = 0;
    const uint32_t end = count;
#endif

    for (uint32_t start = first; start < end; start += BLOCK) {
        uint32_t remaining = end - start;
        uint32_t length = remaining < BLOCK ? remaining : BLOCK;
        uint32_t bytes = ((length + 1U) & ~1U) * sizeof(uint32_t);
        __mram_ptr const uint8_t *column = base + start * sizeof(uint32_t);
#if RESIDENT_REUSE_BUFFER
#if RESIDENT_METADATA_EARLY_STOP
        // The first enabled predicate considers the whole block.
        RESULT.examined += length;
#endif
        for (uint32_t word = 0; word < BLOCK / 32U; ++word) {
            int32_t valid_bits = (int32_t)length - (int32_t)(word * 32U);
            eligibility[word] = valid_bits >= 32 ? UINT32_MAX
                              : valid_bits > 0 ? (1U << valid_bits) - 1U : 0U;
        }
        if (enabled & DATE) {
            mram_read(column, scratch->metadata, bytes);
            RESULT.day_bytes += bytes;
            clear_ineligible_range(eligibility, scratch->metadata, length,
                                   resident_query.min_day, resident_query.max_day);
#if RESIDENT_METADATA_EARLY_STOP
            if (bitmap_empty(eligibility)) {
                RESULT.metadata_column_reads_skipped += !!(enabled & SIZE) + !!(enabled & (ALL_TAGS | ANY_TAGS));
                ++RESULT.metadata_blocks_terminated_early;
                continue;
            }
#endif
        }
        if (enabled & SIZE) {
            mram_read(column + column_bytes, scratch->metadata, bytes);
            RESULT.size_bytes += bytes;
            clear_ineligible_range(eligibility, scratch->metadata, length,
                                   resident_query.min_size, resident_query.max_size);
#if RESIDENT_METADATA_EARLY_STOP
            if (bitmap_empty(eligibility)) {
                RESULT.metadata_column_reads_skipped += !!(enabled & (ALL_TAGS | ANY_TAGS));
                ++RESULT.metadata_blocks_terminated_early;
                continue;
            }
#endif
        }
        if (enabled & (ALL_TAGS | ANY_TAGS)) {
            mram_read(column + 2U * column_bytes, scratch->metadata, bytes);
            RESULT.tag_bytes += bytes;
            uint32_t all = resident_query.all_tags;
            uint32_t any = resident_query.any_tags;
            for (uint32_t i = 0; i < length; ++i) {
                uint32_t value = scratch->metadata[i];
                if (((enabled & ALL_TAGS) && (value & all) != all) ||
                    ((enabled & ANY_TAGS) && !(value & any))) {
                    eligibility[i / 32U] &= ~(1U << (i % 32U));
                }
            }
#if RESIDENT_METADATA_EARLY_STOP
            if (bitmap_empty(eligibility)) {
                ++RESULT.metadata_blocks_terminated_early;
                continue;
            }
#endif
        }
#else
        if (enabled & DATE) {
            mram_read(column, days, bytes);
            RESULT.day_bytes += bytes;
        }
        if (enabled & SIZE) {
            mram_read(column + column_bytes, sizes, bytes);
            RESULT.size_bytes += bytes;
        }
        if (enabled & (ALL_TAGS | ANY_TAGS)) {
            mram_read(column + 2U * column_bytes, tags, bytes);
            RESULT.tag_bytes += bytes;
        }
#endif
#if RESIDENT_PARTIAL_BUFFER
        // Complete the metadata scan before any vector can overwrite days.
        for (uint32_t word = 0; word < BLOCK / 32U; ++word) {
            eligibility[word] = 0;
        }
#endif
#if !RESIDENT_METADATA_EARLY_STOP
        RESULT.examined += length;
#endif
#if !RESIDENT_REUSE_BUFFER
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
#if RESIDENT_PARTIAL_BUFFER
            eligibility[offset / 32U] |= 1U << (offset % 32U);
        }
#endif
#endif
#if RESIDENT_REUSE_BUFFER || RESIDENT_PARTIAL_BUFFER
        for (uint32_t offset = 0; offset < length; ++offset) {
            if (!(eligibility[offset / 32U] & (1U << (offset % 32U)))) {
                continue;
            }
#endif
            uint32_t candidate = start + offset;
            mram_read(vectors + candidate * VECTOR_BYTES, vector, VECTOR_BYTES);
            ++RESULT.eligible;

            float distance = 0.0f;
            for (uint32_t d = 0; d < DIMENSIONS; ++d) {
                float difference = resident_query.query[d] - vector[d];
                distance += difference * difference;
            }
            insert_neighbor(RESULT_PASS distance, candidate, k);
        }
    }
    uint32_t eligible = RESULT.eligible;
    RESULT.count = eligible < k ? eligible : k;
    RESULT.vector_bytes = eligible * VECTOR_BYTES;
#if NR_TASKLETS > 1
#if RESIDENT_TASKLET_DIAGNOSTICS
    resident_result.stats[tid] = (tasklet_stats_t){
        end - first, RESULT.examined, eligible, eligible, RESULT.day_bytes,
        RESULT.size_bytes, RESULT.tag_bytes, RESULT.vector_bytes,
    };
#endif
    barrier_wait(&resident_done);
    if (tid == 0) {
        result_t *result = &FINAL_RESULT;
        *result = local_results[0];
        for (uint32_t tasklet = 1; tasklet < NR_TASKLETS; ++tasklet) {
            const result_t *local = &local_results[tasklet];
            result->examined += local->examined;
            result->eligible += local->eligible;
            result->day_bytes += local->day_bytes;
            result->size_bytes += local->size_bytes;
            result->tag_bytes += local->tag_bytes;
            result->vector_bytes += local->vector_bytes;
#if RESIDENT_METADATA_EARLY_STOP
            result->metadata_column_reads_skipped += local->metadata_column_reads_skipped;
            result->metadata_blocks_terminated_early += local->metadata_blocks_terminated_early;
#endif
            for (uint32_t rank = 0; rank < local->count; ++rank) {
                insert_neighbor(result, local->distances[rank], local->positions[rank], k);
            }
        }
        result->count = result->eligible < k ? result->eligible : k;
    }
#endif
    return 0;
}
