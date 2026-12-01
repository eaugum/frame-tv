#!/bin/sh
# Temporary root on a Frame, from nothing, through frame-privacy and quiet-tizen (see docs/root.md).
# Reads the TV from tools/root/root.local.env (gitignored; start from root.example.env) and keeps everything it
# fetches in tools/root/work/ (gitignored). What it changes on the TV is listed in tools/root/tv/frame.sh.
#   tools/root/root.sh prepare             Get the tools ready on the Mac; doesn't touch the TV.
#   tools/root/root.sh check               Preflight, root as `id`, and compare the TV's firmware build.
#   tools/root/root.sh status              What's on: apps, preferences, stop markers, Home, step C.
#   tools/root/root.sh apply               Backup, then everything: apps off, preferences, markers, Home, step C.
#                                          Again after a restart: a restart (not standby) undoes step C only.
#   tools/root/root.sh restore             Undo everything: the TV's original values back. Every step runs, then
#                                          a summary; apply and restore exit 1 when a step failed.
#   tools/root/root.sh dns                 Check the DNS block from the TV (frame-privacy tv/dns-check.sh).
#   tools/root/root.sh exec|pull|push ...  Passed on to quiet-tizen's tools/tv.py.
# Developer Mode on the TV must have this Mac's current IP as Host PC IP, or SDB won't connect.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
CONFIG=$HERE/root.local.env
test -f "$CONFIG" || { echo "Missing $CONFIG: copy root.example.env and fill it in." >&2; exit 1; }
. "$CONFIG"

FP_URL=https://github.com/OsloSwede88/frame-privacy.git
FP_COMMIT=dd6a31b663b9063fbeb5a2a2174d4a9be78c475c
# The quiet-tizen that frame-privacy's setup.sh at FP_COMMIT checks out. Its Frame patch and ours are changes in the
# working tree, so HEAD stays at this commit.
QT_COMMIT=cf518d7a9278dca7990e27756218258e44044a29
SDB_ZIP=sdb_4.2.36_macos-64.zip
SDB_SHA256=0bd307ac8382c857be5c2106dd5b8587b10c1c91ac1e504de8432c8276bc28c5
# .NET 6's last SDK, from Microsoft's releases.json for 6.0. tizen/get-tools.sh pins the same (tools/tests/test_aug1794.py).
DOTNET_VERSION=6.0.428
DOTNET_ARM64=https://builds.dotnet.microsoft.com/dotnet/Sdk/6.0.428/dotnet-sdk-6.0.428-osx-arm64.tar.gz
DOTNET_ARM64_SHA512=b60e74b56efc5bdb05be9c954bca6fddbc6baa79213b120fd803c75252c54cf4a6f45255b532c18ceae8c4c1c2a60d2702309156f9ab1436bd71f68947c37215
DOTNET_X64=https://builds.dotnet.microsoft.com/dotnet/Sdk/6.0.428/dotnet-sdk-6.0.428-osx-x64.tar.gz
DOTNET_X64_SHA512=ffd6d342cc700cad4fe8fd6a29896d55f8bd7f687f5c2ef9ae68449c3c1cee4897d2318505075bab2a92538e0db8605df13559923d861d9123ba59c5fb0e5bd2

WORK=$HERE/work
FP=$WORK/frame-privacy
QT=$FP/quiet-tizen
PROFILE=.local/frame-profile.json
export SDB="$WORK/sdb-zip/data/tools/sdb"
export DOTNET="$WORK/dotnet/dotnet"
export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1

