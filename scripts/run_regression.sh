#!/usr/bin/env bash
# Run the regression and fail the shell if any DUT or timing expectation fails.
#   scripts/run_regression.sh [xsim|icarus|auto] [out_dir]
set -euo pipefail
cd "$(dirname "$0")/.."

SIM="${1:-auto}"
OUT="${2:-build/regression}"

# Pick up Vivado if it is installed but not sourced.
if [[ "$SIM" != "icarus" ]] && ! command -v xvlog >/dev/null 2>&1; then
  for s in /tools/Xilinx/*/Vivado/settings64.sh /opt/Xilinx/*/Vivado/settings64.sh \
           /tools/Xilinx/Vivado/*/settings64.sh /opt/Xilinx/Vivado/*/settings64.sh; do
    if [[ -f "$s" ]]; then
      # shellcheck disable=SC1090
      source "$s"
      break
    fi
  done
fi

python3 -m rtlverify regress regression.toml --simulator "$SIM" -o "$OUT"
echo "reports: $OUT/summary.md  $OUT/results.json  $OUT/junit.xml"
