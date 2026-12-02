#!/bin/bash

# Caddy Setup Script for MediaMTX (Rocky Linux 9)
# Provides automatic HTTPS with Let's Encrypt for MediaMTX services

set -e

# >>> caddy_site_functions
# Caddyfile edits that touch only this MediaMTX site (ops #1317). Identical in the Ubuntu and
# Rocky scripts; tests/test_caddy_setup_ops1317.py runs this text and checks both copies match.

# caddy_remove_site SRC DST DOMAIN
# Copies SRC to DST without the site block whose address list is exactly DOMAIN (also
# https://DOMAIN and DOMAIN:443). The block ends where its own braces close, never at the
# first "}" in column 0 and never at the end of the file. Nothing else is touched.
# Returns 0 removed, 3 no such site, 4 DOMAIN shares a block with other addresses,
# 5 braces do not balance. On 3, 4 and 5 DST is not written.
caddy_remove_site() {
    local src="$1" dst="$2" domain="$3" rc=0
    CADDY_SITE="$domain" awk '
    function strip(s) {
        gsub(/"[^"]*"/, "", s); gsub(/`[^`]*`/, "", s)
        sub(/(^|[ \t])#.*/, "", s)
        return s
    }
    function count(s, ch,   t) { t = s; return gsub(ch, "", t) }
    BEGIN { want = tolower(ENVIRON["CADDY_SITE"]); depth = 0; skipping = 0; removed = 0; shared = 0; n = 0 }
    {
        code = strip($0)
        if (skipping) {
            depth += count(code, "\\{") - count(code, "\\}")
            if (depth <= 0) { skipping = 0; depth = 0 }
            next
        }
        if (depth == 0 && code ~ /^[ \t]*[^ \t{}][^{}]*\{[ \t]*$/) {
            head = code; sub(/\{[ \t]*$/, "", head)
            m = split(head, parts, /[ \t,]+/)
            hit = 0; others = 0
            for (i = 1; i <= m; i++) {
                a = tolower(parts[i])
                if (a == "") continue
                sub(/^https:\/\//, "", a); sub(/:443$/, "", a)
                if (a == want) hit = 1; else others = 1
            }
            if (hit && others) shared = 1
            if (hit && !others) {
                if (n > 0 && out[n] ~ /^# MediaMTX (Web Configuration Editor|Configuration)[ \t]*$/) n--
                depth = count(code, "\\{") - count(code, "\\}")
                if (depth > 0) skipping = 1; else depth = 0
                removed++
                next
            }
        }
        depth += count(code, "\\{") - count(code, "\\}")
        if (depth < 0) depth = 0
        out[++n] = $0
    }
    END {
        if (skipping) exit 5
        if (shared) exit 4
        if (!removed) exit 3
        for (i = 1; i <= n; i++) print out[i]
    }' "$src" > "$dst" || rc=$?
    if [ "$rc" -ne 0 ]; then rm -f "$dst"; fi
    return "$rc"
}

# caddy_configure_site CADDYFILE DOMAIN BLOCK
# Adds BLOCK (the site block for DOMAIN) to CADDYFILE. Backs the file up first and sets
# CADDYFILE_BACKUP to the backup. If DOMAIN already has its own block, asks before replacing
# it (answer read from stdin). Returns 0 done, 2 left as it was because the answer was no,
# 1 refused (the Caddyfile is not changed).
caddy_configure_site() {
    local cf="$1" domain="$2" block="$3" tmp rc=0 reply=""
    CADDYFILE_BACKUP=""
    if [[ ! "$domain" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]]; then
        echo "ERROR: '$domain' is not a valid domain name. Caddyfile not changed."
        return 1
    fi
    if [ ! -f "$cf" ]; then
        mkdir -p "$(dirname "$cf")"
        printf '%s\n' "$block" > "$cf"
        echo "✓ New Caddyfile created"
        return 0
    fi
    CADDYFILE_BACKUP="$cf.backup.$(date +%Y%m%d_%H%M%S)"
    cp -p "$cf" "$CADDYFILE_BACKUP"
    echo "✓ Existing Caddyfile backed up to $CADDYFILE_BACKUP"
    tmp=$(mktemp)
    caddy_remove_site "$cf" "$tmp" "$domain" || rc=$?
    case "$rc" in
        0)
            echo "WARNING: $domain already has its own site block in the Caddyfile"
            read -r -p "Replace the block for $domain? Other sites are not touched. [y/N]: " reply || true
            if [[ ! "$reply" =~ ^[Yy]$ ]]; then
                rm -f "$tmp"
                echo "Caddyfile not changed."
                return 2
            fi
            # cat, not mv: keeps the owner and mode Caddy needs to read the file
            cat "$tmp" > "$cf"
            rm -f "$tmp"
            { echo ""; echo "$block"; } >> "$cf"
            echo "✓ Replaced the block for $domain (other sites untouched)"
            ;;
        3)
            rm -f "$tmp"
            { echo ""; echo "$block"; } >> "$cf"
            echo "✓ Added $domain to the Caddyfile (other sites untouched)"
            ;;
        4)
            rm -f "$tmp"
            echo "ERROR: $domain sits in a site block together with other addresses."
            echo "This script will not edit that block. Caddyfile not changed."
            echo "Edit /etc/caddy/Caddyfile by hand, then run this script again."
            return 1
            ;;
        *)
            rm -f "$tmp"
            echo "ERROR: could not read the Caddyfile structure (braces do not balance)."
            echo "Caddyfile not changed. Backup: $CADDYFILE_BACKUP"
            return 1
            ;;
    esac
    return 0
}

# caddy_validate_or_restore CADDYFILE BACKUP
# Runs caddy validate. If it fails, puts BACKUP back and returns 1. Run it before any restart.
caddy_validate_or_restore() {
    local cf="$1" backup="$2" out
    if out=$(caddy validate --config "$cf" --adapter caddyfile 2>&1); then
        echo "✓ Caddyfile is valid"
        return 0
    fi
    echo "ERROR: Caddyfile validation failed:"
    echo "$out" | tail -n 15
    if [ -n "$backup" ] && [ -f "$backup" ]; then
        cat "$backup" > "$cf"
        echo "✓ Restored your previous Caddyfile from $backup. Caddy was not restarted."
    fi
    return 1
}
# <<< caddy_site_functions

# >>> editor_local_only
# Once HTTPS through Caddy works, the web editor has no reason to listen on every address, so this
# moves it to 127.0.0.1 and closes port 5000 in firewalld (ops #1510; the Ubuntu script does the same
# with ufw, ops #1505). It changes nothing on its own authority:
#  - a WEB_IP the admin already set is kept (Caddy reaches the editor on localhost);
#  - no settings file means an editor that does not read it yet (it is created at the first start of
#    the current editor), so nothing is written;
#  - HTTPS through Caddy must answer before and after, and the editor must really listen on 127.0.0.1:
#    otherwise the line is taken out again and the firewall is left alone;
#  - only the plain "5000/tcp" port of the public zone is removed, never a rich rule or a rule that
#    names a source address.
# It never returns an error to the caller: the Caddy setup is finished either way.
EDITOR_SETTINGS="${EDITOR_SETTINGS:-/etc/mediamtxmanager/config}"
EDITOR_UNIT_FILE="${EDITOR_UNIT_FILE:-/etc/systemd/system/mediamtx-webeditor.service}"
EDITOR_LOCAL_MARK="# Set by the Caddy setup script: Caddy runs on this server, so the web editor listens here only."

# editor_setting NAME: the last value of NAME in the settings file (comments and quotes ignored).
editor_setting() {
    [ -f "$EDITOR_SETTINGS" ] || return 0
    awk -F= -v n="$1" '
        /^[ \t]*#/ { next }
        { k = $1; gsub(/[ \t]/, "", k) }
        k == n { v = substr($0, index($0, "=") + 1); gsub(/["\047 \t\r]/, "", v); last = v }
        END { print last }' "$EDITOR_SETTINGS"
}

# editor_port: the port the editor listens on (WEB_PORT in the settings file, else 5000).
editor_port() {
    local p
    p=$(editor_setting WEB_PORT)
    case "$p" in
        ''|*[!0-9]*) echo 5000 ;;
        *) echo "$p" ;;
    esac
}

# editor_https_ok DOMAIN: Caddy answers for DOMAIN and the editor behind it answers (not a 502).
editor_https_ok() {
    local code
    code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$1:443:127.0.0.1" "https://$1/" 2>/dev/null) || true
    case "$code" in
        200|301|302|303|307|308|401|403) return 0 ;;
    esac
    return 1
}

# editor_wait_https DOMAIN: editor_https_ok, tried again for up to EDITOR_HTTPS_WAIT_SECONDS (Caddy
# may still be getting its certificate).
editor_wait_https() {
    local waited=0
    while ! editor_https_ok "$1"; do
        [ "$waited" -ge "${EDITOR_HTTPS_WAIT_SECONDS:-60}" ] && return 1
        sleep 3
        waited=$((waited + 3))
    done
    return 0
}

# editor_listen_address: the address the process on the editor port listens on ("127.0.0.1", "0.0.0.0", ...).
editor_listen_address() {
    ss -ltnH "sport = :$(editor_port)" 2>/dev/null | awk '{ n = split($4, a, ":"); sub(":" a[n] "$", "", $4); print $4; exit }'
}

# editor_undo: take out the two lines this script added and restart the editor.
editor_undo() {
    local tmp
    tmp=$(mktemp)
    grep -v -x -F -e "$EDITOR_LOCAL_MARK" -e "WEB_IP=127.0.0.1" "$EDITOR_SETTINGS" > "$tmp" || true
    cat "$tmp" > "$EDITOR_SETTINGS"
    rm -f "$tmp"
    systemctl restart mediamtx-webeditor > /dev/null 2>&1 || true
}

# editor_close_port PORT: remove the plain PORT/tcp entry from the public zone (now and for the next boot).
# No reload: a reload kills local multicast senders. Sets EDITOR_PORT_CLOSED to 1 when something was removed.
editor_close_port() {
    local port="$1" mode
    EDITOR_PORT_CLOSED=0
    for mode in "" "--permanent"; do
        if firewall-cmd $mode --zone=public --query-port="$port/tcp" > /dev/null 2>&1; then
            firewall-cmd $mode --zone=public --remove-port="$port/tcp" > /dev/null 2>&1 && EDITOR_PORT_CLOSED=1
        fi
    done
}

editor_local_only() {
    local domain="$1" waited=0 addr port
    port=$(editor_port)

    [ -f "$EDITOR_UNIT_FILE" ] || return 0
    if [ ! -f "$EDITOR_SETTINGS" ]; then
        echo "ℹ  The web editor stays on every address (port $port): this web editor version has no"
        echo "   settings file yet. Update the web editor, then run this script again."
        return 0
    fi
    if [ -n "$(editor_setting WEB_IP)" ]; then
        echo "ℹ  The web editor address is set in $EDITOR_SETTINGS (WEB_IP=$(editor_setting WEB_IP)). It was left as it is."
        echo "   Caddy reaches the editor on localhost, so WEB_IP must be 127.0.0.1 or 0.0.0.0 for https://$domain to work."
        return 0
    fi
    if ! editor_wait_https "$domain"; then
        echo "ℹ  https://$domain did not answer from this server yet, so the web editor was left on every address."
        echo "   When https://$domain works, run this script again."
        return 0
    fi

    printf '%s\nWEB_IP=127.0.0.1\n' "$EDITOR_LOCAL_MARK" >> "$EDITOR_SETTINGS"
    systemctl restart mediamtx-webeditor > /dev/null 2>&1 || true
    while [ "$waited" -lt "${EDITOR_WAIT_SECONDS:-20}" ]; do
        addr=$(editor_listen_address)
        [ -n "$addr" ] && break
        sleep 1
        waited=$((waited + 1))
    done
    addr=$(editor_listen_address)
    if [ "$addr" != "127.0.0.1" ]; then
        editor_undo
        echo "WARNING: the web editor did not move to 127.0.0.1 (it listens on '${addr:-nothing}'). The change was undone;"
        echo "         port $port stays open as it was."
        return 0
    fi
    if ! editor_https_ok "$domain"; then
        editor_undo
        echo "WARNING: https://$domain stopped answering after the web editor moved to 127.0.0.1. The change was undone;"
        echo "         port $port stays open as it was."
        return 0
    fi

    echo "✓ The web editor now listens on this server only (127.0.0.1:$port). Open it at https://$domain"
    if command -v firewall-cmd > /dev/null 2>&1 && firewall-cmd --state > /dev/null 2>&1; then
        editor_close_port "$port"
        if [ "$EDITOR_PORT_CLOSED" = 1 ]; then
            echo "✓ Port $port closed in the firewall (firewalld)"
        fi
    else
        echo "ℹ  firewalld is not running, so no firewall rule was changed. If another firewall allows port $port, close it there."
    fi
    echo "   To undo: remove the WEB_IP=127.0.0.1 line from $EDITOR_SETTINGS, run"
    echo "   systemctl restart mediamtx-webeditor, and run:"
    echo "   firewall-cmd --zone=public --add-port=$port/tcp && firewall-cmd --permanent --zone=public --add-port=$port/tcp"
    return 0
}
# <<< editor_local_only

# >>> site_had_api_proxy
# site_had_api_proxy CADDYFILE DOMAIN: returns 0 when the site block of DOMAIN has the old line that
# sent /api/* to the MediaMTX API (port 9997). Other sites in the same file are not looked at.
site_had_api_proxy() {
    local cf="$1" domain="$2" tmp all rest
    [ -f "$cf" ] || return 1
    tmp=$(mktemp)
    if ! caddy_remove_site "$cf" "$tmp" "$domain"; then
        rm -f "$tmp"
        return 1
    fi
    all=$(grep -c -E 'reverse_proxy[[:space:]]+/api/\*[[:space:]]+[^[:space:]]*:9997' "$cf" || true)
    rest=$(grep -c -E 'reverse_proxy[[:space:]]+/api/\*[[:space:]]+[^[:space:]]*:9997' "$tmp" || true)
    rm -f "$tmp"
    [ "${all:-0}" -gt "${rest:-0}" ]
}
# <<< site_had_api_proxy

echo "=========================================="
echo "Caddy Setup for MediaMTX"
echo "=========================================="
echo ""

# Check if running as root
if [ "$EUID" -ne 0 ]; then 
    echo "Please run as root (use sudo)"
    exit 1
fi

# Check if MediaMTX is installed. Under sudo, Rocky's PATH (secure_path) has no /usr/local/bin, where the
# installer puts the binary, so look there by path too (ops #1510; the editor installer had the same trap, ops #396).
if { ! command -v mediamtx &> /dev/null && [ ! -x /usr/local/bin/mediamtx ]; } || [ ! -f /usr/local/etc/mediamtx.yml ]; then
    echo "ERROR: MediaMTX is not installed!"
    echo "Please run the MediaMTX installation script first."
    exit 1
fi

echo "=========================================="
echo "Step 1: Domain Configuration"
echo "=========================================="
echo ""
echo "IMPORTANT: Before continuing, ensure:"
echo "  1. You have a domain name"
echo "  2. DNS A record points to this server's public IP"
echo "  3. Ports 80 and 443 are accessible (for Let's Encrypt)"
echo ""

read -p "Enter your domain name (e.g., video.example.com): " DOMAIN

if [ -z "$DOMAIN" ]; then
    echo "Domain name is required!"
    exit 1
fi

echo ""
echo "Domain configured: $DOMAIN"

echo ""
echo "=========================================="
echo "Step 2: Installing Caddy"
echo "=========================================="

# Install Caddy using DNF (official Caddy repo), but only when there is none (ops #1354, same as the Ubuntu script).
# A Caddy that is already here may serve TAK Server or other sites, and has saved certificates. "dnf install caddy" on it
# would upgrade it and restart the service, and could replace a build that came from another source.
# >>> caddy_install_guard
if command -v caddy > /dev/null 2>&1 || rpm -q caddy > /dev/null 2>&1; then
    echo "Caddy is already installed ($(caddy version 2>/dev/null | head -1)), so it is left as it is."
else
    dnf install -y 'dnf-command(copr)'
    dnf copr enable -y @caddy/caddy
    dnf install -y caddy
    echo "Caddy installed successfully"
fi
# <<< caddy_install_guard

echo ""
echo "=========================================="
echo "Step 3: Configuring Firewall"
echo "=========================================="

# Open HTTP and HTTPS ports for Caddy. Runtime + permanent, no --reload: a
# reload kills local multicast senders.
for port in 80/tcp 443/tcp; do
    firewall-cmd --zone=public --add-port=$port
    firewall-cmd --zone=public --permanent --add-port=$port
done

echo "Firewall configured (ports 80, 443 opened)"

echo ""
echo "=========================================="
echo "Step 4: Creating Caddyfile"
echo "=========================================="

# Which sites this block serves (ops #1510):
#  - /hls/*, /webrtc/* and /metrics go to MediaMTX, as before.
#  - /hls and /webrtc are cut off before MediaMTX sees the path (ops #1560): MediaMTX has no base path,
#    so with the prefix kept, /hls/cam1/ asked for a stream called "hls/cam1". Its redirects start with
#    "/", so Location gets the prefix put back. If the cut path gives 404 (no such stream) or 401 (MediaMTX
#    checks the HLS session before it looks for the path, and the session belongs to "hls/cam1"), the
#    original path is tried once more, so a stream that was named "hls/cam1" to get around the old
#    behaviour still plays in a real player.
#    WebRTC has no second try: its offer is a POST, and a POST body cannot be sent twice through this
#    retry (the second try arrived empty, "no ice-ufrag"). A stream named "webrtc/cam1" is now at
#    /webrtc/webrtc/cam1/.
#  - everything else goes to the web editor, the way the Ubuntu script does it (the editor has its own
#    login and its own /api/ paths). With no editor installed, the one-line default page stays.
#  - the MediaMTX API (port 9997) is NOT proxied: the web editor reads it on this server, and nothing
#    else needs it at https://DOMAIN/api/.
EDITOR_PORT=$(editor_port)
if [ -f "$EDITOR_UNIT_FILE" ]; then
    EDITOR_ROUTE="    # Web editor (everything that is not a stream path)
    handle {
        reverse_proxy localhost:$EDITOR_PORT
    }"
else
    EDITOR_ROUTE="    # Default page
    respond / \"MediaMTX Server - Use appropriate endpoints for streaming\" 200"
fi

MEDIAMTX_CADDY_BLOCK="# MediaMTX Configuration
$DOMAIN {
    # HLS streams: https://DOMAIN/hls/NAME/index.m3u8 plays the stream called NAME.
    handle_path /hls/* {
        reverse_proxy localhost:8888 {
            header_down Location ^/ /hls/
            @missing status 401 404
            handle_response @missing {
                rewrite * {http.request.orig_uri}
                reverse_proxy localhost:8888
            }
        }
    }

    # WebRTC HTTP: https://DOMAIN/webrtc/NAME/ plays the stream called NAME.
    handle_path /webrtc/* {
        reverse_proxy localhost:8889 {
            header_down Location ^/ /webrtc/
        }
    }

    # Metrics (if enabled)
    handle /metrics {
        reverse_proxy localhost:9998
    }

$EDITOR_ROUTE
}"

# Does the block we are about to replace send /api/* to the MediaMTX API? Remember it, for the notice at the end.
OLD_API_PROXY=0
if site_had_api_proxy /etc/caddy/Caddyfile "$DOMAIN"; then OLD_API_PROXY=1; fi

# Only this domain's block is added or replaced. The old file is backed up and put back if
# the new one does not validate (ops #1317).
CADDYFILE_RC=0
caddy_configure_site /etc/caddy/Caddyfile "$DOMAIN" "$MEDIAMTX_CADDY_BLOCK" || CADDYFILE_RC=$?
if [ "$CADDYFILE_RC" -eq 2 ]; then
    echo "Aborted. Caddyfile not modified."
    exit 1
elif [ "$CADDYFILE_RC" -ne 0 ]; then
    exit 1
fi

if ! caddy_validate_or_restore /etc/caddy/Caddyfile "$CADDYFILE_BACKUP"; then
    echo "Check: caddy validate --config /etc/caddy/Caddyfile"
    exit 1
fi

echo "Caddyfile configured for $DOMAIN"

echo ""
echo "=========================================="
echo "Step 5: Starting Caddy"
echo "=========================================="

# Enable and start Caddy
systemctl enable caddy
systemctl restart caddy

# Wait for Caddy to get certificate
echo "Waiting for Caddy to obtain Let's Encrypt certificate..."
sleep 10

# Check Caddy status
if systemctl is-active --quiet caddy; then
    echo "Caddy is running successfully"
else
    echo "ERROR: Caddy failed to start"
    echo "Check logs: journalctl -u caddy -n 50"
    exit 1
fi

echo ""
echo "=========================================="
echo "Step 6: Web Editor Address"
echo "=========================================="
editor_local_only "$DOMAIN" || true

if [ "$OLD_API_PROXY" = 1 ]; then
    echo ""
    echo "What changed on this server in this run:"
    echo "  - The MediaMTX API (port 9997) is no longer available at https://$DOMAIN/api/."
    echo "    The web editor still reads the API on this server. Through that address MediaMTX answered"
    echo "    \"not found\" to its API calls (it expects /v3/... and not /api/v3/...), so nothing should depend on it."
    echo "  - To go back to the old Caddyfile: cp ${CADDYFILE_BACKUP:-<the backup named above>} /etc/caddy/Caddyfile && systemctl reload caddy"
fi

echo ""
echo "=========================================="
echo "Installation Complete!"
echo "=========================================="
echo ""
echo "MediaMTX is now accessible via HTTPS:"
echo "  - Domain: https://$DOMAIN"
if [ -f "$EDITOR_UNIT_FILE" ]; then
    echo "  - Web editor: https://$DOMAIN"
else
    echo "  - Web editor: not installed here. Install it, then run this script again to put it behind HTTPS."
fi
echo ""
echo "HTTPS Endpoints:"
echo "  - HLS:     https://$DOMAIN/hls/[stream-name]/index.m3u8"
echo "  - WebRTC:  https://$DOMAIN/webrtc/[stream-name]/"
echo ""
echo "Direct Streaming (no HTTPS - for apps like VLC/OBS):"
echo "  - RTSP:    rtsp://<server-ip>:8554/[stream-name]"
echo "  - RTMP:    rtmp://<server-ip>:1935/[stream-name]"
echo "  - SRT:     srt://<server-ip>:8890?streamid=[stream-name]"
echo ""
echo "Certificate Information:"
echo "  - Let's Encrypt certificate auto-renewed by Caddy"
echo "  - No cronjobs needed!"
echo "  - Certificate location: /var/lib/caddy/.local/share/caddy/certificates/"
echo ""
echo "Useful Commands:"
echo "  - Caddy status:  systemctl status caddy"
echo "  - Caddy logs:    journalctl -u caddy -f"
echo "  - Reload Caddy:  systemctl reload caddy"
echo "  - Test config:   caddy validate --config /etc/caddy/Caddyfile"
echo ""
echo "Note: RTSP/RTMP/SRT still use direct IP access (not through Caddy)"
echo "      Only HLS, WebRTC and the web editor use HTTPS via Caddy"
echo ""
