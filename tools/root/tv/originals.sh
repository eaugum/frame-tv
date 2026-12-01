# Record the TV's own values once, before the first change; tools/root/root.sh restore puts them back.
# Never overwritten: a second run only shows what's there. Written only when every value was read and looks like the
# TV's own, so a read error or a TV that is already changed records nothing. (frame.sh comes in front of this.)
mkdir -p "$STATE" && chmod 700 "$STATE"
if [ -s "$ORIGINAL" ]; then
    echo "Original values already recorded ($(grep -c . "$ORIGINAL") lines, $(date -r "$ORIGINAL" '+%Y-%m-%d %H:%M'))."
    exit 0
fi
test -s "$STATE/Probe.dll" || { echo "Probe.dll is missing in $STATE." >&2; exit 1; }
nothing() { echo "$*; nothing recorded." >&2; exit 1; }
NL='
'
out='' present=0 off=0
for id in $APPS; do
    row=$(app_row "$id") || nothing "Could not read $id in the app registry"
    if [ -z "$row" ]; then row=missing   # the query worked: the app isn't on this TV
    else
        triple "$row" || nothing "$id reads as '$row' in the app registry"
        present=$((present + 1))
        [ "$row" != 'true false false' ] || off=$((off + 1))
    fi
    out="${out}app $id $row$NL"
done
while read -r key type _ <&3; do
    [ -n "$key" ] || continue
    if value=$(vconf_read "$key"); then
        case "$type:$value" in bool:0|bool:1|bool:True|bool:False|string:?*) ;; *) nothing "$key reads as '$value'";; esac
    else
        vconf_unset "$key" || nothing "Could not read $key"
        value=unset   # not on this TV: apply leaves it so
    fi
    out="${out}pref $key $value$NL"
done 3<<EOF
$PREFS
EOF
value=$(preload) || nothing 'Could not read preloadByCountry'
preload_off "$value" >/dev/null || nothing "preloadByCountry reads as '$value'"
out="${out}preload - $value$NL"
while read -r unit marker <&3; do
    [ -n "$unit" ] || continue
    if [ -e "$MARKERS/$marker" ]; then m=present; else m=absent; fi
    state=$(systemctl is-active "$unit")   # exits non-zero for anything but active, so the word is what counts
    case "$state" in ''|*[!a-z-]*) nothing "$unit reads as '$state'";; esac
    out="${out}stop $unit $marker $m $state$NL"
done 3<<EOF
$STOPS
EOF
value=$(main_operation)
plain "$value" || nothing 'Could not read the Home values'
[ "$value" != "$FRAME_TV" ] || nothing "Home already opens Frame TV, so these are not the TV's own values (point Home back first)"
out="${out}home main $value$NL"
for key in $HOME_KEYS; do
    # Empty on some firmware: recorded empty, and restore puts it back empty.
    value=$(vconf_read "$key") && { [ -z "$value" ] || plain "$value"; } || nothing "Could not read the Home values ($key)"
    [ "$value" != "$FRAME_TV" ] || nothing "Home already opens Frame TV ($key), so these are not the TV's own values"
    out="${out}home $key $value$NL"
done
[ "$present" = 0 ] || [ "$off" != "$present" ] ||
    nothing "Every app on the list is already off, so these are not the TV's own values"
# Into place only when complete: an interrupted run leaves no original.txt.
tmp=$ORIGINAL.tmp
printf '%s' "$out" > "$tmp" && chmod 600 "$tmp" && mv "$tmp" "$ORIGINAL" ||
    { rm -f "$tmp"; nothing "Could not write $ORIGINAL"; }
echo "Recorded the original values in $ORIGINAL:"
cat "$ORIGINAL"
