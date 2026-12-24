#!/usr/bin/env bash
# Exercise the real release script with a fake Docker runtime. No live services.
set -euo pipefail
source_script="${1:?Path to deploy_backend.sh required}"
root="$(mktemp -d /tmp/clearbook-signup-test.XXXXXXXX)"
trap 'rm -rf -- "$root"' EXIT
mkdir -p "$root/app/scripts" "$root/bin" "$root/home"
cp "$source_script" "$root/app/scripts/deploy_backend.sh"
touch "$root/app/.env"
export HOME="$root/home" TEST_RELEASE=test-release
export PATH="$root/bin:$PATH"
cat > "$root/bin/git" <<'SH'
#!/usr/bin/env bash
echo "$TEST_RELEASE"
SH
cat > "$root/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$TEST_LOG"
if [[ "$1" == inspect ]]; then echo previous-image; exit 0; fi
if [[ "$1" == exec && "$*" == *"sys.exit(not settings.SIGNUP_ENABLED)"* ]]; then
  [[ "$SCENARIO" != previous_unavailable ]]; exit
fi
if [[ "$1" == compose && "$*" == *"Deployment would disable public signup"* ]]; then
  [[ "$SCENARIO" != candidate_disabled && "$SCENARIO" != previous_unavailable ]]; exit
fi
if [[ "$1" == exec && "$*" == *"from app.services.signup import enabled; enabled()"* ]]; then
  [[ "$SCENARIO" != running_disabled ]]; exit
fi
exit 0
SH
chmod +x "$root/bin/docker" "$root/bin/git"

export SCENARIO=candidate_disabled TEST_LOG="$root/candidate.log"
if bash "$root/app/scripts/deploy_backend.sh" "$TEST_RELEASE" > "$root/result" 2>&1; then
  echo 'A candidate that disables public signup was accepted' >&2; exit 1
fi
if grep -q '^rm -f clearbook_api' "$TEST_LOG"; then
  echo 'Existing application was stopped before signup preflight passed' >&2; exit 1
fi

export SCENARIO=previous_unavailable TEST_LOG="$root/unavailable.log"
if bash "$root/app/scripts/deploy_backend.sh" "$TEST_RELEASE" > "$root/result" 2>&1; then
  echo 'Unavailable previous signup state bypassed candidate protection' >&2; exit 1
fi
if grep -q '^rm -f clearbook_api' "$TEST_LOG"; then
  echo 'Unavailable previous state stopped the current application' >&2; exit 1
fi

export SCENARIO=running_disabled TEST_LOG="$root/running.log"
if bash "$root/app/scripts/deploy_backend.sh" "$TEST_RELEASE" > "$root/result" 2>&1; then
  echo 'A running release with closed signup was accepted' >&2; exit 1
fi
grep -q '^run -d --name clearbook_api.*previous-image' "$TEST_LOG"

export SCENARIO=enabled TEST_LOG="$root/enabled.log"
bash "$root/app/scripts/deploy_backend.sh" "$TEST_RELEASE" > "$root/result" 2>&1
grep -q "Release $TEST_RELEASE is ready" "$root/result"
if grep -q '^run -d --name clearbook_api.*previous-image' "$TEST_LOG"; then
  echo 'Healthy release unnecessarily rolled back' >&2; exit 1
fi
echo 'Signup deployment tests passed: preflight refusal, unavailable previous state, rollback, enabled release'
