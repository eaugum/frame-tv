# The Home button: apply (Frame TV) | restore (the recorded original) | status. (frame.sh comes in front of this.)
# Samsung's app_operation_set_current_app, through Probe.dll, points the main operation at the app; on the tested
# firmware that also moves startup_appid and booting_appid_backup, which restore puts back too. restore goes through
# the keys original.txt recorded (an empty one goes back empty); without a usable value an item is left as it is:
# SKIPPED, or NOT OK when that leaves Frame TV there.
action=${1:-status}
case "$action" in apply|restore|status) ;; *) echo 'Use apply, restore or status.' >&2; exit 1;; esac
test -s "$ORIGINAL" && test -s "$STATE/Probe.dll" || { echo 'Run apply through root.sh first.' >&2; exit 1; }
was_main=$(original home main)
# Frame TV itself as the original means it was recorded after the change: it can't be put back from that.
usable_home() { plain "$1" && [ "$1" != "$FRAME_TV" ]; }
[ "$action" = status ] || record_check 'home main ' 'home db/'
case "$action" in
apply)
    now=$(main_operation)
    if ! usable_home "$was_main"; then unusable Home "$was_main"
    elif ! row=$(app_row "$FRAME_TV") || [ "${row%% *}" != false ]; then
        bad "$FRAME_TV isn't installed (or is turned off); Home left alone."
    elif [ -z "$now" ]; then bad 'Could not read Home.'
    elif [ "$now" != "$was_main" ] && [ "$now" != "$FRAME_TV" ]; then
        skip "Home is '$now', neither the original '$was_main' nor Frame TV; left alone."
    else
        /usr/bin/dotnet "$STATE/Probe.dll" set-home "$FRAME_TV" >/dev/null || bad "set-home $FRAME_TV failed"
        vconftool set -f -t string db/appfw/home_appid "$FRAME_TV" >/dev/null || bad 'writing db/appfw/home_appid failed'
        now=$(main_operation)
        [ "$now" = "$FRAME_TV" ] || bad "Home reads '$now' after setting it, not $FRAME_TV"
        now=$(vconf_value db/appfw/home_appid)
        [ "$now" = "$FRAME_TV" ] || bad "db/appfw/home_appid reads '$now' after writing, not $FRAME_TV"
    fi;;
restore)
    if usable_home "$was_main"; then
        /usr/bin/dotnet "$STATE/Probe.dll" set-home "$was_main" >/dev/null || bad "set-home $was_main failed"
        now=$(main_operation)
        [ "$now" = "$was_main" ] || bad "Home reads '$now' after setting it, not $was_main"
    else
        unusable Home "$was_main" "$(main_operation)" "$FRAME_TV"
    fi
    while read -r key value <&3; do
        [ -n "$key" ] && [ "$key" != main ] || continue
        vconf_key "$key" || { skip "home '$key': not a key; left as it is"; continue; }
        now=$(vconf_value "$key")
        if [ -z "$value" ] || usable_home "$value"; then
            vconftool set -f -t string "$key" "$value" >/dev/null || { bad "writing $key failed"; continue; }
            now=$(vconf_value "$key")
            [ "$now" = "$value" ] || bad "$key reads '$now' after writing, not '$value'"
        else
            unusable "$key" "$value" "$now" "$FRAME_TV"
        fi
    done 3<<EOF
$(recorded home)
EOF
    ;;
esac
echo "home main operation: $(main_operation)"
for key in $HOME_KEYS; do echo "home $key: $(vconf_value "$key")"; done
finish "home $action"
