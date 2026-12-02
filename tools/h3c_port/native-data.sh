#!/bin/sh

rc3000_mount_user_storage() {
    local part=/sys/class/mtd/mtd16
    [ "$(cat "$part/name")" = user_storage ] || return 0
    if [ ! -r /sys/class/ubi/ubi1/mtd_num ]; then
        ubiattach /dev/ubi_ctrl -d 1 -m 16 || return 1
    fi
    [ "$(cat /sys/class/ubi/ubi1/mtd_num)" = 16 ] &&
    [ "$(cat /sys/class/ubi/ubi1_0/name)" = userdisk ] || return 1
    mount -t ubifs ubi1:userdisk /data/userdisk
}

rc3000_mount_data() {
    local ubi
    read -r ubi </tmp/h3c-persistent-ubi || rc3000_native_fail ubi-controller
    mkdir -p /data /userdisk || rc3000_native_fail data-path
    mount -t ubifs "$ubi:rootfs_data" /data || rc3000_native_fail data-mount
    mkdir -p /data/userdisk /data/vendor/wifi || rc3000_native_fail data-directories
    rc3000_mount_user_storage || echo RC3000_USER_STORAGE_FALLBACK >/dev/console
    mount -o bind /data/userdisk /userdisk || rc3000_native_fail userdisk

    # Let the stock 90_mount_bind_etc hook initialize its data directory once.
    if [ ! -s /data/etc/config/network ] || [ ! -s /data/ini/internal/QCA5018_i.ini ]; then
        nvram set flag_format_overlay=1 || rc3000_native_fail config-initialization
    else
        local config=/data/etc/config inited
        inited=$(uci -q -c "$config" get xiaoqiang.common.INITTED)
        # Older RC3000 builds omitted the RA81 wizard's initial account record.
        if { [ -z "$inited" ] || [ "$inited" = 0 ]; } &&
            ! uci -q -c "$config" get account.common.admin >/dev/null; then
            cp -p /etc/config/account "$config/.rc3000-account.tmp" &&
                mv "$config/.rc3000-account.tmp" "$config/account" ||
                rc3000_native_fail setup-account
        fi
    fi
    pi_mount_skip_next=true
    echo RC3000_NATIVE_DATA_READY >/dev/console
}

boot_hook_add preinit_mount_root rc3000_mount_data
