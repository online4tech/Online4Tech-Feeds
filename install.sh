#!/bin/sh
# Online4Tech Feeds - quick installer (telnet one-liner)
# curl -sk URL/install.sh | sh      (or wget -qO- --no-check-certificate URL/install.sh | sh)

REPO="Online4Tech-Feeds"
RAW="https://raw.githubusercontent.com/online4tech/$REPO/main"
PKG="enigma2-plugin-extensions-online4techfeeds"
FALLBACK_VER="1.0.23"
DEV="Online4Tech - Ahmed Romeh"
PHONE="+20 100 669 9169"
TG="t.me/Online4tech"

G='\033[1;32m'; C='\033[1;36m'; Y='\033[1;33m'; R='\033[1;31m'; N='\033[0m'
line() { printf "${C}==============================================${N}\n"; }
row()  { printf "${Y}%-10s${N}: %s\n" "$1" "$2"; }
fail() { printf "${R}[ERROR]${N} %s\n" "$1"; exit 1; }

fetch() { # url out
    if command -v curl >/dev/null 2>&1; then curl -sfkL "$1" -o "$2"
    else wget -q --no-check-certificate -O "$2" "$1"; fi
}

# ---- device info
MODEL=""
for f in /proc/stb/info/boxtype /proc/stb/info/vumodel /proc/stb/info/model /etc/model; do
    [ -r "$f" ] && MODEL=$(head -n1 "$f" 2>/dev/null) && [ -n "$MODEL" ] && break
done
IMAGE=$(head -n1 /etc/issue.net 2>/dev/null)
[ -z "$IMAGE" ] && IMAGE=$(sed -n 's/^distro=//p' /etc/image-version 2>/dev/null | head -n1)
KERNEL=$(uname -r)
ARCH=$(uname -m)
PY=$( (python3 -V || python -V) 2>&1 | head -n1 )
DREAM=0
if ! command -v opkg >/dev/null 2>&1 && command -v dpkg >/dev/null 2>&1; then DREAM=1; fi

clear 2>/dev/null
line
printf "${G}  Online4Tech Feeds - Installer${N}\n"
line
row "Repo"      "$REPO"
row "Developer" "$DEV"
row "Phone"     "$PHONE"
row "Telegram"  "$TG"
line
row "Model"  "${MODEL:-unknown}"
row "Image"  "${IMAGE:-unknown}"
row "Kernel" "$KERNEL ($ARCH)"
row "Python" "${PY:-not found}"
line

# ---- download
VER=$(fetch "$RAW/Online4TechFeeds/version.txt" /tmp/o4t.ver && tr -d ' \r\n' < /tmp/o4t.ver)
case "$VER" in [0-9]*.[0-9]*.[0-9]*) ;; *) VER="$FALLBACK_VER" ;; esac
rm -f /tmp/o4t.ver
if [ "$DREAM" = 1 ]; then EXT=deb; else EXT=ipk; fi
FILE="/tmp/${PKG}_${VER}_all.$EXT"
printf "Downloading v%s (%s) ... " "$VER" "$EXT"
fetch "$RAW/downloads/${PKG}_${VER}_all.$EXT" "$FILE" && [ -s "$FILE" ] || fail "download failed"
printf "${G}OK${N}\n"

# ---- install
printf "Installing ... "
if [ "$DREAM" = 1 ]; then
    dpkg -i "$FILE" >/tmp/o4t.log 2>&1 || apt-get install -f -y >>/tmp/o4t.log 2>&1
else
    opkg install --force-reinstall --force-overwrite "$FILE" >/tmp/o4t.log 2>&1
fi
RC=$?
rm -f "$FILE"
[ $RC -eq 0 ] || { printf "\n"; tail -n 5 /tmp/o4t.log; fail "install failed"; }
printf "${G}OK${N}\n"
line

# ---- restart GUI after 3 seconds
for i in 3 2 1; do printf "\r${Y}Restarting GUI in %s ...${N} " "$i"; sleep 1; done
printf "\n"
[ -n "$O4T_DRY_RUN" ] && exit 0
if command -v systemctl >/dev/null 2>&1 && systemctl list-units --type=service 2>/dev/null | grep -q enigma2; then
    systemctl restart enigma2
else
    killall -9 enigma2 2>/dev/null || { init 4; sleep 1; init 3; }
fi