prepare() {
    # Samsung's sdb is Intel only. Rosetta needs the owner to accept Apple's licence, so it isn't automatic.
    if ! arch -x86_64 /usr/bin/true 2>/dev/null; then
        echo 'Rosetta is missing. Run this yourself, then try again: softwareupdate --install-rosetta' >&2
        exit 1
    fi
    mkdir -p "$WORK" "$WORK/tmp"
    # dotnet, MSBuild and NuGet look for these in every folder above a build and take the first they find: these stop
    # the search here for every build below (quiet-tizen's and Probe's), as tizen/build.py does for the service.
    for f in Directory.Build.props Directory.Build.targets Directory.Packages.props; do
        echo '<Project />' > "$WORK/$f"
    done
    : > "$WORK/Directory.Build.rsp"
    printf '{"sdk": {"version": "%s", "rollForward": "latestPatch"}}\n' "$DOTNET_VERSION" > "$WORK/global.json"
    if [ ! -x "$SDB" ]; then
        echo 'Fetching sdb...'
        curl -fsS "https://download.tizen.org/sdk/tizenstudio/official/binary/$SDB_ZIP" -o "$WORK/sdb.zip"
        test "$(shasum -a 256 "$WORK/sdb.zip" | cut -d' ' -f1)" = "$SDB_SHA256" || {
            echo 'sdb did not match its checksum.' >&2; exit 1; }
        unzip -qo "$WORK/sdb.zip" -d "$WORK/sdb-zip"
        chmod +x "$SDB"
    fi
    if [ ! -x "$DOTNET" ]; then
        echo 'Fetching .NET 6...'
        if [ "$(uname -m)" = arm64 ]; then url=$DOTNET_ARM64 sum=$DOTNET_ARM64_SHA512; else url=$DOTNET_X64 sum=$DOTNET_X64_SHA512; fi
        rm -rf "$WORK/dotnet.new"
        curl -fsSL --proto-redir '=https' "$url" -o "$WORK/dotnet.tar.gz"
        test "$(shasum -a 512 "$WORK/dotnet.tar.gz" | cut -d' ' -f1)" = "$sum" || {
            rm -f "$WORK/dotnet.tar.gz"; echo '.NET 6 did not match its checksum.' >&2; exit 1; }
        # Unpacked beside it and moved into place only when complete, so an interrupted run leaves nothing installed.
        mkdir "$WORK/dotnet.new"
        tar -xzf "$WORK/dotnet.tar.gz" -C "$WORK/dotnet.new"
        rm -rf "$WORK/dotnet" "$WORK/dotnet.tar.gz"
        mv "$WORK/dotnet.new" "$WORK/dotnet"
    fi
    if [ ! -d "$FP/.git" ]; then
        git clone --quiet "$FP_URL" "$FP"
        git -C "$FP" checkout --quiet "$FP_COMMIT"
    fi
    test "$(git -C "$FP" rev-parse HEAD)" = "$FP_COMMIT" || {
        echo "$FP is not at the pinned commit $FP_COMMIT." >&2; exit 1; }
    if [ ! -d "$QT/.git" ] || ! grep -q DEFAULT_PROFILE "$QT/tools/tv.py"; then
        (cd "$FP" && ./setup.sh)
    fi
    test "$(git -C "$QT" rev-parse HEAD 2>/dev/null)" = "$QT_COMMIT" || {
        echo "$QT is not at the pinned commit $QT_COMMIT." >&2; exit 1; }
    cd "$QT"
    # On this firmware a staged script file fails, so the runtime check has to stay inline.
    if ! git apply --reverse --check "$HERE/runtime-check.patch" 2>/dev/null; then
        git apply "$HERE/runtime-check.patch"
    fi
    if [ ! -f "$PROFILE" ]; then
        # A copy of frame-privacy's profile for its 43-inch model, with our model and firmware; its app ids are
        # not verified on other models.
        python3 - "$PROFILE" "$TV_MODEL" "$TV_FIRMWARE" <<'EOF'
import json, sys
path, model, firmware = sys.argv[1:]
profile = json.load(open('profiles/tq43ls03bguxxc-1720.7.json'))
profile.update(model=model, firmware=firmware)
profile.pop('build', None)
profile['qualification'] = {'status': 'copy of the 43-inch profile; app ids not verified on this TV'}
json.dump(profile, open(path, 'w'), indent=2)
EOF
    fi
    if [ ! -f .local/build/payloads/SamsungTvRootAgent.dll ]; then
        # Its temporary folders under work/ too, where the files above stop the search.
        TMPDIR=$WORK/tmp python3 tools/build.py payloads --target-framework netcoreapp3.1
    fi
    # Probe reads and sets the Home app through Samsung's native API; the TV runs .NET Core 3.1.
    if [ ! -f "$WORK/probe/Probe.dll" ]; then
        mkdir -p "$WORK/probe-src"
        cp launcher/probe/Probe.cs "$WORK/probe-src/"
        sed 's#<TargetFramework>net6.0</TargetFramework>#<TargetFramework>netcoreapp3.1</TargetFramework>#' \
            launcher/probe/Probe.csproj > "$WORK/probe-src/Probe.csproj"
        "$DOTNET" build "$WORK/probe-src/Probe.csproj" -c Release -o "$WORK/probe" >/dev/null
    fi
    echo 'The Mac is ready.'
}

