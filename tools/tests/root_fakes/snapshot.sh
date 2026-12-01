# Fake quiet-tizen recipes/snapshot.sh: makes the backup folder root.sh looks for. Run by the fake tv.py like any
# script, so its TV path is redirected too.
mkdir -p "/opt/usr/share/quiet-tizen-backups/$1" && echo "Snapshot $1 (fake)."
