#!/bin/zsh
# Registers an existing certificate as a security profile (also after the folder has moved: the macOS keychain
# remembers the password under the certificate's path). The profile is named after the .p12 file.
# tizen/add-profile.sh [profile]   (without a name: the only certificate in tizen-studio-data/keystore/author/)
set -e
umask 077
R=${0:A:h:h}
T=$R/tizen-studio/tools/ide/bin/tizen
A=$R/tizen-studio-data/keystore/author
P=$1
if [[ -z $P ]]; then
  FILES=($A/*.p12(N))
  (( $#FILES == 1 )) || { echo "Name the profile: tizen/add-profile.sh <name>, with <name>.p12 in $A."; exit 1; }
  P=${FILES[1]:t:r}
fi
[[ -e $A/$P.p12 ]] || { echo "$A/$P.p12 isn't there."; exit 1; }
chmod 600 $A/$P.p12   # only you; the certificate itself isn't touched
# -r and an empty IFS: the password is exactly what you type.
IFS= read -rs "PW?The password you chose for the certificate: "; echo
# Until now the password was read without -r, so a backslash was dropped and spaces at the ends were trimmed, and
# make-certificate.sh gave that version to the certificate. OLD is what that reading makes of what you typed.
OLD=
print -r -- "$PW" | read OLD || true
# Does the certificate open with the password in $1? (openssl is on every Mac; the password goes in the environment)
opens() {
  command -v openssl >/dev/null || return 1
  PWCHECK=$1 openssl pkcs12 -in $A/$P.p12 -noout -passin env:PWCHECK >/dev/null 2>&1
}
if [[ $PW != $OLD ]]; then
  if opens "$PW"; then
    :
  elif opens "$OLD"; then
    echo "The certificate opens with your password as the older script read it (backslashes left out, spaces at the ends removed). Using that."
    PW=$OLD
  else
    echo "Your password has a backslash or a space at an end. The older script read it differently, and a certificate"
    echo "made with it may have been given that reading. I can't tell which this one has."
    echo "  1) as you typed it"
    echo "  2) as the older script read it"
    read -r "CHOICE?Which one? (1 or 2): "
    case $CHOICE in
      1) ;;
      2) PW=$OLD ;;
      *) echo "Choose 1 or 2."; exit 1 ;;
    esac
  fi
fi
[[ $PW != *\'* ]] || echo "Note: a ' in the password may not get through the Tizen tool."
PX=$R/tizen-studio-data/profile/profiles.xml
$T cli-config "default.profiles.path=$PX"
# profiles.xml is put back as it was if the new profile can't be added, so the old one is never lost.
SAVED=$(mktemp -d)
[[ ! -e $PX ]] || cp -p $PX $SAVED/profiles.xml
$T security-profiles remove -n $P >/dev/null 2>&1 || true
# Tizen's CLI documents the password only as -p <password> (no file, stdin or environment form), so it is in this
# command's arguments while it runs. Nothing here echoes it or turns on tracing.
if ! $T security-profiles add -f -n $P -a $A/$P.p12 -p "$PW" -A; then
  if [[ -e $SAVED/profiles.xml ]]; then cp -p $SAVED/profiles.xml $PX; else rm -f $PX; fi
  rm -rf $SAVED
  echo "The profile $P wasn't added, and profiles.xml is as it was."
  exit 1
fi
rm -rf $SAVED
unset PW OLD
$T security-profiles list
