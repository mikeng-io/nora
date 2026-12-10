#!/usr/bin/env bash
set -euo pipefail

REDIS_IMAGE="redis:7.4-bookworm@sha256:6b645a37f49b0546582468706b32e71a8b7fbb5ba4583d0f9e27a8004716b738"

log_command() {
  printf '+' >&2
  printf ' %q' "$@" >&2
  printf '\n' >&2
}

run_logged() {
  log_command "$@"
  "$@"
}

apt_architecture_variant_is_configured() {
  local apt_config
  if ! apt_config="$(apt-config dump 2>/dev/null)"; then
    return 1
  fi
  grep -q '^APT::Architecture-Variants' <<< "$apt_config"
}

redis_candidate() {
  local policy policy_err policy_rc line candidate_value
  log_command apt-cache "${APT_BASELINE_OPTIONS[@]}" policy redis-server
  policy_err="$(mktemp)"
  if policy="$(apt-cache "${APT_BASELINE_OPTIONS[@]}" policy redis-server 2> "$policy_err")"; then
    policy_rc=0
  else
    policy_rc=$?
  fi
  if [[ -s "$policy_err" ]]; then
    while IFS= read -r line; do
      printf 'apt-cache policy redis-server stderr: %s\n' "$line" >&2
    done < "$policy_err"
  fi
  rm -f "$policy_err"
  if ((policy_rc != 0)); then
    printf 'apt-cache policy redis-server exited %s; treating redis-server as unavailable through apt.\n' "$policy_rc" >&2
    if [[ -n "$policy" ]]; then
      printf 'apt-cache policy redis-server stdout:\n%s\n' "$policy" >&2
    fi
    return 0
  fi
  candidate_value="$(awk '/^  Candidate:/ {print $2; exit}' <<< "$policy")"
  printf 'redis-server apt candidate: %s\n' "${candidate_value:-<none>}" >&2
  printf '%s\n' "$candidate_value"
}

has_redis_candidate() {
  local candidate="$1"
  [[ -n "$candidate" && "$candidate" != "(none)" ]]
}

refresh_apt() {
  if ! run_logged sudo apt-get "${APT_BASELINE_OPTIONS[@]}" update; then
    echo "apt-get update failed; continuing with the current package cache." >&2
  fi
}

ubuntu_archive_is_configured() {
  local source
  for source in /etc/apt/sources.list.d/ubuntu.sources /etc/apt/sources.list; do
    if [[ -f "$source" ]] && grep -q 'archive\.ubuntu\.com' "$source"; then
      return 0
    fi
  done
  return 1
}

restore_ubuntu_sources() {
  local codename sources_tmp
  codename="$(awk -F= '$1 == "VERSION_CODENAME" {gsub(/"/, "", $2); print $2; exit}' /etc/os-release 2>/dev/null)"
  if [[ -z "$codename" ]]; then
    echo "Cannot restore Ubuntu apt sources: /etc/os-release has no VERSION_CODENAME." >&2
    return 1
  fi

  echo "No Ubuntu archive source is configured; writing the standard deb822 ubuntu.sources for ${codename}."
  sources_tmp="$(mktemp)"
  {
    printf 'Types: deb\n'
    printf 'URIs: http://archive.ubuntu.com/ubuntu/\n'
    printf 'Suites: %s %s-updates %s-backports\n' "$codename" "$codename" "$codename"
    printf 'Components: main universe\n'
    printf 'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
    printf '\n'
    printf 'Types: deb\n'
    printf 'URIs: http://security.ubuntu.com/ubuntu/\n'
    printf 'Suites: %s-security\n' "$codename"
    printf 'Components: main universe\n'
    printf 'Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg\n'
  } > "$sources_tmp"
  if sudo install -m 0644 "$sources_tmp" /etc/apt/sources.list.d/ubuntu.sources; then
    rm -f "$sources_tmp"
    return 0
  fi
  rm -f "$sources_tmp"
  echo "Could not write /etc/apt/sources.list.d/ubuntu.sources." >&2
  return 1
}

install_redis_from_docker() {
  local container version installed
  if ! command -v docker >/dev/null 2>&1; then
    echo "Docker fallback is unavailable: docker is not installed." >&2
    return 1
  fi
  echo "Installing redis-server from ${REDIS_IMAGE}."
  if ! docker pull "$REDIS_IMAGE"; then
    echo "Docker fallback could not pull the pinned Redis image." >&2
    return 1
  fi
  if ! container="$(docker create "$REDIS_IMAGE")"; then
    echo "Docker fallback could not create a container from the pinned Redis image." >&2
    return 1
  fi

  installed=0
  if sudo docker cp "$container:/usr/local/bin/redis-server" /usr/local/bin/redis-server; then
    if version="$(redis-server --version 2>&1)"; then
      echo "redis-server --version: ${version}"
      installed=1
    else
      echo "Docker fallback copied redis-server, but redis-server --version did not run." >&2
    fi
  else
    echo "Docker fallback could not copy redis-server into /usr/local/bin." >&2
  fi
  docker rm -f "$container" >/dev/null 2>&1 || true

  if ((installed == 1)); then
    echo "redis-server install path succeeded: pinned Docker image."
    return 0
  fi
  return 1
}

APT_BASELINE_OPTIONS=()
if apt_architecture_variant_is_configured; then
  echo "APT architecture variants are configured; using baseline package indexes for the Redis install."
  APT_BASELINE_OPTIONS=(-o APT::Architecture-Variants=)
fi

refresh_apt
candidate="$(redis_candidate)"
apt_path="apt"

if ! has_redis_candidate "$candidate"; then
  echo "redis-server has no installation candidate; enabling Ubuntu universe."
  if ! run_logged sudo add-apt-repository -y universe; then
    echo "Enabling Ubuntu universe failed; checking the Ubuntu apt sources next." >&2
  fi
  refresh_apt
  candidate="$(redis_candidate)"
  apt_path="apt after universe recovery"
fi

if ! has_redis_candidate "$candidate"; then
  if ubuntu_archive_is_configured; then
    echo "An Ubuntu archive source is configured, but redis-server still has no installation candidate."
  elif restore_ubuntu_sources; then
    refresh_apt
    candidate="$(redis_candidate)"
    apt_path="apt after restoring Ubuntu sources"
  fi
fi

if has_redis_candidate "$candidate"; then
  for attempt in 1 2 3; do
    if run_logged sudo apt-get "${APT_BASELINE_OPTIONS[@]}" install -y redis-server; then
      echo "redis-server install path succeeded: ${apt_path}."
      exit 0
    fi
    if ((attempt < 3)); then
      echo "redis-server installation failed on attempt ${attempt}; retrying after 5 seconds."
      sleep 5
    fi
  done
  echo "redis-server could not be installed through ${apt_path} after 3 attempts." >&2
  exit 1
fi

echo "redis-server still has no apt candidate after Ubuntu source recovery; trying the pinned Docker image."
if install_redis_from_docker; then
  exit 0
fi

echo "redis-server could not be installed: no apt candidate remained after Ubuntu source recovery, and the pinned Docker fallback failed." >&2
exit 1
