#!/usr/bin/env bash
set -euo pipefail

root_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
bin_dir="${root_dir}/bin/sift_metadata_search"
dataset_dir="${SIFT_DATASET_DIR:-${HOME}/pim/upmem-tests/ann/datasets/siftsmall}"
query_id=42
minimum_date=2027-05-17
candidate_limit=2

usage() {
    printf 'Usage: %s [--query-id N] [--min-date YYYY-MM-DD] [--candidates 1|2]\n' "$0"
}

while (( $# > 0 )); do
    case "$1" in
        --query-id)
            query_id=${2:-}
            shift 2
            ;;
        --min-date)
            minimum_date=${2:-}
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

if [[ ! ${query_id} =~ ^[0-9]+$ ]]; then
    printf 'ERROR: query ID must be nonnegative\n' >&2
    exit 2
fi
if [[ ${candidate_limit} != 1 && ${candidate_limit} != 2 ]]; then
    printf 'ERROR: candidates must be 1 or 2\n' >&2
    exit 2
fi
for filename in siftsmall_base.fvecs siftsmall_query.fvecs; do
    if [[ ! -f "${dataset_dir}/${filename}" ]]; then
        printf 'ERROR: missing dataset file: %s\n' "${dataset_dir}/${filename}" >&2
        exit 1
    fi
done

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
actual_output="${bin_dir}/actual_output.bin"
stats_file="${bin_dir}/log.txt"
rm -f -- "${actual_output}" "${stats_file}"

printf 'Running cycle-level Go uPIMulator SIFT search\n'
printf 'query_id=%s min_date=%s minimum_day=%s candidates=%s\n' \
    "${query_id}" "${minimum_date}" "${minimum_day}" "${candidate_limit}"

go -C "${root_dir}" build -o build/uPIMulator ./src
python3 "${root_dir}/benchmark/build.py" \
    --benchmark SIFT_METADATA_SEARCH --num_dpus 1 --num_tasklets 1

export UPIMULATOR_SIFT_DIR="${dataset_dir}"
export UPIMULATOR_ACTUAL_OUTPUT="${actual_output}"
set +e
"${root_dir}/build/uPIMulator" \
    --root_dirpath "${root_dir}" \
    --bin_dirpath "${bin_dir}" \
    --benchmark SIFT_METADATA_SEARCH \
    --num_channels 1 \
    --num_ranks_per_channel 1 \
    --num_dpus_per_rank 1 \
    --num_tasklets 1 \
    --num_simulation_threads 2 \
    --data_prep_params "${query_id},${minimum_day},${candidate_limit}"
simulator_status=$?
set -e

decoder_status=1
if [[ -f ${actual_output} ]]; then
    set +e
    python3 "${root_dir}/decode_sift_metadata_search.py" \
        --actual-output "${actual_output}" \
        --dataset-dir "${dataset_dir}" \
        --query-id "${query_id}" \
        --minimum-day "${minimum_day}" \
        --candidate-limit "${candidate_limit}"
    decoder_status=$?
    set -e
else
    printf 'ERROR: actual DPU output was not captured\n' >&2
fi

if (( simulator_status != 0 )); then
    printf 'ERROR: uPIMulator exited with status %d.\n' "${simulator_status}" >&2
    if [[ ! -s ${stats_file} ]]; then
        printf 'Statistics unavailable: the simulator stopped before log.txt was finalized.\n' >&2
    fi
    exit "${simulator_status}"
fi
if (( decoder_status != 0 )); then
    printf 'ERROR: independent CPU/DPU correctness comparison failed.\n' >&2
    exit "${decoder_status}"
fi
[[ -s ${stats_file} ]] || { printf 'ERROR: simulator statistics were not produced\n' >&2; exit 1; }

logic_cycles=$(awk -F': ' '$1 == "Logic[0_0_0]_logic_cycle" { print $2; exit }' "${stats_file}")
instructions=$(awk -F': ' '$1 == "Logic[0_0_0]_num_instructions" { print $2; exit }' "${stats_file}")
if [[ -z ${logic_cycles} || -z ${instructions} ]]; then
    printf 'ERROR: required cycle/instruction statistics are missing\n' >&2
    exit 1
fi

printf '\nSimulator statistics (raw counters):\n'
grep -E '^(ThreadScheduler|Logic|CycleRule|MemoryController|MemoryScheduler|RowBuffer)\[0_0_0\]_' "${stats_file}" || true
printf '\nSUMMARY: backend=Go-uPIMulator-cycle-level query_id=%s candidates=%s k=1 logic_cycles=%s instructions=%s\n' \
    "${query_id}" "${candidate_limit}" "${logic_cycles}" "${instructions}"
printf 'Raw statistics: %s\n' "${stats_file}"
