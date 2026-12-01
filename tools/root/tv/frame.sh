# What tools/root/root.sh changes on the TV, in one place. root.sh puts this in front of each TV script.
# Tested on a 2022 Frame (Tizen 6.5, firmware build 20260225); the app ids come from frame-privacy's profile for it.
# Kept on: SmartThings, the screen reader and text-to-speech, HbbTV and screen mirroring (Frame Art uses 8001/8002).

STATE=/opt/usr/share/frame-tv-root
ORIGINAL=$STATE/original.txt
# Step C: each unit's state before apply masked it. It outlives a restart, but restore only reads it for a unit that is
# still masked, and apply records a unit again once a restart has taken its mask.
MASKED=$STATE/masked.txt
REGISTRY=/opt/dbspace/.pkgmgr_parser.db
WAS=/opt/dbspace/.webappservice.db
MARKERS=/opt/usr/share/systemd/system
FRAME_TV=FrameTVapp.FrameTV

# Apps whose registry record is turned off (app_disable true, app_onboot and app_autorestart false).
APPS='
com.samsung.tizen.samsung-analytics
com.samsung.tv.acr
com.samsung.tv.canalysis-service
com.samsung.tv.contents-recognition-dbmgr
com.samsung.tv.adagent-service
com.samsung.tv.pisa-service
org.tizen.pisa-control-service
com.samsung.tv.targeted-ad-service
com.samsung.tv.farfieldvoice
com.samsung.tv.google-assistant
com.samsung.tv.iacr
com.samsung.tv.coba.adagent
com.samsung.tv.context-aware-agent
com.samsung.tv.context-aware-agent-toast-view
com.samsung.tv.context-aware-grab-control
com.samsung.tv.context-aware-server-requester
com.samsung.tv.context-aware-service
com.samsung.tv.vif
content-grab-service
com.samsung.tv.alexa-client
com.samsung.tv.alexa-fullscreen-app
com.samsung.tv.bixby-context-client
com.samsung.tv.bixby-prov
com.samsung.tv.bixbycapsuleviewer
com.samsung.tv.mybixby
com.samsung.tv.ondevice-voice
com.samsung.tv.utterance-recommender-app
com.samsung.tv.utterance-recommender-core
com.samsung.tv.voice-instant-app
com.samsung.tv.voiceassistant-music
com.samsung.tv.wakeup-engine-alexa
com.samsung.tv.wakeup-engine-bixby
org.tizen.voice-app
org.tizen.voice-app-service
org.tizen.voice-client
org.tizen.voice-onboarding
com.samsung.tv.tvplus
com.samsung.tv.adplayer
com.samsung.tv.aov-dashboard
com.samsung.tv.ghdaemon
com.samsung.tv.ghservice
samsunghealth-service-tv
'

# Preferences turned off: key, type, value when off.
PREFS='
db/si_service/voice_recog_enable bool 0
db/multi-assistant/prelaunch_mode bool 0
db/menu/autorun_tv_plus bool 0
db/was/preload_by_country string false
'

# Services kept from starting by Samsung's own stop-file condition: unit, marker file in $MARKERS. Not
# slive-provider-daemon (TV Plus): with it stopped, the TV restarts instead of going to standby and then switches off
# completely, off the network, so Home Assistant can't turn it on (found 2026-11-14).
STOPS='
pisa-service.service pisa-service
canalysis-service.service canalysis-daemon
com.samsung.tv.context-aware-service.service com.samsung.tv.context-aware-service
com.samsung.tv.context-aware-agent.service com.samsung.tv.context-aware-agent
'

# Home and startup keys; setting the main operation moves the last two with it on this firmware.
HOME_KEYS='db/appfw/home_appid db/appfw/startup_appid db/appfw/booting_appid_backup'

# Step C: masked in /run, so gone after every restart (not standby).
MASKS='wifi-presence.service kpi-logging.service contents-recognition-service.service com.samsung.tv.activity-inference-service.service'

set -u
test "$(id -u)" = 0 || { echo 'Needs root.' >&2; exit 1; }

