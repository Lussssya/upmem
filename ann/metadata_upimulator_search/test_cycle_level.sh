#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
simulator_root=${1:-/home/vboxuser/pim/upimulator/golang/uPIMulator}

python3 "${source_dir}/../metadata/test_metadata.py"
python3 "${source_dir}/test_statistics.py"

"${source_dir}/install.sh" "${simulator_root}"

if ! command -v go >/dev/null; then
    export PATH="${HOME}/.local/go/bin:${PATH}"
fi
go -C "${simulator_root}" test ./src/assembler/prim -run '^TestSiftPacked' -count=1

# Retain direct coverage of the installed ALU fix as well as the DPU diagnostic.
go -C "${simulator_root}" test ./src/simulator/dpu/logic -run '^TestXor$' -count=1

run_ann_case() {
    local output result_json
    output=$(./run_sift_metadata_search.sh "$@")
    echo "${output}"
    result_json=$(sed -n 's/^Statistics JSON: //p' <<<"${output}")
    python3 "${source_dir}/test_statistics.py" --result "${result_json}"
}

cd "${simulator_root}"
./run_float_diagnostic.sh 0
run_ann_case \
    --query-id 42 --min-date 2027-05-17 --candidates 1
run_ann_case \
    --query-id 42 --min-date 2027-05-17 --candidates 2

python3 "${source_dir}/test_ties.py" "${simulator_root}"

printf 'All cycle-level float and ANN regression tests passed.\n'
