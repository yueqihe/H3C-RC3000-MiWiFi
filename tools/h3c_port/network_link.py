"""Map RA81 link queries to the RC3000 Ethernet hardware."""

import re
import stat


PHY_SWITCH = 'lib/xq-misc/phy_switch.sh'
NETWORK_FUNCTIONS = 'lib/network/network_func_lib.sh'


def patch_phy_switch(source):
    # The right-hand WAN jack has a separate PHY attached to eth0.
    functions = {
        'sw_wan_link_detect': b'\t[ "$(cat /sys/class/net/eth0/carrier 2>/dev/null)" = 1 ]\n',
        'sw_is_wan_100m': b'\t[ "$(cat /sys/class/net/eth0/speed 2>/dev/null)" = 100 ]\n',
        'sw_is_wan_giga': b'\t[ "$(cat /sys/class/net/eth0/speed 2>/dev/null)" = 1000 ]\n',
    }
    for name, body in functions.items():
        name = name.encode()
        pattern = rb'(?m)^' + name + rb'\(\) \{\n[^}]+^\}'
        source, count = re.subn(pattern, name + b'() {\n' + body + b'}', source)
        if count != 1:
            raise ValueError(f'Unexpected RA81 {name.decode()} definition')
    return source


def patch_portmap(source):
    # On this board, switch port 4 is LAN3. Only the separate WAN PHY
    # should control the carrier on eth0.
    original = b'\techo eth0 > /proc/portmap/4\n'
    if source.count(original) != 2:
        raise ValueError('Unexpected RA81 WAN port mapping')
    return source.replace(original, b'\t[ -f /proc/portmap/4 ] && echo 0 > /proc/portmap/4\n')


# These are the original logical report numbers. The three LAN jacks are
# QCA8337 ports 2, 3 and 4. WAN status comes from the separate eth0 PHY.
ETHSTATUS = b'''#!/bin/sh
. /lib/xq-misc/phy_switch.sh

for logical_port in 1 2 3; do
    switch_port=$((logical_port + 1))
    if swconfig dev switch1 port "$switch_port" get link | grep -q 'link:up'; then
        printf 'port %s:up    \\n' "$logical_port"
    else
        printf 'port %s:down    \\n' "$logical_port"
    fi
done

if sw_wan_link_detect; then
    printf 'port 4:up    wan\\n'
else
    printf 'port 4:down    wan\\n'
fi
'''


def replacements(entries):
    phy_mode, source, _, _ = entries[PHY_SWITCH]
    network_mode, network_functions, _, _ = entries[NETWORK_FUNCTIONS]
    ethstatus_mode, _, _, _ = entries['sbin/ethstatus']
    return {
        PHY_SWITCH: (patch_phy_switch(source), stat.S_IMODE(phy_mode)),
        NETWORK_FUNCTIONS: (patch_portmap(network_functions), stat.S_IMODE(network_mode)),
        'sbin/ethstatus': (ETHSTATUS, stat.S_IMODE(ethstatus_mode)),
    }
