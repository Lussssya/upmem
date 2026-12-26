#!/usr/bin/env bash
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
sim=$(cd -- "${1:-$HOME/pim/upimulator/golang/uPIMulator}" && pwd)
go_dir=${GO_BIN_DIR:-$HOME/.local/go/bin}
grep -q 'module uPIMulator' "$sim/go.mod"
if patch -d "$sim" -p1 --dry-run --silent -R -f < "$here/simulator.patch" >/dev/null 2>&1; then
    :
elif patch -d "$sim" -p1 --dry-run --silent -N -f < "$here/simulator.patch"; then
    patch -d "$sim" -p1 --silent -N -f < "$here/simulator.patch"
else
    printf 'Resident simulator hooks do not apply cleanly.\n' >&2
    exit 1
fi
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
