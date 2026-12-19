#!/bin/zsh -f
# Run with /bin/zsh -f. No credential is ever read by the shell.
unsetopt xtrace verbose
set -eu
umask 077
ulimit -c 0
unset GROQ_API_KEY
if (( $# != 3 )) || [[ "$1" != /* || ! -x "$1" || "$3" != /* ]]; then
  print -u2 'Expected absolute Python path, --bind or --serve, and absolute private run directory.'
  exit 2
fi
cd "${0:A:h}/.."
exec /usr/bin/env -i PATH=/usr/bin:/bin HOME="$3" "$1" -I -B evaluation/groq_worker.py "$2" "$3"
