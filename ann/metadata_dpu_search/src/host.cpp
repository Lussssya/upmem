#include "metadata.hpp"
#include "statistics.hpp"
#include "search_common.h"
#include "vecs_io.hpp"

extern "C" {
#include <dpu.h>
}

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#ifndef DPU_BINARY
#define DPU_BINARY "build/dpu_search"
#endif

#ifndef UPLOAD_METADATA_CSV
#define UPLOAD_METADATA_CSV "../metadata/upload_dates.csv"
#endif

namespace {

constexpr const char* simulator_profile = "backend=simulator";
constexpr float distance_absolute_tolerance = 1.0e-3F;
constexpr float distance_relative_tolerance = 1.0e-6F;

static_assert(sizeof(search_config_t) == 8U);
static_assert(sizeof(search_output_t) == 48U);

struct Options {
    std::filesystem::path dataset_dir{"../datasets/siftsmall"};
    std::filesystem::path stats_file{std::filesystem::path(DPU_BINARY).parent_path() / "functional_statistics.csv"};
    std::string minimum_date{"2027-05-01"};
    std::size_t query_id{0};
    std::uint32_t k{MAX_K};
    bool self_test{false};
};

struct Neighbor {
    std::uint32_t id{};
    float distance{};
};

struct DpuRun {
    search_output_t output{};
    std::size_t host_to_dpu_bytes{};
    std::size_t dpu_to_host_bytes{};
};

class DpuSet {
public:
    DpuSet() = default;
    DpuSet(const DpuSet&) = delete;
    DpuSet& operator=(const DpuSet&) = delete;

    ~DpuSet() {
        if (allocated_) {
            dpu_free(set_);
        }
    }

    void allocate() {
        check(dpu_alloc(1U, simulator_profile, &set_), "allocate one simulated DPU");
        allocated_ = true;
    }

    void release() {
        if (allocated_) {
            const dpu_error_t error = dpu_free(set_);
            allocated_ = false;
            check(error, "free DPU set");
        }
    }

    [[nodiscard]] struct dpu_set_t get() const {
        return set_;
    }

