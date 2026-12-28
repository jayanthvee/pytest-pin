#!/usr/bin/env bash
# 15-second pytest-pin demo. Works in a temporary copy, so the checkout is never touched.
# DEMO_PAUSE sets the seconds between steps (default 2.8, use 0 for tests).
set -euo pipefail

pause="${DEMO_PAUSE:-2.8}"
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

demo_dir="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
work="$(mktemp -d "${TMPDIR:-/tmp}/pytest-pin-demo.XXXXXX")"
trap 'cd / && rm -rf -- "$work"' EXIT

# tr drops CRs from Windows checkouts so sed and diff see the same line endings.
test_file=tests/test_billing.py
mkdir -p "$work/demo/tests"
tr -d '\r' <"$demo_dir/billing.py" >"$work/demo/billing.py"
tr -d '\r' <"$demo_dir/$test_file" >"$work/original.py"
cd "$work/demo"
cp ../original.py "$test_file"

note "1. Pin one critical contract test"
run 0 "pytest-pin pin $test_file::test_refund_contract --reason \"refunds cannot go negative\""

note "2. An agent weakens the assertion: 90.00 -> 0.00"
sed 's/90\.00/0.00/' ../original.py >"$test_file"
changes="$(diff -U0 ../original.py "$test_file" | grep '^[-+] ' || true)"
[ -n "$changes" ] || die "the assertion was not weakened; has $test_file changed?"
printf '%s\n' "$changes" | sed -e "s/^-.*/$red&$reset/" -e "s/^[+].*/$green&$reset/"
sleep "$pause"
run 1 "pytest-pin check"

note "3. Revert it and add a new unpinned test"
cp ../original.py "$test_file"
new_test='def test_fee_equal_to_payment() -> None:
    assert calculate_refund(Decimal("10.00"), Decimal("10.00")) == Decimal("0.00")'
printf '\n\n%s\n' "$new_test" >>"$test_file"
printf '%s\n' "$new_test" | sed "s/.*/$green+&$reset/"
sleep "$pause"
run 0 "pytest-pin check"
