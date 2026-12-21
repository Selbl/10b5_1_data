#!/bin/zsh
# Install (or reinstall) the weekly and quarterly launchd jobs for the clone this script is in.
#   scripts/launchd/install.sh "Name email@example.com"
# The user agent goes only into ~/Library/LaunchAgents/org.tenb51.quarterly.plist, never the repo.
# macOS does not let launchd jobs read ~/Desktop, ~/Documents or ~/Downloads: run this from a
# clone elsewhere (docs/automation.md).
set -euo pipefail
ua=${1:-}
if [[ $ua != *@*.* ]]; then
  echo 'usage: scripts/launchd/install.sh "Name email@example.com"' >&2
  exit 2
fi
repo=${0:A:h:h:h}
case $repo in
  $HOME/Desktop/*|$HOME/Documents/*|$HOME/Downloads/*)
    echo "$repo is in a folder macOS hides from launchd jobs; clone the repo elsewhere" >&2
    exit 2
    ;;
esac
[[ -x $repo/.venv/bin/10b5 ]] || { echo "no .venv in $repo: python3 -m venv .venv && .venv/bin/pip install -e ." >&2; exit 2; }
esc() { print -r -- "$1" | sed -e 's/[&#\\]/\\&/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
mkdir -p ~/Library/LaunchAgents ~/Library/Logs
for job in weekly quarterly; do
  dest=~/Library/LaunchAgents/org.tenb51.$job.plist
  launchctl bootout gui/$(id -u)/org.tenb51.$job 2>/dev/null || true
  sed -e "s#@REPO@#$(esc $repo)#g" -e "s#@HOME@#$(esc $HOME)#g" -e "s#@USER_AGENT@#$(esc $ua)#g" \
    $repo/scripts/launchd/org.tenb51.$job.plist >$dest
  if grep -qE '@(REPO|HOME|USER_AGENT)@' $dest; then echo "placeholder left in $dest" >&2; exit 1; fi
  plutil -lint -s $dest
  launchctl bootstrap gui/$(id -u) $dest
  echo "installed org.tenb51.$job -> $repo"
done