# The recorded original value: original KIND NAME -> the rest of the line.
original() { sed -n "s#^$1 $2 ##p" "$ORIGINAL" | head -1; }
# Every recorded line of one kind, without the kind: recorded KIND.
recorded() { sed -n "s#^$1 ##p" "$ORIGINAL"; }
# A preference's value, empty when it is empty; vconf_read fails when vconftool fails or answers in another form.
vconf_read() {
    vconf_raw=$(vconftool get "$1" 2>/dev/null) || return 1
    printf '%s\n' "$vconf_raw" | grep -q 'value = .* ([A-Za-z0-9]*)$' || return 1
    printf '%s\n' "$vconf_raw" | sed -n 's/.*value = \(.*\) ([A-Za-z0-9]*)$/\1/p'
}
vconf_value() { vconf_read "$1" || :; }
# vconftool says the key isn't on this TV, rather than failing to read it.
vconf_unset() {
    vconf_err=$(vconftool get "$1" 2>&1 >/dev/null) && return 1
    printf '%s\n' "$vconf_err" | grep -Eqi 'not exist|not found|no such'
}
vconf_type() { vconftool get "$1" 2>/dev/null | sed -n 's/.* (\([A-Za-z0-9]*\))$/\1/p' | grep .; }
# Some firmware shows bools as True/False.
bool01() { case "$1" in True) echo 1;; False) echo 0;; *) echo "$1";; esac; }
main_operation() { /usr/bin/dotnet "$STATE/Probe.dll" | sed -n 's/^home_result=0 home=//p'; }
# preloadByCountry: true or false when it is a JSON string (the tested firmware), json:LITERAL for any other JSON value.
preload() {
    preload_row=$(sqlite3 -readonly -separator ' ' "$WAS" "SELECT json_type(value,'\$.rsp.preloadByCountry'),json_extract(value,'\$.rsp.preloadByCountry') FROM WASConfigTable WHERE name='RESERVED_18' AND json_valid(value);") || return 1
    case "$preload_row" in
        text\ *) echo "${preload_row#text }";;
        true\ *|false\ *) echo "json:${preload_row%% *}";;
        ?*\ *) echo "json:${preload_row#* }";;
        *) echo "$preload_row";;
    esac
}
# The preloadByCountry value that is off, in the same JSON type as $1; fails for a value we don't know.
preload_off() { case "$1" in true|false) echo false;; json:true|json:false) echo json:false;; json:0|json:1) echo json:0;; *) return 1;; esac; }
# An app's registry row as 'disable onboot autorestart', empty when it isn't there; fails when the read does.
app_row() { sqlite3 -readonly -separator ' ' "$REGISTRY" "SELECT app_disable,app_onboot,app_autorestart FROM package_app_info WHERE app_id='$1';"; }
# A row as it should read: three words, each true or false.
triple() {
    case "$1" in *[!a-z\ ]*) return 1;; esac
    set -- $1
    [ $# = 3 ] || return 1
    for v; do case "$v" in true|false) ;; *) return 1;; esac; done
}
# A plain name: an app id, unit, marker file or Home value from original.txt, safe in SQL and paths.
plain() { case "$1" in ''|.*|*[!A-Za-z0-9_.@:-]*) return 1;; esac; }
vconf_key() { case "$1" in db/?*|memory/?*|file/?*) ;; *) return 1;; esac; case "/$1/" in *//*|*/./*|*/../*|*[!A-Za-z0-9_./-]*) return 1;; esac; }

# What a script did: skip (left as it is on purpose, shown and counted) and bad (failed), then finish NAME.
fail=0 skipped=0
skip() { echo "SKIPPED: $*" >&2; skipped=$((skipped + 1)); }
bad() { echo "FAILED: $*" >&2; fail=1; }
HELP="see 'If original.txt is lost or wrong' in docs/root.md"
# No usable recorded value: the item is left as it is. That is NOT OK when restore leaves our own value there.
unusable() {   # $1: what, $2: the record, $3: how it reads now, $4: our value (restore only)
    if [ -n "${4:-}" ] && [ "${3:-}" = "$4" ]; then bad "$1: no usable original recorded ('$2'), so it keeps our '$3' ($HELP)"
    else skip "$1: no usable original recorded ('$2'); left as it is${3:+ ('$3')}"; fi
}
# Before apply or restore: original.txt has the lines this script needs, and only record lines.
record_check() {   # $@: the starts of the lines needed
    for want; do grep -q "^$want" "$ORIGINAL" || bad "original.txt has no '$want' lines: it is incomplete ($HELP)"; done
    ! grep -Evq '^(app|pref|stop|home) [^ ]+ |^preload - |^[[:space:]]*$' "$ORIGINAL" ||
        bad "original.txt has lines that are not records: it is damaged ($HELP)"
}
finish() {
    [ "$fail" = 0 ] || { echo "NOT OK: $1" >&2; exit 1; }
    if [ "$skipped" = 0 ]; then echo "OK: $1"; else echo "OK: $1, $skipped skipped"; fi
}
