#!/usr/bin/env bash
# Raspberry Pi setup for the garage inverter's Wi-Fi dongle (Sumry + Siseli Plug-RWB1).
#
# The Pi's Wi-Fi becomes a private network just for the dongle; the wired port stays your LAN.
#   * hotspot "G-Solar" (WPA2, 2.4 GHz), the Pi is always 10.42.0.1 on it and hands out addresses
#   * the dongle's cloud names (*.siseli.com) resolve to the Pi, and any port-80 traffic from the
#     dongle is caught by the Pi, so its check-in reaches the dashboard and the dashboard tells it
#     to send readings to 10.42.0.1
#   * nothing on that network can reach your LAN or the internet
#   * the dashboard (Docker) runs with the garage receiver on 10.42.0.1
#
# Usage (from the repository folder on the Pi):   sudo ./setup.sh
# Override any default:  sudo SSID=G-Solar PASS=... IFACE=wlan1 COUNTRY=US ./setup.sh
# Undo:                  sudo ./setup.sh --remove
set -euo pipefail

SSID="${SSID:-G-Solar}"
PASS="${PASS:-fuckchina187}"
IFACE="${IFACE:-wlan0}"
COUNTRY="${COUNTRY:-US}"
CHANNEL="${CHANNEL:-6}"
ADDR="10.42.0.1"
CON="garage-solar"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NFT_FILE=/etc/garage-solar.nft
UNIT=/etc/systemd/system/garage-solar-firewall.service
DNS_CONF=/etc/NetworkManager/dnsmasq-shared.d/garage-solar.conf
OVERRIDE="$REPO/docker-compose.override.yml"

