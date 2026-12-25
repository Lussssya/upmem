#!/usr/bin/env bash
set -euo pipefail

root_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
bin_dir="${root_dir}/bin/sift_metadata_search"
dataset_dir="${SIFT_DATASET_DIR:-${HOME}/pim/upmem-tests/ann/datasets/siftsmall}"
metadata_file="${root_dir}/sift_upload_dates.csv"
query_id=42
minimum_date=2027-05-17
candidate_limit=2
k=1
prune_interval=0
prune_counters=0

usage() {
    printf 'Usage: %s [--query-id N] [--min-date YYYY-MM-DD] [--candidates 1..10000] [--k 1..5] [--prune-interval 0|1|4|8|16|32] [--prune-counters 0|1]\n' "$0"
}

while (( $# > 0 )); do
    case "$1" in
        --prune-interval)
            prune_interval=${2:-}
            shift 2
            ;;
        --prune-counters)
            prune_counters=${2:-}
            shift 2
            ;;
        --query-id)
            query_id=${2:-}
            shift 2
            ;;
        --min-date)
            minimum_date=${2:-}
            shift 2
            ;;
        --k)
            k=${2:-}
            shift 2
            ;;
        --candidates)
            candidate_limit=${2:-}
            shift 2
            ;;
        --help|-h)
            usage
            exit 0
            ;;
        *)
            printf 'ERROR: unknown argument: %s\n' "$1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ ! ${prune_interval} =~ ^(0|1|4|8|16|32)$ || ! ${prune_counters} =~ ^(0|1)$ ]]; then
    printf 'ERROR: invalid pruning interval or counter flag\n' >&2
    exit 2
fi
export ANN_PRUNE_INTERVAL="${prune_interval}" ANN_PRUNE_COUNTERS="${prune_counters}"

if [[ ! ${query_id} =~ ^[0-9]+$ ]]; then
    printf 'ERROR: query ID must be nonnegative\n' >&2
    exit 2
fi
if [[ ! ${candidate_limit} =~ ^([1-9][0-9]{0,3}|10000)$ ]]; then
    printf 'ERROR: candidates must be in 1..10000\n' >&2
    exit 2
fi
if [[ ! ${k} =~ ^[1-5]$ ]]; then
    printf 'ERROR: K must be in 1..5\n' >&2
    exit 2
fi
for filename in siftsmall_base.fvecs siftsmall_query.fvecs; do
    if [[ ! -f "${dataset_dir}/${filename}" ]]; then
        printf 'ERROR: missing dataset file: %s\n' "${dataset_dir}/${filename}" >&2
        exit 1
    fi
done

[[ -f ${metadata_file} ]] || { printf 'ERROR: metadata missing; rerun install.sh\n' >&2; exit 1; }

start_seconds=$(date -u -d '2000-01-01' +%s)
if ! minimum_seconds=$(date -u -d "${minimum_date}" +%s); then
    printf 'ERROR: invalid minimum date: %s\n' "${minimum_date}" >&2
    exit 2
fi
if (( minimum_seconds < start_seconds )); then
    printf 'ERROR: minimum date must not precede 2000-01-01\n' >&2
    exit 2
fi
minimum_day=$(( (minimum_seconds - start_seconds) / 86400 ))

if ! command -v go >/dev/null && [[ -x "${HOME}/.local/go/bin/go" ]]; then
    export PATH="${HOME}/.local/go/bin:${PATH}"
fi
if ! command -v dpu-upmem-dpurte-clang >/dev/null; then
    sdk_env="${UPMEM_SDK_DIR:-${HOME}/pim/upmem-sdk}/upmem_env.sh"
    [[ -f ${sdk_env} ]] || { printf 'ERROR: UPMEM SDK environment was not found\n' >&2; exit 1; }
    source "${sdk_env}" simulator >/dev/null
fi

