# Shared by the fakes for the TV commands (tools/tests/roottv.py sets them up). Sourced, POSIX sh.
# Every fake stops (exit 99) unless FAKE_ROOT (the fake TV) and FAKE_STATE (the fakes' own state) are absolute paths
# without "..": an empty or relative one would point the fakes at the Mac.
#   fake_call NAME TEXT ARGS...  log the call, then apply the first fault rule that matches; returns to the fake when
#                                there is none (or the rule acts after it), exits for the others.
#   fake_end STATUS              exit, after a fault that acts once the fake has done its work.
# Fault rules, one per line in $FAKE_STATE/faults:  NAME MODE NTH GLOB
#   MODE  fail (exit 1, nothing done) | empty (print nothing, exit 0, nothing done) | garbage (print junk, exit 0,
#         nothing done) | kill (the TV script, or root.sh, is killed; nothing done) | fail-after | kill-after (done, then fail/kill)
#   NTH   * for every matching call, or N for only the Nth call that matches this rule
#   GLOB  shell pattern for TEXT (the arguments joined by spaces; for sqlite3 also the SQL from stdin)
# The log, $FAKE_STATE/calls.log, has one line per call: NAME<TAB>ARG<TAB>ARG..., then "!fault<TAB>NAME<TAB>MODE"
# after a call that a rule hit. Newlines and tabs inside an argument become spaces.

FAKE_NL='
'
FAKE_TAB='	'

fake_refuse() {
    echo "${FAKE_NAME:-${0##*/}}: refusing $1" >&2
    exit 99
}

# An absolute path without "." or ".." segments (and no empty ones).
fake_plain_path() {
    case $1 in /*) ;; *) return 1;; esac
    case $1/ in *//*|*/./*|*/../*) return 1;; esac
    return 0
}

for fake_v in FAKE_ROOT FAKE_STATE FAKE_BIN; do
    eval "fake_p=\${$fake_v:-}"
    case $fake_p in */) fake_p=;; esac
    fake_plain_path "$fake_p" || fake_refuse "to run: $fake_v must be an absolute path without .. (it is '$fake_p')"
done

fake_log() {
    fake_line=$1; shift
    for fake_a in "$@"; do
        case $fake_a in *"$FAKE_NL"*|*"$FAKE_TAB"*) fake_a=$(printf '%s' "$fake_a" | tr '\n\t' '  ');; esac
        fake_line="$fake_line$FAKE_TAB$fake_a"
    done
    printf '%s\n' "$fake_line" >> "$FAKE_STATE/calls.log"
}

fake_call() {
    FAKE_NAME=$1 FAKE_TEXT=$2 FAKE_AFTER=
    shift 2
    fake_log "$FAKE_NAME" "$@"
    [ -s "$FAKE_STATE/faults" ] || return 0
    fake_i=0
    while IFS=' ' read -r fake_n fake_mode fake_nth fake_glob; do
        fake_i=$((fake_i + 1))
        [ "$fake_n" = "$FAKE_NAME" ] || continue
        case $FAKE_TEXT in $fake_glob) ;; *) continue;; esac
        fake_count=$(cat "$FAKE_STATE/count.$fake_i" 2>/dev/null || echo 0)
        fake_count=$((fake_count + 1))
        echo "$fake_count" > "$FAKE_STATE/count.$fake_i"
        [ "$fake_nth" = '*' ] || [ "$fake_nth" = "$fake_count" ] || continue
        printf '!fault\t%s\t%s\n' "$FAKE_NAME" "$fake_mode" >> "$FAKE_STATE/calls.log"
        case $fake_mode in
            fail) echo "$FAKE_NAME: injected failure" >&2; exit 1;;
            empty) exit 0;;
            garbage) echo 'garbage: ~#%!& not what the TV prints'; exit 0;;
            kill) fake_kill;;
            fail-after|kill-after) FAKE_AFTER=$fake_mode; return 0;;
            *) echo "fakelib: unknown fault mode $fake_mode" >&2; exit 98;;
        esac
    done < "$FAKE_STATE/faults"
    return 0
}

# Asks whoever started the run to kill it, then waits: the fake tv.py for a TV script ($FAKE_IN_TV_SCRIPT), the
# harness for root.sh. They stop everything the run started before they kill it (root_fakes/fakeproc.py), so nothing
# runs after this call.
fake_kill() {
    if [ -n "${FAKE_IN_TV_SCRIPT:-}" ]; then : > "$FAKE_STATE/kill.tv-script"; else : > "$FAKE_STATE/kill.root-sh"; fi
    /bin/sleep 30
    exit 137
}

fake_end() {
    case $FAKE_AFTER in
        fail-after) echo "$FAKE_NAME: injected failure (after doing it)" >&2; exit 1;;
        kill-after) fake_kill;;
    esac
    exit "$1"
}

# A path the fakes may touch: inside the fake TV only, with no "." or ".." on the way.
fake_inside() {
    if fake_plain_path "$1"; then case $1 in "$FAKE_ROOT"/?*) return 0;; esac; fi
    fake_refuse "$1, outside the fake TV ($FAKE_ROOT)"
}