say()  { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run with sudo: sudo ./setup.sh"
command -v nmcli >/dev/null || die "NetworkManager (nmcli) not found. Use Raspberry Pi OS Bookworm or newer."

if [[ "${1:-}" == "--remove" ]]; then
  say "Removing the garage Wi-Fi setup"
  nmcli connection delete "$CON" 2>/dev/null || true
  systemctl disable --now garage-solar-firewall.service 2>/dev/null || true
  nft delete table inet garage_solar 2>/dev/null || true
  rm -f "$NFT_FILE" "$UNIT" "$DNS_CONF"
  systemctl daemon-reload
  if [[ -f "$OVERRIDE" ]] && grep -q "managed by setup.sh" "$OVERRIDE"; then
    rm -f "$OVERRIDE"
    echo "Removed $OVERRIDE. Run 'docker compose up -d' in $REPO to restart the dashboard without the garage receiver."
  fi
  echo "Done."
  exit 0
fi

(( ${#PASS} >= 8 && ${#PASS} <= 63 )) || die "PASS must be 8-63 characters (WPA2 rule)"

say "Checking the Wi-Fi card ($IFACE)"
command -v iw >/dev/null || { apt-get update -qq && apt-get install -y -qq iw; }
command -v nft >/dev/null || { apt-get update -qq && apt-get install -y -qq nftables; }
ip link show "$IFACE" >/dev/null 2>&1 || die "no interface $IFACE. Plug in a USB Wi-Fi adapter and run with IFACE=wlan1."
phy="$(iw dev "$IFACE" info 2>/dev/null | awk '/wiphy/ {print "phy"$2}')"
iw phy "$phy" info | grep -q '^\s*\* AP$' || die "$IFACE cannot run a hotspot (no AP mode). Use a USB Wi-Fi adapter: IFACE=wlan1."
up_if="$(ip route show default | awk '{print $5; exit}')"
if [[ -z "$up_if" ]]; then
  echo "Warning: no default route. The dashboard needs the wired LAN to reach the SolarEdge inverter."
elif [[ "$up_if" == "$IFACE" ]]; then
  die "$IFACE is the Pi's internet/LAN connection right now. Connect the Ethernet cable first, then run this again."
else
  echo "LAN uplink: $up_if   (hotspot on $IFACE)"
fi

say "Wi-Fi country $COUNTRY"
rfkill unblock wifi 2>/dev/null || true
if command -v raspi-config >/dev/null; then raspi-config nonint do_wifi_country "$COUNTRY" || true; fi
iw reg set "$COUNTRY" || true

say "Hotspot $SSID on $IFACE ($ADDR)"
# other Wi-Fi profiles would fight the hotspot for the card
while IFS=: read -r name type; do
  if [[ "$type" == "802-11-wireless" && "$name" != "$CON" ]]; then
    nmcli connection modify "$name" connection.autoconnect no && echo "auto-connect off for Wi-Fi '$name'"
  fi
done < <(nmcli -t -f NAME,TYPE connection show)
nmcli connection delete "$CON" >/dev/null 2>&1 || true
nmcli connection add type wifi ifname "$IFACE" con-name "$CON" ssid "$SSID" \
  connection.autoconnect yes connection.autoconnect-priority 100 \
  802-11-wireless.mode ap 802-11-wireless.band bg 802-11-wireless.channel "$CHANNEL" 802-11-wireless.powersave 2 \
  ipv4.method shared ipv4.addresses "$ADDR/24" ipv6.method disabled \
  wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.pairwise ccmp wifi-sec.group ccmp \
  wifi-sec.psk "$PASS" >/dev/null

say "DNS: *.siseli.com -> $ADDR on the hotspot"
mkdir -p "$(dirname "$DNS_CONF")"
cat > "$DNS_CONF" <<EOF
# garage dongle: its cloud names point at this Pi (written by setup.sh)
address=/siseli.com/$ADDR
EOF

say "Firewall: hotspot isolated, dongle's port 80 -> dashboard"
cat > "$NFT_FILE" <<EOF
# garage dongle network (written by setup.sh). Nothing on $IFACE reaches the LAN or the internet;
# its port-80 traffic (the cloud check-in, even to a hard-coded IP) goes to the dashboard on 8081.
add table inet garage_solar
flush table inet garage_solar
table inet garage_solar {
  chain prerouting {
    type nat hook prerouting priority dstnat; policy accept;
    iifname "$IFACE" tcp dport 80 redirect to :8081
  }
  chain input {
    type filter hook input priority filter; policy accept;
    iifname "$IFACE" ct state established,related accept
    iifname "$IFACE" udp dport { 53, 67 } accept
    iifname "$IFACE" tcp dport { 53, 8081, 1883 } accept
    iifname "$IFACE" icmp type echo-request accept
    iifname "$IFACE" drop
  }
  chain forward {
    type filter hook forward priority filter - 10; policy accept;
    iifname "$IFACE" drop
    oifname "$IFACE" drop
  }
}
EOF
nft -c -f "$NFT_FILE"
cat > "$UNIT" <<EOF
[Unit]
Description=Garage dongle network isolation (setup.sh)
Wants=network-pre.target
Before=network-pre.target NetworkManager.service

[Service]
Type=oneshot
ExecStart=/usr/sbin/nft -f $NFT_FILE
ExecStop=/usr/sbin/nft delete table inet garage_solar
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now garage-solar-firewall.service >/dev/null
systemctl restart garage-solar-firewall.service

nmcli connection up "$CON" >/dev/null || die "could not start the hotspot; see: journalctl -u NetworkManager -n 50"
sleep 2
ip -4 addr show "$IFACE" | grep -q "$ADDR" || die "hotspot did not come up; see: journalctl -u NetworkManager -n 50"
echo "Broadcasting '$SSID' on channel $CHANNEL, Pi at $ADDR"

say "Dashboard (Docker) with the garage receiver"
mkdir -p "$REPO/docker-data"
chown "${SUDO_UID:-1000}:${SUDO_GID:-1000}" "$REPO/docker-data"
if [[ -f "$OVERRIDE" ]] && ! grep -q "managed by setup.sh" "$OVERRIDE"; then
  echo "Leaving your own $OVERRIDE alone. Add these to it yourself:"
  echo "  network_mode: host, SE_GARAGE_HOST=$ADDR, SE_GARAGE_BIND=$ADDR, SE_GARAGE_HTTP_PORT=8081"
else
  token="$(grep -oP 'SE_WRITE_TOKEN: "\K[^"]+' "$OVERRIDE" 2>/dev/null || true)"
  token="${token:-$(python3 -c 'import secrets; print(secrets.token_urlsafe(15))')}"
  cat > "$OVERRIDE" <<EOF
# managed by setup.sh (garage dongle on the Pi's own Wi-Fi). Delete this file to undo.
# Host networking: the dashboard sees the hotspot (10.42.0.1) and the wired LAN directly,
# so the 'ports:' list in docker-compose.yml is ignored (a warning about that is harmless).
services:
  solaredge:
    network_mode: host
    environment:
      SE_GARAGE_HOST: "$ADDR"      # the address the dongle is told to send its readings to
      SE_GARAGE_BIND: "$ADDR"      # garage receiver only listens on the hotspot
      SE_GARAGE_HTTP_PORT: "8081"  # the firewall sends the dongle's port 80 here
      SE_GARAGE_MQTT_PORT: "1883"
      SE_WRITE_TOKEN: "$token"     # dashboard is on the LAN at port 8050: settings writes need this
EOF
  chown "${SUDO_UID:-1000}:${SUDO_GID:-1000}" "$OVERRIDE"
  echo "Wrote $OVERRIDE"
fi
if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
  (cd "$REPO" && docker compose up -d --build)
else
  echo "Docker is not installed yet. Install it, then run 'docker compose up -d --build' in $REPO:"
  echo "  curl -fsSL https://get.docker.com | sh && sudo usermod -aG docker ${SUDO_USER:-pi}"
fi

lan_ip="$(ip -4 -o addr show "${up_if:-eth0}" 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)"
say "Done"
cat <<EOF
Wi-Fi network : $SSID  (password as set, WPA2, 2.4 GHz) on $IFACE
Pi on it      : $ADDR   (DHCP 10.42.0.10-254 for the dongle)
Dashboard     : http://${lan_ip:-<pi-ip>}:8050   Garage tab: http://${lan_ip:-<pi-ip>}:8050/#garage
Write token   : ${token:-see $OVERRIDE}   (enter it in Settings -> Inverter controls)

Next:
  1. In the Sun house app (Bluetooth), set the dongle's Wi-Fi to '$SSID'.
  2. Within a minute the Garage tab shows "Connected" and readings every 10 s.
  3. Check:  curl -s http://127.0.0.1:8050/api/garage | head -c 300
  The dongle cannot reach the internet from this network; the app works over Bluetooth only.
EOF
