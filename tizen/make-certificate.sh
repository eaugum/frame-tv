#!/bin/zsh
# Makes your own Tizen author certificate and the security profile that signs Frame TV (once).
# tizen/make-certificate.sh [profile]   (without a name the profile is frametv)
set -e
umask 077   # the certificate, its folder and profiles.xml are for you alone
R=${0:A:h:h}
T=$R/tizen-studio/tools/ide/bin/tizen
P=${1:-frametv}
K=$R/tizen-studio-data/keystore/author/$P.p12
[[ -x $T ]] || { echo "The Tizen tools aren't there: run tizen/get-tools.sh first."; exit 1; }
[[ ! -e $K ]] || { echo "$K already exists. Keep it: updates must be signed with it."; exit 1; }
read "WHO?Your name, for the certificate: "
[[ -n $WHO ]] || { echo "The certificate needs a name."; exit 1; }
# -r and an empty IFS: the password is exactly what you type (backslashes and spaces included)
IFS= read -rs "PW?Choose a password for the certificate (at least 8 characters): "; echo
IFS= read -rs "PW2?Repeat the password: "; echo
(( ${#PW} >= 8 )) || { echo "The password has to be at least 8 characters."; exit 1; }
# tizen's own launcher wraps each argument in single quotes and evals the line, so a ' would break the command
[[ $PW != *\'* ]] || { echo "The password can't contain a ' (the Tizen tool can't take it). Choose another."; exit 1; }
[[ "$PW" == "$PW2" ]] || { echo "The passwords didn't match."; exit 1; }
$T cli-config "default.profiles.path=$R/tizen-studio-data/profile/profiles.xml"
# Tizen's CLI documents the password only as -p <password> (no file, stdin or environment form), so it is in this
# command's arguments for as long as the two commands run. Nothing here echoes it or turns on tracing.
$T certificate -a $P -p "$PW" -n "$WHO" -f $P
chmod 600 $K
$T security-profiles add -f -n $P -a $K -p "$PW" -A
unset PW PW2
echo "Done: the profile $P is ready. Keep $K and the password safe."
