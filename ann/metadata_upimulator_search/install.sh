#!/usr/bin/env bash
set -euo pipefail

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
simulator_root=${1:-}
if [[ -z ${simulator_root} ]]; then
    printf 'Usage: %s /path/to/uPIMulator/golang/uPIMulator\n' "$0" >&2
    exit 2
fi
simulator_root=$(cd -- "${simulator_root}" && pwd)
if [[ ! -f "${simulator_root}/go.mod" || ! -d "${simulator_root}/benchmark" ]]; then
    printf 'ERROR: not a Go uPIMulator root: %s\n' "${simulator_root}" >&2
    exit 1
fi

expected_revision=870d916334e9ff0b190f555f951a9ec3c4257781
simulator_git_root=$(git -C "${simulator_root}" rev-parse --show-toplevel)
actual_revision=$(git -C "${simulator_git_root}" rev-parse HEAD)
if [[ ${actual_revision} != "${expected_revision}" ]]; then
    printf 'ERROR: expected uPIMulator revision %s, found %s\n' \
        "${expected_revision}" "${actual_revision}" >&2
    exit 1
fi

xor_patch="${source_dir}/upimulator_patch/0001-fix-xor-alu.patch"
if git -C "${simulator_git_root}" apply --unidiff-zero --reverse --check "${xor_patch}" 2>/dev/null; then
    printf 'uPIMulator XOR fix is already applied.\n'
elif git -C "${simulator_git_root}" apply --unidiff-zero --check "${xor_patch}"; then
    git -C "${simulator_git_root}" apply --unidiff-zero "${xor_patch}"
    printf 'Applied the uPIMulator XOR fix and unit test.\n'
else
    printf 'ERROR: XOR patch does not apply cleanly; no simulator files were changed.\n' >&2
    exit 1
fi

# Install a byte-for-byte copy of the single shared metadata source.
cp "${source_dir}/../metadata/upload_dates.csv" "${simulator_root}/sift_upload_dates.csv"

benchmark_dir="${simulator_root}/benchmark/SIFT_METADATA_SEARCH"
mkdir -p "${benchmark_dir}/dpu"
cp "${source_dir}/benchmark/CMakeLists.txt" "${benchmark_dir}/CMakeLists.txt"
cp "${source_dir}/benchmark/dpu/CMakeLists.txt" "${benchmark_dir}/dpu/CMakeLists.txt"
cp "${source_dir}/../pruning_config.h" "${benchmark_dir}/dpu/pruning_config.h"
cp "${source_dir}/benchmark/dpu/task.c" "${benchmark_dir}/dpu/task.c"
cp "${source_dir}/host_test.go" "${simulator_root}/src/assembler/prim/sift_metadata_search_test.go"
cp "${source_dir}/host.go" "${simulator_root}/src/assembler/prim/sift_metadata_search.go"
cp "${source_dir}/run_sift_metadata_search.sh" "${simulator_root}/run_sift_metadata_search.sh"
cp "${source_dir}/decode_result.py" "${simulator_root}/decode_sift_metadata_search.py"
cp "${source_dir}/measure_command.py" "${simulator_root}/measure_sift_command.py"
cp "${source_dir}/report_statistics.py" "${simulator_root}/report_sift_statistics.py"
float_benchmark_dir="${simulator_root}/benchmark/FLOAT_DIAGNOSTIC"
mkdir -p "${float_benchmark_dir}/dpu"
cp "${source_dir}/float_diagnostic/benchmark/CMakeLists.txt" \
    "${float_benchmark_dir}/CMakeLists.txt"
cp "${source_dir}/float_diagnostic/benchmark/dpu/CMakeLists.txt" \
    "${float_benchmark_dir}/dpu/CMakeLists.txt"
cp "${source_dir}/float_diagnostic/benchmark/dpu/task.c" \
    "${float_benchmark_dir}/dpu/task.c"
cp "${source_dir}/float_diagnostic/host.go" \
    "${simulator_root}/src/assembler/prim/float_diagnostic.go"
cp "${source_dir}/float_diagnostic/run.sh" \
    "${simulator_root}/run_float_diagnostic.sh"
cp "${source_dir}/float_diagnostic/decode.py" \
    "${simulator_root}/decode_float_diagnostic.py"
chmod +x "${simulator_root}/run_sift_metadata_search.sh" \
    "${simulator_root}/decode_sift_metadata_search.py" \
    "${simulator_root}/run_float_diagnostic.sh" \
    "${simulator_root}/decode_float_diagnostic.py"

registry="${simulator_root}/src/assembler/assembler.go"
for entry in \
    'this.assemblables["SIFT_METADATA_SEARCH"] = new(prim.SiftMetadataSearch)' \
    'this.assemblables["FLOAT_DIAGNOSTIC"] = new(prim.FloatDiagnostic)'
do
    if ! grep -Fq "${entry}" "${registry}"; then
        temporary=$(mktemp)
        awk -v entry="${entry}" '
            !inserted && /this\.assemblables\["BS"\]/ {
                print "\t" entry
                inserted = 1
            }
            { print }
            END { if (!inserted) exit 1 }
        ' "${registry}" >"${temporary}"
        mv "${temporary}" "${registry}"
    fi
done

if command -v gofmt >/dev/null; then
    gofmt -w "${registry}" \
        "${simulator_root}/src/assembler/prim/sift_metadata_search.go" \
        "${simulator_root}/src/assembler/prim/float_diagnostic.go"
fi

printf 'Installed SIFT_METADATA_SEARCH into %s\n' "${simulator_root}"