    static void check(dpu_error_t error, const std::string& operation) {
        if (error != DPU_OK) {
            throw std::runtime_error(operation + ": " + dpu_error_to_string(error));
        }
    }

private:
    struct dpu_set_t set_{};
    bool allocated_{false};
};

std::size_t parse_nonnegative(const std::string& value, const std::string& option) {
    if (value.empty() || value.front() == '-') {
        throw std::runtime_error(option + " requires a nonnegative integer");
    }
    std::size_t consumed = 0;
    unsigned long long parsed = 0;
    try {
        parsed = std::stoull(value, &consumed, 10);
    } catch (const std::exception&) {
        throw std::runtime_error(option + " requires a nonnegative integer");
    }
    if (consumed != value.size() || parsed > std::numeric_limits<std::size_t>::max()) {
        throw std::runtime_error(option + " requires a nonnegative integer");
    }
    return static_cast<std::size_t>(parsed);
}

void print_usage(const char* program) {
    std::cout << "Usage: " << program
              << " [--dataset-dir PATH] [--min-date YYYY-MM-DD]"
                 " [--query-id N] [--k 1..5] [--stats-file PATH] [--self-test]\n";
}

Options parse_options(int argc, char** argv) {
    Options options;
    for (int index = 1; index < argc; ++index) {
        const std::string argument = argv[index];
        if (argument == "--help" || argument == "-h") {
            print_usage(argv[0]);
            std::exit(EXIT_SUCCESS);
        }
        if (argument == "--self-test") {
            options.self_test = true;
            continue;
        }
        if (index + 1 >= argc) {
            throw std::runtime_error("missing value for option: " + argument);
        }
        const std::string value = argv[++index];
        if (argument == "--dataset-dir") {
            options.dataset_dir = value;
        } else if (argument == "--stats-file") {
            options.stats_file = value;
        } else if (argument == "--min-date") {
            options.minimum_date = value;
        } else if (argument == "--query-id") {
            options.query_id = parse_nonnegative(value, argument);
        } else if (argument == "--k") {
            const auto parsed = parse_nonnegative(value, argument);
            if (parsed == 0 || parsed > MAX_K) {
                throw std::runtime_error("--k must be between 1 and 5");
            }
            options.k = static_cast<std::uint32_t>(parsed);
        } else {
            throw std::runtime_error("unknown option: " + argument);
        }
    }
    return options;
}

float squared_l2(const float* query, const float* candidate, std::size_t dimensions) {
    float distance = 0.0F;
    for (std::size_t dimension = 0; dimension < dimensions; ++dimension) {
        const float difference = query[dimension] - candidate[dimension];
        distance += difference * difference;
    }
    return distance;
}

std::vector<Neighbor> cpu_exact_search(
    const float* query,
    const FilteredCandidates& candidates,
    std::uint32_t k) {
    std::vector<Neighbor> neighbors;
    neighbors.reserve(candidates.size());
    for (std::size_t candidate = 0; candidate < candidates.size(); ++candidate) {
        neighbors.push_back(
            {static_cast<std::uint32_t>(candidates.original_ids[candidate]),
             squared_l2(query,
                        candidates.vectors.data() + candidate * candidates.dimensions,
                        candidates.dimensions)});
    }
    std::sort(neighbors.begin(), neighbors.end(), [](const Neighbor& left,
                                                     const Neighbor& right) {
        return left.distance < right.distance ||
               (left.distance == right.distance && left.id < right.id);
    });
    if (neighbors.size() > k) {
        neighbors.resize(k);
    }
    return neighbors;
}

void copy_to_dpu(struct dpu_set_t set,
                 const char* symbol,
                 const void* source,
                 std::size_t bytes) {
    struct dpu_set_t dpu;
    DPU_FOREACH(set, dpu) {
        DpuSet::check(dpu_copy_to(dpu, symbol, 0, source, bytes),
                      std::string("copy to ") + symbol);
    }
}

DpuRun run_dpu(const float* query,
               const FilteredCandidates& candidates,
               std::uint32_t k, Statistics& statistics) {
    auto stage_start = MeasurementClock::now();
    if (candidates.size() > MAX_CANDIDATES ||
        candidates.size() > std::numeric_limits<std::uint32_t>::max()) {
        throw std::runtime_error("filtered candidate count exceeds DPU capacity");
    }

    DpuSet dpu_set;
    dpu_set.allocate();
    auto set = dpu_set.get();

    std::uint32_t allocated_dpus = 0;
    DpuSet::check(dpu_get_nr_dpus(set, &allocated_dpus), "query DPU count");
    if (allocated_dpus != 1U) {
        throw std::runtime_error("SDK did not allocate exactly one DPU");
    }
    DpuSet::check(dpu_load(set, DPU_BINARY, nullptr), "load DPU binary");

    statistics.elapsed("dpu_allocation_and_load", stage_start, "dpu_alloc, count check, dpu_load");
    stage_start = MeasurementClock::now();
    const search_config_t config{
        static_cast<std::uint32_t>(candidates.size()), k};
    copy_to_dpu(set, "search_config", &config, sizeof(config));
    copy_to_dpu(set, "mram_query", query, VECTOR_DIMENSIONS * sizeof(float));

    const std::size_t candidate_bytes = candidates.vectors.size() * sizeof(float);
    if (!candidates.original_ids.empty()) {
        copy_to_dpu(set, "mram_candidates", candidates.vectors.data(), candidate_bytes);
    }

    statistics.elapsed("host_to_dpu_transfer", stage_start, "configuration and query/candidate dpu_copy_to calls; IDs stay on host");
    stage_start = MeasurementClock::now();
    DpuSet::check(dpu_launch(set, DPU_SYNCHRONOUS), "launch DPU kernel");

    statistics.elapsed("dpu_launch_execution", stage_start, "synchronous dpu_launch in SDK functional simulator");
    stage_start = MeasurementClock::now();
    search_output_t output{};
    struct dpu_set_t dpu;
    DPU_FOREACH(set, dpu) {
        DpuSet::check(dpu_copy_from(dpu, "search_output", 0, &output, sizeof(output)),
                      "copy search output from DPU");
    }
    statistics.elapsed("dpu_to_host_transfer", stage_start, "dpu_copy_from search_output");
    stage_start = MeasurementClock::now();
    dpu_set.release();
    statistics.elapsed("dpu_release", stage_start, "dpu_free");

    return {output,
            sizeof(config) + VECTOR_DIMENSIONS * sizeof(float) + candidate_bytes,
            sizeof(output)};
}

bool distances_close(float dpu_distance, float cpu_distance) {
    const float tolerance = distance_absolute_tolerance +
                            distance_relative_tolerance * std::abs(cpu_distance);
    return std::abs(dpu_distance - cpu_distance) <= tolerance;
}

// The metadata loader and filter preserve ascending original-ID order.
// Consequently, (distance, packed position) has the same tie order as
// (distance, original ID). Validate every position before accessing the map.
std::vector<Neighbor> map_dpu_results(const search_output_t& output,
                                    const FilteredCandidates& candidates) {
    if (output.status != SEARCH_STATUS_OK) {
        throw std::runtime_error("DPU reported status " + std::to_string(output.status));
    }
    if (output.result_count > MAX_K || output.result_count > candidates.size()) {
        throw std::runtime_error("DPU returned an invalid result count");
    }
    std::vector<Neighbor> neighbors;
    neighbors.reserve(output.result_count);
    for (std::uint32_t rank = 0; rank < output.result_count; ++rank) {
        const auto position = output.positions[rank];
        if (position >= candidates.size()) {
            throw std::runtime_error("DPU returned an out-of-range packed position");
        }
        neighbors.push_back({static_cast<std::uint32_t>(candidates.original_ids[position]),
                             output.distances[rank]});
    }
    return neighbors;
}

bool compare_results(const std::vector<Neighbor>& dpu,
                     const std::vector<Neighbor>& cpu,
                     std::string& error) {
    if (dpu.size() != cpu.size()) {
        error = "result-count mismatch";
        return false;
    }
    for (std::size_t rank = 0; rank < cpu.size(); ++rank) {
        if (dpu[rank].id != cpu[rank].id) {
            error = "neighbor ID/ranking mismatch at rank " + std::to_string(rank);
            return false;
        }
        if (!distances_close(dpu[rank].distance, cpu[rank].distance)) {
            error = "distance mismatch at rank " + std::to_string(rank);
            return false;
        }
    }
    return true;
}

void print_positions(const search_output_t& output) {
    std::cout << "DPU packed positions:\n";
    if (output.result_count == 0U) std::cout << "  (none)\n";
    for (std::uint32_t rank = 0; rank < output.result_count; ++rank) {
        std::cout << "  rank " << rank + 1U << ": position=" << output.positions[rank]
                  << ", squared_l2=" << output.distances[rank] << '\n';
    }
}

void print_neighbors(const char* label,
                     const std::vector<Neighbor>& neighbors) {
    std::cout << label << '\n';
    if (neighbors.empty()) {
        std::cout << "  (none)\n";
        return;
    }
    for (std::size_t rank = 0; rank < neighbors.size(); ++rank) {
        std::cout << "  rank " << rank + 1U << ": id=" << neighbors[rank].id
                  << ", squared_l2=" << neighbors[rank].distance << '\n';
    }
}

int run_self_tests() {
    std::vector<float> query(VECTOR_DIMENSIONS, 0.0F);
    FilteredCandidates candidates;
    candidates.dimensions = VECTOR_DIMENSIONS;
    candidates.original_ids = {7, 29, 73, 901};
    candidates.vectors.assign(candidates.size() * VECTOR_DIMENSIONS, 0.0F);
    auto check = [&](std::uint32_t k, const std::vector<std::uint32_t>& expected) {
        Statistics statistics;
        const auto output = run_dpu(query.data(), candidates, k, statistics).output;
        const auto mapped = map_dpu_results(output, candidates);
        const auto cpu = cpu_exact_search(query.data(), candidates, k);
        std::string error;
        if (!compare_results(mapped, cpu, error) || output.result_count != expected.size()) {
            throw std::runtime_error("tie-test CPU/DPU mismatch: " + error);
        }
        for (std::size_t rank = 0; rank < expected.size(); ++rank) {
            if (output.positions[rank] != expected[rank]) {
                throw std::runtime_error("tie-test packed-position ranking mismatch");
            }
        }
    };
    // Equal distances across the top-K boundary must retain smaller positions.
    check(3, {0, 1, 2});
    // Two equally near candidates beat position 0; ties still prefer position 1.
    candidates.vectors[0] = 2.0F;
    candidates.vectors[VECTOR_DIMENSIONS] = 1.0F;
    candidates.vectors[2U * VECTOR_DIMENSIONS] = -1.0F;
    candidates.vectors[3U * VECTOR_DIMENSIONS] = 3.0F;
    check(2, {1, 2});

    search_output_t invalid{};
    invalid.result_count = 1;
    for (const auto position : {static_cast<std::uint32_t>(candidates.size()), UINT32_MAX}) {
        invalid.positions[0] = position;
        bool rejected = false;
        try { (void)map_dpu_results(invalid, candidates); }
        catch (const std::runtime_error&) { rejected = true; }
        if (!rejected) throw std::runtime_error("out-of-range position was accepted");
    }
    invalid.result_count = MAX_K + 1U;
    bool rejected = false;
    try { (void)map_dpu_results(invalid, candidates); }
    catch (const std::runtime_error&) { rejected = true; }
    if (!rejected) throw std::runtime_error("out-of-range result count was accepted");
    std::cout << "Functional packed-position tie and bounds tests: PASS\n";
    return EXIT_SUCCESS;
}

int run(const Options& options) {
    Statistics statistics;
    HardwareCycles cycles;
    const auto total_start = MeasurementClock::now();
    const double cpu_start = process_cpu_ms();
    auto stage_start = MeasurementClock::now();
    const auto base =
        texmex::read_fvecs(options.dataset_dir / "siftsmall_base.fvecs");
    const auto queries =
        texmex::read_fvecs(options.dataset_dir / "siftsmall_query.fvecs");
    if (base.dimensions != VECTOR_DIMENSIONS ||
        queries.dimensions != VECTOR_DIMENSIONS) {
        throw std::runtime_error("this experiment requires 128-dimensional SIFT vectors");
    }
    if (base.rows > MAX_CANDIDATES) {
        throw std::runtime_error("base-vector count exceeds the one-DPU capacity");
    }
    if (options.query_id >= queries.rows) {
        throw std::runtime_error("query ID is out of range");
    }

    statistics.elapsed("dataset_loading", stage_start, "texmex::read_fvecs base and query files, shape/range checks");
    stage_start = MeasurementClock::now();
    const auto metadata = generate_upload_metadata(base.rows);
    statistics.elapsed("metadata_loading", stage_start, "generate_upload_metadata shared CSV read and validation");
    stage_start = MeasurementClock::now();
    const auto minimum_day = parse_date(options.minimum_date);
    auto candidates =
        filter_by_minimum_date(base, metadata, minimum_day);
    statistics.elapsed("metadata_filtering", stage_start, "parse_date and filter_by_minimum_date ID selection");
    stage_start = MeasurementClock::now();
    pack_candidate_vectors(base, candidates);
    statistics.elapsed("candidate_vector_packing", stage_start, "pack_candidate_vectors copies base rows into contiguous storage");
    const float* query = queries.row(options.query_id);
    stage_start = MeasurementClock::now();

    const auto cpu_results = cpu_exact_search(query, candidates, options.k);
    statistics.elapsed("cpu_exact_search", stage_start, "cpu_exact_search squared L2, sort, top-K truncation");
    const auto dpu_run = run_dpu(query, candidates, options.k, statistics);
    stage_start = MeasurementClock::now();

    const auto dpu_neighbors = map_dpu_results(dpu_run.output, candidates);
    statistics.elapsed("host_position_mapping", stage_start, "map_dpu_results validates result count and positions, then looks up host original IDs");
    stage_start = MeasurementClock::now();
    std::string comparison_error;
    const bool correct = compare_results(dpu_neighbors, cpu_results, comparison_error);
    statistics.elapsed("cpu_result_verification", stage_start, "compare_results status, count, IDs, order and tolerance");
    statistics.elapsed("total_execution", total_start, "run entry through verification and DPU release; excludes console/CSV and final container destruction");
    const double cpu_end = process_cpu_ms();
    if (cpu_start >= 0 && cpu_end >= cpu_start) {
        statistics.number("process_cpu_time", cpu_end - cpu_start, "ms CPU", "std::clock delta; current process, all threads, excludes child processes");
    } else {
        statistics.add("process_cpu_time", "N/A", "ms CPU", "std::clock unavailable");
    }
    const auto cpu_cycles = cycles.finish();
    statistics.add("host_cpu_cycles", cpu_cycles ? std::to_string(*cpu_cycles) : "N/A", "hardware cycles",
                   cpu_cycles ? "perf_event_open PERF_COUNT_HW_CPU_CYCLES; calling thread; user mode only" : cycles.reason);
    statistics.add("host_cpu_cycles_status", cpu_cycles ? "available" : cycles.reason, "", "perf_event_open probe; no wall-time estimate");
    statistics.add("backend", "UPMEM-SDK-functional-simulator", "", "backend=simulator; host wall times are not physical DPU timings");
    statistics.add("dataset", std::filesystem::absolute(options.dataset_dir).lexically_normal().string(), "", "--dataset-dir");
    statistics.add("metadata_mapping", UPLOAD_METADATA_CSV, "", "shared CSV; Python random.Random(42).shuffle");
    statistics.add("metadata_seed", "42", "", "ann/metadata/generate_upload_dates.py");
    statistics.add("filter_date", options.minimum_date, "", "inclusive upload_date >= minimum_date");
    statistics.add("compiler", __VERSION__, "", "C++ __VERSION__");
    statistics.number("base_vectors", static_cast<double>(base.rows), "vectors", "base fvecs row count");
    statistics.number("query_vectors", static_cast<double>(queries.rows), "vectors", "query fvecs row count");
    statistics.number("dimensions", VECTOR_DIMENSIONS, "float32 components", "validated fvecs dimensions");
    statistics.number("query_id", static_cast<double>(options.query_id), "", "--query-id");
    statistics.number("eligible_candidates", static_cast<double>(candidates.size()), "vectors", "filter_by_minimum_date");
    statistics.number("searched_candidates", static_cast<double>(candidates.size()), "vectors", "search_config.candidate_count");
    statistics.number("k", options.k, "", "--k");
    statistics.add("dpus", "1", "", "dpu_get_nr_dpus check");
    statistics.add("tasklets", "1", "", "Makefile NR_TASKLETS=1");
    statistics.number("config_bytes", sizeof(search_config_t), "bytes", "sizeof(search_config_t)");
    statistics.number("query_bytes", VECTOR_DIMENSIONS * sizeof(float), "bytes", "128 float32 values");
    statistics.number("candidate_vector_bytes", static_cast<double>(candidates.vectors.size() * sizeof(float)), "bytes", "packed candidate float count * sizeof(float)");
    statistics.number("original_id_bytes", 0, "bytes", "no original-ID MRAM region or transfer; mapping stays on host");
    statistics.number("host_original_id_mapping_bytes", static_cast<double>(candidates.original_ids.size() * sizeof(std::uint64_t)), "bytes", "host original_ids vector element storage; excludes container overhead");
    statistics.add("dpu_output_semantics", "packed candidate positions and distances", "", "search_output_t.positions; host maps positions to original IDs");
    statistics.number("host_to_dpu_bytes", static_cast<double>(dpu_run.host_to_dpu_bytes), "bytes", "configuration + query + candidate vectors; excludes program/runtime transfers");
    statistics.number("dpu_to_host_bytes", static_cast<double>(dpu_run.dpu_to_host_bytes), "bytes", "sizeof(search_output_t), including unused result slots");
    statistics.add("correctness", correct ? "PASS" : "FAIL", "", "compare_results independent CPU reference");

    std::cout << std::fixed << std::setprecision(4);
    std::cout << "Backend: UPMEM SDK functional simulator (backend=simulator)\n"
              << "Dataset: "
              << std::filesystem::absolute(options.dataset_dir).lexically_normal().string()
              << "\n"
              << "Base vectors: " << base.rows << " x " << base.dimensions << "\n"
              << "Query ID: " << options.query_id << "\n"
              << "K: " << options.k << "\n"
              << "Synthetic metadata: shared seed-42 upload-date permutation\n"
              << "Synthetic date range: " << format_date(0)
              << " through " << format_date(static_cast<std::uint32_t>(metadata.size() - 1U)) << "\n"
              << "Filter: upload_date >= " << options.minimum_date << "\n"
              << "Eligible candidates: " << candidates.size() << "\n"
              << "Host-to-DPU bytes: " << dpu_run.host_to_dpu_bytes << "\n"
              << "DPU-to-host bytes: " << dpu_run.dpu_to_host_bytes << "\n";
    print_positions(dpu_run.output);
    print_neighbors("DPU neighbors:", dpu_neighbors);
    print_neighbors("CPU reference neighbors:", cpu_results);
    std::cout << std::scientific << std::setprecision(3)
              << "Distance tolerance: abs <= " << distance_absolute_tolerance
              << " + " << distance_relative_tolerance << " * abs(reference)\n"
              << std::fixed << std::setprecision(4);
    statistics.report(options.stats_file);
    if (!correct) {
        std::cout << "Correctness: FAIL (" << comparison_error << ")\n";
        return EXIT_FAILURE;
    }
    std::cout << "Correctness: PASS\n";
    return EXIT_SUCCESS;
}

}  // namespace

int main(int argc, char** argv) {
    try {
        const auto options = parse_options(argc, argv);
        return options.self_test ? run_self_tests() : run(options);
    } catch (const std::exception& error) {
        std::cerr << "Error: " << error.what() << '\n';
        return EXIT_FAILURE;
    }
}

