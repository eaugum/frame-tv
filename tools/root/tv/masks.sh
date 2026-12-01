# Step C: apply | restore | status. Four services that systemd starts whatever the registry says; their units have no
# stop condition and /etc is read-only, so the masks live in /run and every restart (not standby) undoes them. apply
# records each unit's state in $MASKED before it masks it (not again while it is masked, so a second apply keeps the
# first); restore unmasks what is masked and starts a unit only if it was active then. A unit this TV doesn't have is
# left alone.
# Left running on purpose: mirroring-recognition-manager (Smart View; Frame Art uses 8001/8002) and user-presence
# (stopping it after a restart was followed by the tested Frame dropping off Wi-Fi). (frame.sh comes in front.)
action=${1:-status}
case "$action" in apply|restore|status) ;; *) echo 'Use apply, restore or status.' >&2; exit 1;; esac
# is-enabled prints nothing for a unit the TV doesn't have (and masked-runtime for one we masked).
on_tv() { [ -n "$(systemctl is-enabled "$1" 2>/dev/null)" ]; }
was_state() {   # what $MASKED says unit $1 was before apply masked it
    [ -f "$MASKED" ] || return 0
    while read -r unit state; do [ "$unit" != "$1" ] || { echo "$state"; return 0; }; done < "$MASKED"
}
NL='
'
case "$action" in
apply)
    out=''
    for u in $MASKS; do
        e=$(systemctl is-enabled "$u" 2>/dev/null)
        if [ "$e" = masked-runtime ]; then state=$(was_state "$u"); elif [ -n "$e" ]; then state=$(systemctl is-active "$u"); else state=''; fi
        [ -z "$state" ] || out="$out$u $state$NL"
    done
    if [ -f "$MASKED" ]; then   # a unit since taken off the list keeps its line while it is still masked
        while read -r unit state; do
            case " $MASKS " in *" $unit "*) continue;; esac
            [ "$(systemctl is-enabled "$unit" 2>/dev/null)" != masked-runtime ] || out="$out$unit $state$NL"
        done < "$MASKED"
    fi
    mkdir -p "$STATE" && chmod 700 "$STATE" && printf '%s' "$out" > "$MASKED.tmp" && mv "$MASKED.tmp" "$MASKED" ||
        { bad "could not record the units' state in $MASKED; nothing masked"; MASKS=''; }
    for u in $MASKS; do
        on_tv "$u" || { echo "$u: not on this TV"; continue; }
        systemctl mask --runtime "$u" >/dev/null 2>&1 || bad "mask failed: $u"
        systemctl stop --no-block "$u" || bad "stop failed: $u"
    done
    i=0
    while [ $i -lt 15 ]; do
        busy=0
        for u in $MASKS; do [ "$(systemctl is-active "$u")" = inactive ] || busy=1; done
        [ $busy = 0 ] && break
        sleep 1; i=$((i + 1))
    done;;
restore)
    units=$MASKS
    if [ -f "$MASKED" ]; then
        while read -r unit _; do case " $units " in *" $unit "*) ;; *) ! plain "$unit" || units="$units $unit";; esac; done < "$MASKED"
    fi
    for u in $units; do
        e=$(systemctl is-enabled "$u" 2>/dev/null)
        case "$e" in
            '') echo "$u: not on this TV"; continue;;
            masked) skip "$u is masked for good, not by this script; left as it is"; continue;;
            masked-runtime) ;;
            *) continue;;   # not masked: a restart took the mask, and systemd did what it does
        esac
        systemctl unmask --runtime "$u" >/dev/null 2>&1 || { bad "unmask failed: $u"; continue; }
        e=$(systemctl is-enabled "$u" 2>/dev/null)
        [ "$e" != masked-runtime ] || { bad "$u is still masked"; continue; }
        [ -n "$e" ] || { echo "$u: not on this TV"; continue; }
        # Not recorded: masked by an earlier version, which didn't record; a restart would start it.
        case "$(was_state "$u")" in active|'') systemctl start --no-block "$u" || bad "start failed: $u";; esac
    done;;
esac
echo "uptime: $(cut -d' ' -f1 /proc/uptime) s"
for u in $MASKS; do
    a=$(systemctl is-active "$u"); e=$(systemctl is-enabled "$u" 2>/dev/null)
    [ -n "$e" ] || { echo "mask $u: not on this TV"; continue; }
    echo "mask $u: $a, $e"
    if [ "$action" = apply ] && { [ "$a" != inactive ] || [ "$e" != masked-runtime ]; }; then bad "$u is $a, $e"; fi
done
if [ "$action" = status ]; then
    for u in $MASKS; do
        e=$(systemctl is-enabled "$u" 2>/dev/null)
        [ -z "$e" ] || [ "$e" = masked-runtime ] || { echo 'Step C is off (the TV restarted): press Apply everything.'; break; }
    done
fi
finish "masks $action"
