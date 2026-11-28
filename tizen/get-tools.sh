#!/bin/zsh
# Fetches the parts of Samsung's Tizen tools that signing needs into tizen-studio/ (once). Samsung's own installer
# stops on a Mac without Rosetta, since it brings an Intel Java; these packages run on any Java 17.
# Also .NET 6 into dotnet/, for the small service beside Frame TV (tizen/service/).
# Everything is unpacked beside tizen-studio/ and moved into place only when all of it has been fetched, so an
# interrupted run leaves nothing that looks finished. (TIZEN_REPO and DOTNET_INSTALL_URL: where it fetches from, for
# tools/tests/test_aug1793.py's fake server on 127.0.0.1.)
set -e
R=${0:A:h:h}
S=$R/tizen-studio
REPO=${TIZEN_REPO:-https://download.tizen.org/sdk/tizenstudio/official}

if [[ ! -x $R/dotnet/dotnet ]]; then
  echo "Fetching .NET 6..."
  D=$(mktemp -d)
  # The service is optional: when .NET doesn't come, the Tizen tools below are still fetched.
  if curl -fsSL ${DOTNET_INSTALL_URL:-https://dot.net/v1/dotnet-install.sh} -o $D/dotnet-install.sh &&
     bash $D/dotnet-install.sh --channel 6.0 --install-dir $R/dotnet --no-path; then :
  else
    rm -rf $R/dotnet
    echo "Warning: .NET 6 didn't come, so there is no FrameTVService.tpk (the TV tab shows less). Run this again for it."
  fi
  rm -rf $D
fi
# sdk.info is written last: without it a folder from an interrupted run (an older version of this script copied
# straight into it) isn't taken for finished.
[[ -x $S/tools/ide/bin/tizen && -e $S/sdk.info ]] && { echo "The Tizen tools are already in $S."; exit 0; }

JDK=
if whence -p brew >/dev/null; then JDK=$(brew --prefix openjdk@17)/libexec/openjdk.jdk; fi
[[ -x $JDK/Contents/Home/bin/java ]] || { echo "This needs Java 17: run \`brew install openjdk@17\` (https://brew.sh) and try again."; exit 1; }

W=$(mktemp -d)
curl -fsS "$REPO/pkg_list_macos-64" -o $W/list
N=$S.new   # everything is put together here and moved to tizen-studio/ at the very end
rm -rf $N
mkdir -p $N
trap 'rm -rf $W $N' EXIT
trap 'exit 1' INT TERM HUP   # so the line above runs on Ctrl-C too
for PKG in new-common-cli certificate-generator sdk-utils sdk-utils-core; do
  # Each package is a paragraph in the list, with its path and checksum.
  LINE=($(awk -v p="$PKG" 'BEGIN { RS = ""; FS = "\n" } $1 ~ "^Package : " p "$" {
    for (i = 1; i <= NF; i++) { split($i, f, " : "); if (f[1] == "Path") a = f[2]; if (f[1] == "SHA256") b = f[2] }
    print a, b }' $W/list))
  [[ -n $LINE[1] ]] || { echo "$PKG isn't in Samsung's package list."; exit 1; }
  echo "Fetching $PKG..."
  curl -fsS "$REPO$LINE[1]" -o $W/$PKG.zip
  [[ $(shasum -a 256 $W/$PKG.zip | cut -d' ' -f1) == $LINE[2] ]] || { echo "$PKG didn't match its checksum."; exit 1; }
  unzip -qo $W/$PKG.zip 'data/*' -d $W/$PKG
  cp -R $W/$PKG/data/. $N/
done
print -l "TIZEN_SDK_INSTALLED_PATH=$S" "TIZEN_SDK_DATA_PATH=$R/tizen-studio-data" "JDK_PATH=$JDK" > $N/sdk.info
chmod +x $N/tools/ide/bin/tizen $N/tools/ide/bin/tizen.sh
rm -rf $S   # whatever is there is what an interrupted run (or an older version of this script) left
mv $N $S
$S/tools/ide/bin/tizen version
echo "Done: the Tizen tools are in tizen-studio/."
