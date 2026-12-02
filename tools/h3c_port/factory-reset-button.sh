#!/bin/sh

[ "$BUTTON" = reset ] || exit 0
if [ "$(cat /proc/xiaoqiang/ft_mode)" = 1 ]; then
    printf 'BUTTON:%s ACTION:%s SEEN:%s\n' "$BUTTON" "$ACTION" "$SEEN" >/dev/console
    exit 0
fi

case "$ACTION" in
    reset) ;;
    released)
        case "$SEEN" in ''|*[!0-9]*) exit 0 ;; esac
        [ "$SEEN" -ge 5 ] || exit 0
        ;;
    *) exit 0 ;;
esac

grep -qw 'h3c_port=persistent' /proc/cmdline || exit 1
grep -q ' /etc/config ubifs ' /proc/mounts || exit 1
mkdir /tmp/rc3000-factory-reset.lock || exit 0
if ! (nvram set restore_defaults=1 && nvram set flag_format_overlay=1 && nvram commit); then
    rmdir /tmp/rc3000-factory-reset.lock
    exit 1
fi
xqled sys_booting
sync
reboot
