#!/usr/bin/env bash
set -euo pipefail

APT_BASELINE_DROPIN="/etc/apt/apt.conf.d/99ci-baseline-architecture-variants.conf"
APT_BASELINE_LINE='APT::Architecture-Variants "";'

log_command() {
  printf '+' >&2
  printf ' %q' "$@" >&2
  printf '\n' >&2
}

run_logged() {
  log_command "$@"
  "$@"
}

apt_variants_configured() {
  local apt_config
  if ! apt_config="$(apt-config dump 2>/dev/null)"; then
    echo "apt-config dump failed; disabling APT architecture variants for this CI job." >&2
    return 0
  fi
  grep -Eq '^APT::Architecture-Variants[[:space:]]+"[^"]+"' <<< "$apt_config"
}

if apt_variants_configured; then
  echo "APT architecture variants are configured; disabling them for every apt command in this CI job."
  dropin_tmp="$(mktemp)"
  trap 'rm -f "$dropin_tmp"' EXIT
  printf '%s\n' "$APT_BASELINE_LINE" > "$dropin_tmp"
  run_logged sudo install -m 0644 "$dropin_tmp" "$APT_BASELINE_DROPIN"
  if apt_variants_configured; then
    echo "APT architecture variants remain configured after writing ${APT_BASELINE_DROPIN}; clearing them in /etc/apt/apt.conf." >&2
    printf '\n%s\n' '#clear APT::Architecture-Variants;' | run_logged sudo tee -a /etc/apt/apt.conf >/dev/null
    if apt_variants_configured; then
      echo "APT architecture variants remain configured after updating /etc/apt/apt.conf:" >&2
      apt-config dump 2>/dev/null | grep '^APT::Architecture-Variants' >&2 || true
      exit 1
    fi
    echo "APT architecture variants cleared in /etc/apt/apt.conf."
  fi
  echo "APT baseline configuration written: ${APT_BASELINE_DROPIN}."
else
  echo "APT architecture variants are not configured; using baseline package indexes."
fi

# The runner image ships a Microsoft package source no job installs from. When
# it answers 403 or lapses its signature, every `apt-get update` fails.
for source in /etc/apt/sources.list.d/*; do
  [ -f "$source" ] || continue
  if grep -q 'packages.microsoft.com' "$source"; then
    run_logged sudo mv "$source" "$source.disabled"
  fi
done

run_logged sudo apt-get update
