#!/usr/bin/env bash
# Ubuntu hosted runner only. Use after acceptance_reply.py --events FILE.
# The SDK, app and locked dependencies need network access for provisioning.
# Flutter's widget test uses only the in-process Mobile test relay.
set -euo pipefail
if [[ $# != 2 || $1 != --disposable || $(id -u) == 0 || ! -f $2 || -L $2 ]]; then
  echo 'Run as a non-root user on a disposable host: bash scripts/acceptance_mobile.sh --disposable EVENTS' >&2
  exit 2
fi
umask 077
work=$(mktemp -d)
source_dir=$(cd "$(dirname "$0")/.." && pwd)
events=$(realpath "$2")
# Only synthetic events from acceptance_reply.py are accepted as input.
test "$(stat -c %s "$events")" -le 131072
mkdir "$work/home"
mobile=1d67fadcfb4cfde86b1d0357b5544f1c6935803e
flutter=c197ca5199e9ee5661e865596c9c07294dfab51c
# Pin both checkouts. Keep the hosted job's credentials and preferences out
# of tool bootstrap, package hooks and Flutter test execution.
env -i PATH=/usr/local/bin:/usr/bin:/bin HOME="$work/home" LANG=C.UTF-8 \
  CI=true FLUTTER_SUPPRESS_ANALYTICS=true GIT_TERMINAL_PROMPT=0 \
  /bin/bash -euo pipefail -s -- "$work" "$mobile" "$flutter" "$source_dir" "$events" <<'RUN'
cd "$1"
git init -q mobile
git -C mobile fetch -q --depth=1 https://github.com/block/buzz-mobile.git "$2"
git -C mobile checkout -q --detach FETCH_HEAD
test "$(git -C mobile rev-parse HEAD)" = "$2"
git clone --quiet --depth 1 --branch 3.47.9 https://github.com/flutter/flutter.git sdk
test "$(git -C sdk rev-parse HEAD)" = "$3"
echo "Buzz Mobile $2, Flutter $3"
export PATH="$PWD/sdk/bin:$PATH"
cd mobile
flutter --version
flutter pub get --enforce-lockfile
install -m 0600 "$4/tests/mobile_readback.dart" test/buzz_server_readback_test.dart
install -m 0600 "$5" test/buzz_server_events.json
flutter test --no-pub --concurrency=1 --reporter expanded test/buzz_server_readback_test.dart
RUN
echo 'PASS Buzz Mobile Flutter thread and agent attribution on an in-memory relay'
