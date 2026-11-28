#!/bin/zsh
# Fetches the parts of Samsung's Tizen tools that signing needs into tizen-studio/ (once). Samsung's own installer
# stops on a Mac without Rosetta, since it brings an Intel Java; these packages run on any Java 17.
# Also .NET 6 into dotnet/, for the small service beside Frame TV (tizen/service/).
# Everything is unpacked beside tizen-studio/ and dotnet/ and moved into place only when all of it has been fetched, so
# an interrupted run leaves nothing that looks finished. What is fetched, and its checksum, is pinned below: a file
# that has changed on the server is refused, whatever the server's own list says (AUG-1794).
# TIZEN_REPO and DOTNET_INSTALL_URL: another address for the same packages and the .NET archive (tools/tests use a
# fake server on 127.0.0.1); the pinned paths and checksums still apply. TIZEN_PINS_FILE is for tools/tests only: a
# file of "name path sha256" lines checked in place of the pins below, for the tests' own fake packages.
set -e
R=${0:A:h:h}
S=$R/tizen-studio

# .NET 6's last SDK, from Microsoft's releases.json for 6.0. tools/root/root.sh pins the same (tools/tests/test_aug1794.py).
DOTNET_ARM64=https://builds.dotnet.microsoft.com/dotnet/Sdk/6.0.428/dotnet-sdk-6.0.428-osx-arm64.tar.gz
DOTNET_ARM64_SHA512=b60e74b56efc5bdb05be9c954bca6fddbc6baa79213b120fd803c75252c54cf4a6f45255b532c18ceae8c4c1c2a60d2702309156f9ab1436bd71f68947c37215
DOTNET_X64=https://builds.dotnet.microsoft.com/dotnet/Sdk/6.0.428/dotnet-sdk-6.0.428-osx-x64.tar.gz
DOTNET_X64_SHA512=ffd6d342cc700cad4fe8fd6a29896d55f8bd7f687f5c2ef9ae68449c3c1cee4897d2318505075bab2a92538e0db8605df13559923d861d9123ba59c5fb0e5bd2
# The four packages: name, path and SHA-256, from Samsung's pkg_list_macos-64 of 27 November 2026.
TIZEN_SERVER=https://download.tizen.org/sdk/tizenstudio/official
TIZEN_PACKAGES=(
  new-common-cli /binary/new-common-cli_2.5.107_macos-64.zip dbc373fa7294ab747623f10660360069caca6f952f269615a8f43494e5868d95
  certificate-generator /binary/certificate-generator_0.1.4_macos-64.zip ca9e2c04423192e5cf42214c480c439af17999d6ff3331426937c39874e3a357
  sdk-utils /binary/sdk-utils_0.2.26_macos-64.zip 975c317a400016e270cc6a9e64d0bc58471ee31f899a7d1e437efe4973099b2f
  sdk-utils-core /binary/sdk-utils-core_0.2.26_macos-64.zip 526809359ad8eb327362d651c550598276736e641ad88ef74da8a5ddff9534b0
)

T= DN= W= N=
trap 'rm -rf $T $DN $W $N' EXIT
trap 'exit 1' INT TERM HUP   # so the line above runs on Ctrl-C too

if [[ ! -x $R/dotnet/dotnet ]]; then
  echo "Fetching .NET 6..."
  if [[ $(uname -m) == arm64 ]]; then URL=$DOTNET_ARM64 SUM=$DOTNET_ARM64_SHA512; else URL=$DOTNET_X64 SUM=$DOTNET_X64_SHA512; fi
  T=$(mktemp -d) DN=$R/dotnet.new
  rm -rf $DN
  mkdir $DN
  # Unpacked only once it matches its checksum. The service is optional: when .NET doesn't come, the Tizen tools below
  # are still fetched.
  if curl -fsSL --proto-redir '=https' "${DOTNET_INSTALL_URL:-$URL}" -o $T/sdk.tar.gz &&
     { [[ $(shasum -a 512 $T/sdk.tar.gz | cut -d' ' -f1) == $SUM ]] || { echo ".NET 6 didn't match its checksum."; false; } } &&
     tar -xzf $T/sdk.tar.gz -C $DN && [[ -x $DN/dotnet ]]; then
    rm -rf $R/dotnet
    mv $DN $R/dotnet
  else
    echo "Warning: .NET 6 didn't come, so there is no FrameTVService.tpk (the TV tab shows less). Run this again for it."
  fi
  rm -rf $T $DN
fi
# sdk.info is written last: without it a folder from an interrupted run (an older version of this script copied
# straight into it) isn't taken for finished.
[[ -x $S/tools/ide/bin/tizen && -e $S/sdk.info ]] && { echo "The Tizen tools are already in $S."; exit 0; }

JDK=
if whence -p brew >/dev/null; then JDK=$(brew --prefix openjdk@17)/libexec/openjdk.jdk; fi
[[ -x $JDK/Contents/Home/bin/java ]] || { echo "This needs Java 17: run \`brew install openjdk@17\` (https://brew.sh) and try again."; exit 1; }

W=$(mktemp -d)
N=$S.new   # everything is put together here and moved to tizen-studio/ at the very end
rm -rf $N
mkdir -p $N
PKGS=($TIZEN_PACKAGES)
if [[ -n $TIZEN_PINS_FILE ]]; then
  echo "Warning: the packages are checked against $TIZEN_PINS_FILE, not the pins in this script (for tools/tests only)."
  PKGS=($(<$TIZEN_PINS_FILE))
fi
for PKG P SUM in $PKGS; do
  echo "Fetching $PKG..."
  curl -fsS "${TIZEN_REPO:-$TIZEN_SERVER}$P" -o $W/$PKG.zip
  [[ $(shasum -a 256 $W/$PKG.zip | cut -d' ' -f1) == $SUM ]] || { echo "$PKG didn't match its checksum."; exit 1; }
  unzip -qo $W/$PKG.zip 'data/*' -d $W/$PKG
  cp -R $W/$PKG/data/. $N/
done
print -l "TIZEN_SDK_INSTALLED_PATH=$S" "TIZEN_SDK_DATA_PATH=$R/tizen-studio-data" "JDK_PATH=$JDK" > $N/sdk.info
chmod +x $N/tools/ide/bin/tizen $N/tools/ide/bin/tizen.sh
rm -rf $S   # whatever is there is what an interrupted run (or an older version of this script) left
mv $N $S
$S/tools/ide/bin/tizen version
echo "Done: the Tizen tools are in tizen-studio/."
