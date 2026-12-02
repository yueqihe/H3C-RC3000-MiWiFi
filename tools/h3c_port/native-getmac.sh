#!/bin/sh

if [ "${1:-}" = -h ] || [ "${1:-}" = --help ]; then
    echo 'getmac [wan|eth0|lan|eth1|wl1|wifi0|wl0|wifi1]'
    exit 0
fi
[ -r /tmp/rc3000-identity ] || exit 1
. /tmp/rc3000-identity
case "${1:-}" in
    wan|eth0) echo "$wan" ;;
    lan|eth1) echo "$lan" ;;
    wl1|wifi0) echo "$two" ;;
    wl0|wifi1) echo "$five" ;;
    wl2|wifi2) cat /sys/class/net/wifi2/address 2>/dev/null ;;
    *) printf '%s,%s,%s,%s\n' "$lan" "$two" "$five" "$wan" ;;
esac
