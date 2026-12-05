#!/usr/bin/env bash
set -euo pipefail

root_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
verbose=${1:-0}
bin_dir="${root_dir}/bin/float_diagnostic"

if ! [[ ${verbose} =~ ^[0-2]$ ]]; then
    printf 'Usage: %s [verbose-level: 0, 1, or 2]\n' "$0" >&2
    exit 2
fi
if ! command -v go >/dev/null && [[ -x "${HOME}/.local/go/bin/go" ]]; then
    export PATH="${HOME}/.local/go/bin:${PATH}"
fi
if ! command -v dpu-upmem-dpurte-clang >/dev/null; then
    source "${HOME}/pim/upmem-sdk/upmem_env.sh" simulator >/dev/null
fi

mkdir -p "${bin_dir}" "${root_dir}/build"
actual_output="${bin_dir}/actual_output.bin"
rm -f -- "${actual_output}" "${bin_dir}/log.txt"

go -C "${root_dir}" build -o build/uPIMulator ./src
python3 "${root_dir}/benchmark/build.py" \
    --benchmark FLOAT_DIAGNOSTIC --num_dpus 1 --num_tasklets 1

export UPIMULATOR_ACTUAL_OUTPUT="${actual_output}"
set +e
"${root_dir}/build/uPIMulator" \
    --root_dirpath "${root_dir}" \
    --bin_dirpath "${bin_dir}" \
    --benchmark FLOAT_DIAGNOSTIC \
    --num_channels 1 --num_ranks_per_channel 1 --num_dpus_per_rank 1 \
    --num_tasklets 1 --num_simulation_threads 1 --verbose "${verbose}"
simulator_status=$?
set -e

decoder_status=1
if [[ -f ${actual_output} ]]; then
    set +e
    python3 "${root_dir}/decode_float_diagnostic.py" "${actual_output}"
    decoder_status=$?
    set -e
fi
if (( simulator_status != 0 )); then
    exit "${simulator_status}"
fi
exit "${decoder_status}"
