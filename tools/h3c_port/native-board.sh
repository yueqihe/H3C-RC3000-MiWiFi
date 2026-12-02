#!/bin/sh

rc3000_native_fail() {
    printf 'RC3000_NATIVE_BOOT_FAILED %s\n' "$*" >/dev/console
    while true; do
        /bin/sh </dev/console >/dev/console 2>&1
        sleep 1
    done
}

rc3000_readonly_device() {
    local index="$1" name="$2" major minor
    local part="/sys/class/mtd/mtd$index" device="/dev/mtd${index}ro"
    [ "$(cat "$part/name")" = "$name" ] || return 1
    if [ ! -c "$device" ]; then
        IFS=: read -r major minor < "$part/dev" || return 1
        mknod "$device" c "$major" "$((minor+1))" || return 1
    fi
}

rc3000_native_board() {
    /usr/bin/lua /usr/lib/h3c-services/assert-storage.lua || rc3000_native_fail storage-map
    local id part flags
    for id in 0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 17 18 19 20 23; do
        part=/sys/class/mtd/mtd$id
        flags=$(cat "$part/flags") || rc3000_native_fail "mtd$id flags"
        [ "$((flags & 0x400))" = 0 ] || rc3000_native_fail "mtd$id writable"
    done
    part=/sys/class/mtd/mtd16
    flags=$(cat "$part/flags") || rc3000_native_fail mtd16-flags
    if [ "$(cat "$part/name")" = user_storage ]; then
        [ -f /etc/h3c-runtime/user-storage-mtdparts ] &&
        [ "$(cat "$part/offset")" = 51380224 ] &&
        [ "$(cat "$part/size")" = 41943040 ] &&
        [ "$((flags & 0x400))" = 1024 ] || rc3000_native_fail user-storage-geometry
    else
        [ "$(cat "$part/name")" = rootfs_1 ] && [ "$((flags & 0x400))" = 0 ] ||
            rc3000_native_fail mtd16-protection
    fi
    rc3000_readonly_device 10 '0:APPSBLENV' || rc3000_native_fail factory-environment
    rc3000_readonly_device 13 '0:ART' || rc3000_native_fail art-device
    mkdir -p /tmp/IPQ5018/qcn6122 || rc3000_native_fail calibration-path
    /usr/bin/lua /usr/lib/h3c-services/factory-identity.lua || rc3000_native_fail factory-data
    local serial wan lan two five
    . /tmp/rc3000-identity || rc3000_native_fail factory-identity
    printf /ini >/sys/module/firmware_class/parameters/path || rc3000_native_fail firmware-path

    local major
    if [ ! -c /dev/nvram ]; then
        major=$(awk '$2 == "nvram" {print $1}' /proc/devices)
        [ -n "$major" ] && mknod /dev/nvram c "$major" 0 || rc3000_native_fail nvram-device
    fi
    [ "$(cat /sys/class/mtd/mtd21/name)" = xq_nvram ] &&
    [ "$(cat /sys/class/mtd/mtd22/name)" = bdata ] || rc3000_native_fail xiaomi-config-partitions
    local field key value bdata_changed=0
    set -- model=RA81 "SN=$serial" CountryCode=CN "macaddr=$wan" "ethaddr=$wan"
    for field do
        key=${field%%=*}
        value=${field#*=}
        if [ "$(bdata get "$key")" != "$value" ]; then
            bdata set "$field" || rc3000_native_fail "bdata $key"
            bdata_changed=1
        fi
        [ "$(nvram get "$key")" = "$value" ] || nvram set "$field" || rc3000_native_fail "nvram $key"
    done
    if [ "$bdata_changed" = 1 ]; then
        bdata commit || rc3000_native_fail bdata-commit
        for field do
            [ "$(bdata get "${field%%=*}")" = "${field#*=}" ] || rc3000_native_fail bdata-readback
        done
    fi
    [ -n "$(nvram get wl1_ssid)" ] || nvram set wl1_ssid=MI-RC3000
    [ -n "$(nvram get wl0_ssid)" ] || nvram set wl0_ssid=MI-RC3000
    echo RC3000_NATIVE_BOARD_READY >/dev/console
}

boot_hook_add preinit_main rc3000_native_board