tv() {
    python3 tools/tv.py --host "$TV_IP" --firmware "$TV_FIRMWARE" --profile "$PROFILE" "$@"
}

# A TV script with frame.sh (the lists and helpers) in front of it, run as root.
tvscript() {
    script=$1; shift
    tmp=$(mktemp "$WORK/tv-XXXXXX")
    cat "$HERE/tv/frame.sh" "$HERE/tv/$script" > "$tmp"
    args=''
    for a in "$@"; do args="$args --arg $a"; done   # simple words only (apply, restore, status)
    if tv exec --script "$tmp" $args; then status=0; else status=$?; fi
    rm -f "$tmp"
    return $status
}

same_build() {
    build=$(tv exec --command 'cat /proc/target_version')
    case $build in
        *"$TV_BUILD"*) echo "Firmware build $TV_BUILD, as tested.";;
        *) echo "$build" >&2
           echo "The TV is no longer on build $TV_BUILD. Stop: don't write anything until it's checked again." >&2
           exit 1;;
    esac
}

# Probe.dll next to the recorded values on the TV, where Home and restore find it after a restart.
probe_on_tv() {
    tv push "$WORK/probe/Probe.dll" Probe.dll >/dev/null
    tv push "$WORK/probe/Probe.runtimeconfig.json" Probe.runtimeconfig.json >/dev/null
    tv exec --command 'set -e; S=/home/owner/share/tmp/sdk_tools/quiet-tizen; D=/opt/usr/share/frame-tv-root;
        mkdir -p "$D"; chmod 700 "$D"; cp "$S/Probe.dll" "$S/Probe.runtimeconfig.json" "$D/";
        rm -f "$S/Probe.dll" "$S/Probe.runtimeconfig.json"; echo "Probe on the TV."'
}

step() { printf '\n== %s\n' "$1"; }

# A step of apply or restore: its output, and a line in the summary. A step that fails never stops the others.
summary='' failed=0 skipped=0
run_step() {   # $1: title, then the TV script and its action
    title=$1; shift
    step "$title"
    log=$(mktemp "$WORK/step-XXXXXX")
    if tvscript "$@" > "$log" 2>&1; then result=0; else result=$?; fi
    cat "$log"
    n=$(grep -c '^SKIPPED' "$log" || :)
    rm -f "$log"
    if [ "$result" != 0 ]; then result='NOT OK'; failed=$((failed + 1))
    elif [ "$n" != 0 ]; then result="OK, $n skipped"; skipped=$((skipped + n))
    else result=OK; fi
    summary="$summary$title: $result
"
}

# Each step's result, then the total: exits 1 when a step failed.
summarize() {   # $1: the action, $2: the total when every step is OK, $3: what to know afterwards
    step 'Summary'
    printf '%s' "$summary"
    echo
    if [ "$failed" != 0 ]; then
        echo "NOT OK: $failed step(s) of $1 failed (see above). Run $1 again once that is fixed." >&2
        exit 1
    fi
    if [ "$skipped" = 0 ]; then echo "$2 $3"
    else echo "Done, except $skipped item(s) left as they are (SKIPPED above). $3"; fi
}

