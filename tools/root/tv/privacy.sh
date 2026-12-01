# Registry records, preferences and stop markers: apply | restore | status. (frame.sh comes in front of this.)
# apply changes what today's lists name, and only where original.txt has a usable value for it; restore and status
# go through what original.txt recorded, so an entry since taken off a list is still put back. A record that
# someone else changed in between is left alone and counted as SKIPPED; a write that fails or doesn't read back, or a
# restore that leaves our value for want of a usable record, is NOT OK, and the rest still runs.
action=${1:-status}
case "$action" in apply|restore|status) ;; *) echo 'Use apply, restore or status.' >&2; exit 1;; esac
test -s "$ORIGINAL" || { echo 'No original values recorded; run apply through root.sh.' >&2; exit 1; }
OFF='true false false'
# What restore can't put back while our value is there is NOT OK; apply only leaves things alone.
ours() { [ "$action" = restore ] && echo "$1"; }

# Statements in one transaction, only on a database that passes its check before, and checked again after.
db_write() {   # $1: database, $2: statements
    [ "$(sqlite3 -readonly "$1" 'PRAGMA quick_check;')" = ok ] || { bad "$1 failed its check; not written"; return 1; }
    printf 'BEGIN IMMEDIATE; %s COMMIT;\n' "$2" | sqlite3 -bail "$1" || { bad "writing $1 failed"; return 1; }
    [ "$(sqlite3 -readonly "$1" 'PRAGMA quick_check;')" = ok ] || { bad "$1 failed its check after writing"; return 1; }
}

# Status lists a record that is neither ours nor the original; apply and restore leave it and count it.
odd() {   # $1: app, $2: how it reads, $3: why it is left
    if [ "$action" = status ]; then other="$other $1($2)"; else skip "$1: $3 ($2); left as it is"; fi
}

# One app: reads it, says why it is left, or adds its UPDATE (and returns 0).
app_queue() {   # $1: app
    now=$(app_row "$1") || { bad "could not read $1 in the app registry"; now=unreadable; return 1; }
    if [ -n "$now" ] && ! triple "$now"; then
        if [ "$action" = status ]; then other="$other $1($now)"; else bad "$1 reads as '$now'"; fi
        return 1
    fi
    if [ "$was" != missing ] && ! triple "$was"; then
        if [ "$action" = status ]; then other="$other $1($now)"; else unusable "$1" "$was" "$now" "$(ours "$OFF")"; fi
        return 1
    fi
    if [ -z "$now" ]; then [ "$was" = missing ] || echo "$1: not on this TV"; return 1; fi
    if [ "$was" = missing ]; then odd "$1" "$now" 'not on this TV when recorded'; return 1; fi
    if [ "$now" != "$OFF" ] && [ "$now" != "$was" ]; then odd "$1" "$now" 'changed by someone else'; return 1; fi
    [ "$action" != status ] && [ "$now" != "$to" ] || return 1
    set -- "$1" $now $to
    sql="$sql UPDATE package_app_info SET app_disable='$5',app_onboot='$6',app_autorestart='$7'
         WHERE app_id='$1' AND app_disable IS '$2' AND app_onboot IS '$3' AND app_autorestart IS '$4';"
}

count() {   # $1: how the app reads, $2: its recorded value
    if [ "$1" = "$OFF" ]; then off=$((off + 1))
    elif [ "$1" = "$2" ] || { [ -z "$1" ] && [ "$2" = missing ]; }; then orig=$((orig + 1)); fi
}

apps() {
    if [ "$action" = apply ]; then ids=$APPS; else ids=$(recorded app | sed -n 's/^\([A-Za-z0-9_.@:-]*\) .*/\1/p'); fi
    sql='' todo='' other='' off=0 orig=0
    for id in $ids; do
        was=$(original app "$id")
        if [ "$action" = apply ]; then to=$OFF; else to=$was; fi
        if app_queue "$id"; then todo="$todo $id"; else count "$now" "$was"; fi
    done
    [ -z "$sql" ] || db_write "$REGISTRY" "$sql"
    # What was written has to read back as written.
    for id in $todo; do
        was=$(original app "$id")
        if [ "$action" = apply ]; then to=$OFF; else to=$was; fi
        now=$(app_row "$id") || now=unreadable
        [ "$now" = "$to" ] || bad "$id reads '$now' after writing, not '$to'"
        count "$now" "$was"
    done
    echo "apps: $off off, $orig as originally${other:+, changed by someone else:$other}"
    [ -z "$other" ] || fail=1
}

