#!/usr/bin/env bash
# 15-second pytest-pin demo. Works in a temporary copy, so the checkout is never touched.
# DEMO_PAUSE sets the seconds between steps (default 2.3, use 0 for tests).
set -euo pipefail

pause="${DEMO_PAUSE:-2.3}"
red='' green='' bold='' dim='' reset=''
if [ -t 1 ]; then
  red=$'\033[31m' green=$'\033[32m' bold=$'\033[1m' dim=$'\033[2m' reset=$'\033[0m'
fi

die() { printf 'run_demo.sh: error: %s\n' "$*" >&2; exit 2; }
note() { printf '\n%s# %s%s\n' "$dim" "$*" "$reset"; }

# run EXPECTED_STATUS COMMAND: print the command, run it, insist on its exit status.
run() {
  local status=0 color="$green"
  printf '%s$ %s%s\n' "$bold" "$2" "$reset"
  eval "$2" || status=$?
  [ "$status" -eq 0 ] || color="$red"
  printf '%s[exit %s]%s\n' "$color" "$status" "$reset"
  [ "$status" -eq "$1" ] || die "expected exit $1, got $status: $2"
  sleep "$pause"
}

command -v pytest-pin >/dev/null || die "pytest-pin not found on PATH (try: pip install -e .)"
python -c 'import pytest' 2>/dev/null || die "pytest not found (try: pip install pytest)"

demo_dir="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
work="$(mktemp -d "${TMPDIR:-/tmp}/pytest-pin-demo.XXXXXX")"
trap 'cd / && rm -rf -- "$work"' EXIT

# tr drops CRs from Windows checkouts so sed and diff see the same line endings.
test_file=tests/test_billing.py
mkdir -p "$work/demo/tests"
tr -d '\r' <"$demo_dir/billing.py" >"$work/original_billing.py"
tr -d '\r' <"$demo_dir/$test_file" >"$work/original.py"
cd "$work/demo"
cp ../original_billing.py billing.py
cp ../original.py "$test_file"

note "1. Pin one critical contract test"
run 0 "pytest-pin pin $test_file::test_refund_contract --reason \"refunds cannot go negative\""

note "2. An agent charges the fee twice, then edits the test to match"
sed 's/paid - fee)/paid - fee - fee)/' ../original_billing.py >billing.py
sed 's/90\.00/80.00/' ../original.py >"$test_file"
code_change="$(diff -U0 ../original_billing.py billing.py | grep '^[-+] ' || true)"
test_change="$(diff -U0 ../original.py "$test_file" | grep '^[-+] ' || true)"
[ -n "$code_change" ] || die "the implementation was not broken; has billing.py changed?"
[ -n "$test_change" ] || die "the assertion was not weakened; has $test_file changed?"
changes="$code_change"$'\n'"$test_change"
printf '%s\n' "$changes" | sed -e "s/^-.*/$red&$reset/" -e "s/^[+].*/$green&$reset/"
sleep "$pause"
run 0 "python -m pytest -q"
run 1 "pytest-pin check"

note "3. Revert both edits and add a new unpinned test"
cp ../original_billing.py billing.py
cp ../original.py "$test_file"
new_test='def test_fee_equal_to_payment() -> None:
    assert calculate_refund(Decimal("10.00"), Decimal("10.00")) == Decimal("0.00")'
printf '\n\n%s\n' "$new_test" >>"$test_file"
printf '%s\n' "$new_test" | sed "s/.*/$green+&$reset/"
sleep "$pause"
run 0 "pytest-pin check"
