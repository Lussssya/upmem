#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
simulator_root=${1:-/home/vboxuser/pim/upimulator/golang/uPIMulator}

"${source_dir}/install.sh" "${simulator_root}"

cd "${simulator_root}"
./run_float_diagnostic.sh 0
./run_sift_metadata_search.sh \
    --query-id 42 --min-date 2027-05-17 --candidates 1
./run_sift_metadata_search.sh \
    --query-id 42 --min-date 2027-05-17 --candidates 2

printf 'All cycle-level float and ANN regression tests passed.\n'