# A preference set and read back, only when original.txt has a usable value for it. One recorded as unset was not
# on this TV: apply leaves it so (vconftool has no way back to unset that we can rely on), and restore has nothing.
pref_put() {   # $1: key, $2: type, $3: the recorded value, $4: the value to write (default: the recorded one)
    was=$3
    if [ "$was" = unset ]; then
        if vconf_unset "$1"; then echo "$1: not on this TV"
        elif [ "$action" = apply ]; then skip "$1: not on this TV when recorded; left as it is"; fi
        return
    fi
    [ "$2" != bool ] || was=$(bool01 "$was")
    case "$2:$was" in bool:0|bool:1|string:?*|int:?*|double:?*) ;;
        *) # Our value is the one on PREFS; True/False count as 1/0 there, whatever type vconftool showed.
           pref_off=$(printf '%s\n' "$PREFS" | sed -n "s#^$1 [^ ]* ##p")
           now=$(vconf_value "$1")
           case "$pref_off" in 0|1) now=$(bool01 "$now");; esac
           unusable "$1" "$3" "$now" "$(ours "$pref_off")"; return;;
    esac
    set -- "$1" "$2" "${4:-$was}"
    vconftool set -f -t "$2" "$1" "$3" >/dev/null || { bad "writing $1 failed"; return; }
    got=$(vconf_value "$1")
    [ "$2" != bool ] || got=$(bool01 "$got")
    [ "$got" = "$3" ] || bad "$1 reads '$got' after writing, not '$3'"
}

prefs() {
    if [ "$action" = apply ]; then
        while read -r key type off_value <&3; do
            [ -n "$key" ] && pref_put "$key" "$type" "$(original pref "$key")" "$off_value"
        done 3<<EOF
$PREFS
EOF
    else
        while read -r key was <&3; do
            [ -n "$key" ] || continue
            vconf_key "$key" || { skip "pref '$key': not a preference; left as it is"; continue; }
            if [ "$was" = unset ]; then pref_put "$key" - unset; continue; fi
            type=$(vconf_type "$key") || { bad "could not read the type of $key"; continue; }
            pref_put "$key" "$type" "$was"
        done 3<<EOF
$(recorded pref)
EOF
    fi
    was=$(original preload -)
    now=$(preload) || { bad 'could not read preloadByCountry'; return; }
    off_value=$(preload_off "$was") || { unusable preloadByCountry "$was" "$now" "$(ours "$(preload_off "$now")")"; return; }
    if [ "$action" = apply ]; then want=$off_value; else want=$was; fi
    [ "$now" != "$want" ] || return 0
    case "$want" in json:*) value="json('${want#json:}')";; *) value="'$want'";; esac
    db_write "$WAS" "UPDATE WASConfigTable SET value=json_set(value,'\$.rsp.preloadByCountry',$value)
        WHERE name='RESERVED_18' AND json_valid(value);" || return
    now=$(preload)
    [ "$now" = "$want" ] || bad "preloadByCountry reads '$now' after writing, not '$want'"
}

stops() {
    if [ "$action" = apply ]; then
        while read -r unit marker <&3; do
            [ -n "$unit" ] || continue
            path=$MARKERS/$marker
            case "$(original stop "$unit")" in "$marker present "?*|"$marker absent "?*) ;;
                *) skip "$unit: no usable original recorded; no marker made"; continue;; esac
            # Only Samsung's own negated condition for exactly this file counts.
            systemctl cat "$unit" 2>/dev/null | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' | grep -Fqx "ConditionPathExists=!$path" ||
                { skip "$unit: no stop condition for $path; not stopped"; continue; }
            touch "$path" && [ -e "$path" ] || { bad "could not make $path"; continue; }
            systemctl stop --no-block "$unit" || bad "could not stop $unit"
        done 3<<EOF
$STOPS
EOF
    else
        while read -r unit marker was state <&3; do
            [ -n "$unit" ] || continue
            plain "$unit" && plain "$marker" || { skip "stop '$unit $marker': not a unit and marker; left as it is"; continue; }
            path=$MARKERS/$marker
            case "$was" in
                absent) rm -f "$path"; [ ! -e "$path" ] || { bad "could not remove $path"; continue; };;
                present) ;;   # there before apply: left
                *) if [ -e "$path" ]; then m=present; else m=absent; fi
                   unusable "$unit" "$was" "marker $m" "$(ours 'marker present')"; continue;;
            esac
            systemctl reset-failed "$unit" >/dev/null 2>&1 || :
            [ "$state" = active ] || continue
            if systemctl cat "$unit" >/dev/null 2>&1; then systemctl start --no-block "$unit" || bad "could not start $unit"
            else echo "$unit: not on this TV"; fi
        done 3<<EOF
$(recorded stop)
EOF
    fi
}

case "$action" in
apply|restore) record_check 'app ' 'pref ' 'preload - ' 'stop '; apps; prefs; stops;;
status) apps;;
esac
while read -r key _ <&3; do [ -n "$key" ] && echo "pref $key: $(vconf_value "$key")"; done 3<<EOF
$(recorded pref)
EOF
echo "preloadByCountry: $(preload)"
while read -r unit marker _ <&3; do
    plain "$unit" && plain "$marker" || continue
    if [ -e "$MARKERS/$marker" ]; then m=marker; else m='no marker'; fi
    echo "stop $unit: $m, $(systemctl is-active "$unit")"
done 3<<EOF
$(recorded stop)
EOF
finish "privacy $action"