# The TV's original.txt to tools/root/work/original.txt, once: never overwritten. When the TV's record differs from
# that copy, it is kept next to it with the time in its name, and the first copy stays.
mac_copy() {
    tv pull /opt/usr/share/frame-tv-root/original.txt .local/frame-tv-original.txt >/dev/null || {
        echo "Couldn't copy the original values to this Mac; nothing turned off." >&2; exit 1; }
    if [ ! -e "$WORK/original.txt" ]; then
        cp .local/frame-tv-original.txt "$WORK/original.txt.new" && mv "$WORK/original.txt.new" "$WORK/original.txt"
        echo 'Copy on this Mac: tools/root/work/original.txt'
        return
    fi
    if cmp -s .local/frame-tv-original.txt "$WORK/original.txt"; then
        echo 'Copy on this Mac: tools/root/work/original.txt (the same)'
        return
    fi
    for f in "$WORK"/original-*.txt; do
        if cmp -s .local/frame-tv-original.txt "$f"; then kept=$f; break; fi
    done
    if [ -z "${kept:-}" ]; then
        kept=$WORK/original-$(date +%Y%m%d-%H%M%S).txt
        test ! -e "$kept" || { echo "$kept is in the way." >&2; exit 1; }
        cp .local/frame-tv-original.txt "$kept"
    fi
    echo "The TV's original values differ from the copy on this Mac (tools/root/work/original.txt), which is kept as" \
         "it is; the TV's are in tools/root/work/${kept##*/}. Compare them before Undo." >&2
    summary="${summary}Copy on this Mac: differs from the TV's, both kept
"
}

connect() {
    # Let go of the TV afterwards: tizen/install.py can't reach it while this sdb server holds it. Our temporary files
    # go too, and any a killed run left behind.
    rm -f "$WORK"/tv-?????? "$WORK"/step-??????
    trap '"$SDB" kill-server >/dev/null 2>&1; rm -f "$WORK"/tv-?????? "$WORK"/step-??????' EXIT
    trap 'exit 1' HUP INT TERM
    # Just after a restart the TV takes a minute or so before sdb gets in: keep trying for 90 s.
    i=0
    while [ $i -lt 9 ]; do
        if nc -z -G 3 "$TV_IP" 26101 2>/dev/null; then
            # connect exits non-zero when the TV is already connected, so look at the device list instead.
            "$SDB" connect "$TV_IP:26101" >/dev/null 2>&1 || true
            "$SDB" devices | grep -q "^$TV_IP:26101.*device" && return 0
            "$SDB" kill-server >/dev/null 2>&1   # a stale server can hold on to a TV that restarted
        fi
        [ $i = 0 ] && echo 'Waiting for the TV (it may still be starting)...'
        sleep 10; i=$((i + 1))
    done
    echo "Can't reach the TV over sdb on $TV_IP:26101. Is it on, with Developer Mode and this Mac" \
         "($(ipconfig getifaddr en0 2>/dev/null)) as Host PC IP?" >&2
    exit 1
}

case ${1:-} in
prepare)
    prepare;;
check)
    prepare
    connect
    python3 tools/tv.py --host "$TV_IP" --profile "$PROFILE" doctor
    tv root-check
    same_build
    echo 'Root is ready.';;
status)
    prepare >/dev/null
    connect
    step 'Apps, preferences and stop markers'
    tvscript privacy.sh status || true
    step 'Home button'
    tvscript home.sh status || true
    step 'Step C (until the next restart)'
    tvscript masks.sh status || true;;
apply)
    prepare >/dev/null
    connect
    same_build
    step 'Backup'
    # One backup a day, so running apply after every restart doesn't pile them up.
    name=frametv-$(date +%Y%m%d)
    if tv exec --command "test -e /opt/usr/share/quiet-tizen-backups/$name" >/dev/null 2>&1; then
        echo "Today's backup is already there ($name)."
    else
        tv exec --script recipes/snapshot.sh --arg "$name"
    fi
    probe_on_tv
    step 'Original values'
    tvscript originals.sh
    mac_copy
    run_step 'Apps, preferences and stop markers' privacy.sh apply
    run_step 'Home button' home.sh apply
    run_step 'Step C (until the next restart)' masks.sh apply
    summarize apply Done. 'After a restart, apply again: it puts step C back and leaves the rest as it is.';;
restore)
    prepare >/dev/null
    connect
    same_build
    # Every step runs: Home first (quick, and the one that strands the TV if Frame TV is removed), then the lasting
    # registry, preferences and markers, and step C last, as a restart undoes it anyway.
    run_step 'Home button' home.sh restore
    run_step 'Apps, preferences and stop markers' privacy.sh restore
    run_step 'Step C' masks.sh restore
    summarize restore "Done: the TV's own values are back." 'A restart clears anything still in memory.';;
dns)
    prepare >/dev/null
    connect
    tv exec --script ../tv/dns-check.sh;;
exec|pull|push)
    prepare >/dev/null
    connect
    tv "$@";;
*)
    sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
    exit 2;;
esac