mkdir -p "${bin_dir}" "${root_dir}/build"
mkdir -p "${root_dir}/results/sift_metadata_search"
run_dir=$(mktemp -d "${root_dir}/results/sift_metadata_search/$(date -u +%Y%m%dT%H%M%SZ)-q${query_id}-c${candidate_limit}-XXXXXX")
host_timings="${run_dir}/host_timings.json"
measure="${root_dir}/measure_sift_command.py"
printf 'Run artifacts: %s\n' "${run_dir}"
actual_output="${bin_dir}/actual_output.bin"
stats_file="${bin_dir}/log.txt"
# The simulator loads input streams by filename, including those left by older runs.
rm -f -- "${actual_output}" "${stats_file}" "${bin_dir}/input_candidate_count_0_0.bin"

printf 'Running cycle-level Go uPIMulator SIFT search\n'
printf 'query_id=%s min_date=%s minimum_day=%s candidates=%s k=%s\n' \
    "${query_id}" "${minimum_date}" "${minimum_day}" "${candidate_limit}" "${k}"

python3 "${measure}" --output "${host_timings}" --phase go_build -- \
    go -C "${root_dir}" build -o build/uPIMulator ./src
python3 "${measure}" --output "${host_timings}" --phase dpu_build -- \
    python3 "${root_dir}/benchmark/build.py" \
    --benchmark SIFT_METADATA_SEARCH --num_dpus 1 --num_tasklets 1

export UPIMULATOR_SIFT_DIR="${dataset_dir}"
export UPIMULATOR_METADATA_CSV="${metadata_file}"
export UPIMULATOR_ACTUAL_OUTPUT="${actual_output}"
set +e
python3 "${measure}" --output "${host_timings}" --phase simulator_process -- \
"${root_dir}/build/uPIMulator" \
    --root_dirpath "${root_dir}" \
    --bin_dirpath "${bin_dir}" \
    --benchmark SIFT_METADATA_SEARCH \
    --num_channels 1 \
    --num_ranks_per_channel 1 \
    --num_dpus_per_rank 1 \
    --num_tasklets 1 \
    --num_simulation_threads 2 \
    --data_prep_params "${query_id},${minimum_day},${candidate_limit},${k}" \
    >"${run_dir}/simulator_stdout.log" 2>&1
simulator_status=$?
set -e
cat "${run_dir}/simulator_stdout.log"

decoder_status=1
if [[ -f ${actual_output} ]]; then
    set +e
    python3 "${measure}" --output "${host_timings}" --phase python_verification -- \
    python3 "${root_dir}/decode_sift_metadata_search.py" \
        --prune-interval "${prune_interval}" --prune-counters "${prune_counters}" \
        --result-json "${run_dir}/verification.json" \
        --actual-output "${actual_output}" \
        --dataset-dir "${dataset_dir}" \
        --metadata-file "${metadata_file}" \
        --query-id "${query_id}" \
        --minimum-day "${minimum_day}" \
        --candidate-limit "${candidate_limit}" --k "${k}" >"${run_dir}/verification_stdout.log" 2>&1
    decoder_status=$?
    set -e
    cat "${run_dir}/verification_stdout.log"
else
    printf 'ERROR: actual DPU output was not captured\n' >&2
fi

set +e
python3 "${root_dir}/report_sift_statistics.py" \
    --root "${root_dir}" --bin-dir "${bin_dir}" --run-dir "${run_dir}" \
    --metadata-file "${metadata_file}" \
    --simulator-status "${simulator_status}" --decoder-status "${decoder_status}"
report_status=$?
set -e
if (( simulator_status != 0 )); then
    printf 'ERROR: uPIMulator exited with status %d.\n' "${simulator_status}" >&2
    exit "${simulator_status}"
fi
if (( decoder_status != 0 )); then
    printf 'ERROR: independent CPU/DPU correctness comparison failed.\n' >&2
    exit "${decoder_status}"
fi
exit "${report_status}"
