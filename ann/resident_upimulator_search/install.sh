#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
sim=$(cd -- "${1:-$HOME/pim/upimulator/golang/uPIMulator}" && pwd)
go_dir=${GO_BIN_DIR:-$HOME/.local/go/bin}
grep -q 'module uPIMulator' "$sim/go.mod"
revision=870d916334e9ff0b190f555f951a9ec3c4257781
if [[ $(git -C "$sim" rev-parse HEAD) != "$revision" ]]; then
    printf 'Expected Go uPIMulator revision %s.\n' "$revision" >&2
    exit 1
fi

apply_patch_once() {
    local patch_file=$1
    if patch -d "$sim" -p1 --fuzz=0 --dry-run --silent -R -f < "$patch_file" >/dev/null 2>&1; then
        return
    fi
    if ! patch -d "$sim" -p1 --fuzz=0 --dry-run --silent -N -f < "$patch_file"; then
        printf 'Patch does not apply cleanly: %s\n' "$patch_file" >&2
        exit 1
    fi
    patch -d "$sim" -p1 --fuzz=0 --silent -N -f < "$patch_file"
}

xor_patch="$here/../metadata_upimulator_search/upimulator_patch/0001-fix-xor-alu.patch"
sim_git_root=$(git -C "$sim" rev-parse --show-toplevel)
if ! git -C "$sim_git_root" apply --unidiff-zero --reverse --check "$xor_patch"; then
    printf 'The existing simulator XOR correction is required.\n' >&2
    exit 1
fi
apply_patch_once "$here/simulator.patch"
apply_patch_once "$here/simulator_patches/0001-wram-64-kib.patch"
apply_patch_once "$here/simulator_patches/0002-active-tasklet-stacks.patch"
apply_patch_once "$here/simulator_patches/0003-wram-p2align.patch"
cp "$here/host.go" "$sim/src/assembler/prim/sift_resident_search.go"
"$go_dir/gofmt" -w "$sim/src/assembler/prim/sift_resident_search.go"

python3 - "$sim/src/assembler/assembler.go" <<'PY'
import sys
from pathlib import Path

registry = Path(sys.argv[1])
source = registry.read_text()
entry = '\tthis.assemblables["SIFT_RESIDENT_SEARCH"] = new(prim.SiftResidentSearch)\n'
anchor = '\tthis.assemblables["BS"] = new(prim.Bs)\n'
if entry not in source:
    if source.count(anchor) != 1:
        raise SystemExit("Could not locate the assembler registration point")
    registry.write_text(source.replace(anchor, anchor + entry, 1))
PY

mkdir -p "$sim/build"
"$go_dir/go" -C "$sim" build -o build/resident-uPIMulator ./src

python3 - "$here" "$sim" "$revision" <<'PYMETA'
import hashlib
import json
import sys
from pathlib import Path

here, sim = map(Path, sys.argv[1:3])
patches = [
    here / "simulator.patch",
    here / "simulator_patches/0001-wram-64-kib.patch",
    here / "simulator_patches/0002-active-tasklet-stacks.patch",
    here / "simulator_patches/0003-wram-p2align.patch",
    here / "../metadata_upimulator_search/upimulator_patch/0001-fix-xor-alu.patch",
]

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

manifest = {
    "upstream_revision": sys.argv[3],
    "wram_base_address": 512,
    "wram_capacity_bytes": 65536,
    "stack_policy": "active_tasklets_only",
    "stack_bytes_per_active_tasklet": 2048,
    "patch_sha256": {path.name: digest(path) for path in patches},
    "simulator_binary_sha256": digest(sim / "build/resident-uPIMulator"),
}
(sim / "build/resident-simulator.json").write_text(json.dumps(manifest, indent=2) + "\n")
PYMETA
