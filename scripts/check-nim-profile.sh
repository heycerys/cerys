#!/usr/bin/env bash
# ADR-0002: no danger builds, no pointer escapes in kernel code.
set -euo pipefail
cd "$(dirname "$0")/.."

fail=0

danger=$(grep -RIn -- '-d:danger' cerys-kernel/config.nims cerys-kernel/cerys_kernel.nimble cerys-kernel/src 2>/dev/null \
  | grep -vE ':[0-9]+:[[:space:]]*#' || true)
if [ -n "$danger" ]; then
  echo "$danger" >&2
  echo "profile: -d:danger is forbidden" >&2
  fail=1
fi

escapes=$(grep -RInE '\b(cast|ptr|unsafeAddr)\b' --include='*.nim' cerys-kernel/src 2>/dev/null \
  | grep -vE ':[0-9]+:[[:space:]]*(#|##)' || true)
if [ -n "$escapes" ]; then
  echo "$escapes" >&2
  echo "profile: cast/ptr/unsafeAddr are forbidden in cerys-kernel/src" >&2
  fail=1
fi

if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "profile: OK"
