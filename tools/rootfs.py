"""Apply the board changes to a local copy of the vendor root filesystem."""
import io
from pathlib import Path
import re
import stat
import struct
import subprocess
import tarfile

from dissect.squashfs import SquashFS
from kernel import sha
from h3c_port import network_link

TOOLS = Path(__file__).resolve().parent
NATIVE_INIT = b'#!/bin/sh\nexec /sbin/init "$@"\n'


def walk(node, prefix=''):
    if prefix:
        yield prefix, node
    if node.is_dir():
        for child in node.iterdir():
            yield from walk(child, (prefix + '/' if prefix else '') + child.name)


def root_entries(ra81_root: bytes):
    entries = {}
    omitted = []
    with io.BytesIO(ra81_root) as stream:
        fs = SquashFS(stream)
        for name, node in walk(fs.root):
            if name.startswith('dev/'):
                continue
            if name.startswith('lib/modules/') and node.name.startswith('mtd_'):
                omitted.append(name)
                continue
            if node.is_dir():
                value = b''
            elif node.is_file():
                value = node.open().read()
            elif node.is_symlink():
                value = node.link.encode()
            else:
                raise ValueError('Unexpected stock rootfs node: ' + name)
            entries[name] = (node.mode, value, 0, 0)
    return entries, omitted


def put(entries, name, data, mode=0o644):
    parent = Path(name).parent.as_posix()
    while parent != '.':
        entries.setdefault(parent, (stat.S_IFDIR | 0o755, b'', 0, 0))
        parent = Path(parent).parent.as_posix()
    entries[name] = (stat.S_IFREG | mode, data, 0, 0)


def install_radio_firmware(entries, wifi: Path):
    replacements = {}
    with wifi.open('rb') as stream:
        fs = SquashFS(stream)
        for source, target in [('bdwlan.b10', 'lib/firmware/IPQ5018/WIFI_FW/bdwlan.b10'),
                               ('qcn6122/bdwlan.b50', 'lib/firmware/IPQ5018/WIFI_FW/qcn6122/bdwlan.b50')]:
            data = fs.get(source).open().read()
            assert len(data) == 131072
            put(entries, target, data)
            replacements[target] = sha(data)
    assert 'lib/firmware/qca-nss0-retail.bin' in entries
    for target, link in [('qca-nss0.bin', 'qca-nss0-retail.bin'),
                         ('global.ini', '/ini/global.ini'), ('internal', '/ini/internal')]:
        entries['lib/firmware/' + target] = (stat.S_IFLNK | 0o777, link.encode(), 0, 0)
    return replacements


def native_boot_entries(entries):
    network = entries['etc/config/network'][1]
    network, vlans = re.subn(rb'(?m)^config switch_vlan\n(?:[ \t].*\n)+', b'', network)
    assert vlans == 2 and network.count(b"option enable_vlan '1'") == 1
    network = network.replace(b"option enable_vlan '1'", b"option enable_vlan '0'")
    changes = {
        'init': (NATIVE_INIT, 0o755),
    }
    changes['etc/config/network'] = (network, stat.S_IMODE(entries['etc/config/network'][0]))
    # The stock images allocate monitor rings sized for a larger system. Use
    # the ring sizes already exercised on this unit's 256 MiB board.
    rings = {
        b'dp_rxdma_monitor_buf_ring': b'128',
        b'dp_rxdma_monitor_dst_ring': b'128',
        b'dp_rxdma_monitor_desc_ring': b'4096',
        b'dp_rxdma_monitor_status_ring': b'512',
        b'full_mon_mode': b'0',
    }
    for radio in ('QCA5018', 'QCN6122'):
        name = f'ini/internal/{radio}_i.ini'
        data = entries[name][1]
        for key, value in rings.items():
            setting = key + b'=' + value
            data, count = re.subn(rb'(?m)^' + key + rb'=[^\r\n]*', setting, data)
            assert count <= 1
            if count == 0:
                data = data.rstrip(b'\r\n') + b'\n' + setting + b'\n'
        changes[name] = (data, stat.S_IMODE(entries[name][0]))
    for name, (data, mode) in changes.items():
        put(entries, name, data, mode)
    return {name: sha(data) for name, (data, _) in changes.items()}


def native_xz_header(data):
    """Use the vendor kernel's default dictionary instead of its incompatible option parser."""
    assert data[:4] == b'hsqs'
    block_size, = struct.unpack_from('<I', data, 12)
    compression, = struct.unpack_from('<H', data, 20)
    flags, = struct.unpack_from('<H', data, 24)
    assert compression == 4 and block_size == 262144
    if not flags & 0x400:
        return data, {'already_uses_default_xz_options': True}
    header, dictionary, filters = struct.unpack_from('<HII', data, 96)
    assert header == 0x8008 and dictionary == block_size
    # RA81 rejects option lengths below 12 without a diagnostic. Without COMP_OPT
    # it uses max(block_size,8192). XZ streams still carry their BCJ filter chain.
    patched = bytearray(data)
    struct.pack_into('<H', patched, 24, flags & ~0x400)
    changes = [i for i, (a, b) in enumerate(zip(data, patched)) if a != b]
    assert changes == [25]
    return bytes(patched), {'source_sha256': sha(data), 'result_sha256': sha(patched),
                            'changed_offsets': changes, 'dict_size': dictionary, 'filter_flags': filters,
                            'metadata_and_data_offsets_preserved': True}


def squashfs(entries, output, work, sqfstar):
    archive_path = work / 'rootfs.tar'
    pseudo = []
    with tarfile.open(archive_path, mode='w', format=tarfile.PAX_FORMAT) as archive:
        for name in sorted(entries):
            mode, data, major, minor = entries[name]
            info = tarfile.TarInfo(name)
            info.mode, info.uid, info.gid, info.mtime = stat.S_IMODE(mode), 0, 0, 1796054400
            if stat.S_ISDIR(mode):
                info.type = tarfile.DIRTYPE
            elif stat.S_ISLNK(mode):
                info.type, info.linkname = tarfile.SYMTYPE, data.decode()
            elif stat.S_ISREG(mode):
                info.size = len(data)
            elif stat.S_ISCHR(mode):
                pseudo.append(f'{name} C {info.mtime} {info.mode:o} 0 0 {major} {minor}')
                continue
            else:
                raise ValueError('Unsupported file kind: ' + name)
            archive.addfile(info, io.BytesIO(data) if info.isreg() else None)
    command = [str(sqfstar), '-comp', 'xz', '-Xbcj', 'arm',
               '-Xdict-size', '262144', '-b', '262144', '-no-xattrs', '-no-tailends', '-processors', '4',
               '-mem', '256M', '-no-progress', '-exit-on-error', '-force', '-mkfs-time', '1796054400',
               '-root-mode', '755', '-root-uid', '0', '-root-gid', '0', '-numeric-owner']
    for device in pseudo:
        command += ['-p', device]
    command.append(str(output.resolve()))
    with archive_path.open('rb') as source, (work / 'sqfstar.log').open('wb') as log:
        subprocess.run(command, stdin=source, stdout=log, stderr=subprocess.STDOUT, check=True)
    patched, compatibility = native_xz_header(output.read_bytes())
    output.write_bytes(patched)
    with output.open('rb') as stream:
        fs = SquashFS(stream)
        count = 0
        for name, (mode, data, major, minor) in entries.items():
            node = fs.get(name)
            assert stat.S_IMODE(node.mode) == stat.S_IMODE(mode), name
            if stat.S_ISREG(mode): assert node.open().read() == data, name
            if stat.S_ISLNK(mode): assert node.link.encode() == data, name
            count += 1
    return {'file_count_verified': count, 'sha256': sha(output.read_bytes()),
            'size': output.stat().st_size, 'vendor_xz_compatibility': compatibility}


def native_setup_assets(entries):
    """Keep the RA81 setup flow working with the RC3000 factory SSID."""
    init_js = 'www/static/js/init.03173e280f50205665ef.js'
    init_mode, init, _, _ = entries[init_js]
    # The vendor formatter indexes the third component of encoded factory SSIDs.
    original = b'if(-1!=t.indexOf("-")){var n=t.substring(t.length-4)'
    assert init.count(original) == 1, 'Unexpected RA81 initialization SSID formatter'
    init = init.replace(original, b'if(t.split("-").length>=3){var n=t.substring(t.length-4)')
    fixed_init = f'www/static/js/init.{sha(init)[:20]}.js'
    html_mode, html, _, _ = entries['www/init.html']
    original_init_url = init_js.removeprefix('www').encode()
    assert html.count(original_init_url) == 1, 'Unexpected RA81 initialization page entry point'
    html = html.replace(original_init_url, fixed_init.removeprefix('www').encode())
    return {
        'www/init.html': (html, stat.S_IMODE(html_mode)),
        fixed_init: (init, stat.S_IMODE(init_mode)),
    }


def assemble_native(ra81_root: bytes, h3c_wifi: Path, mtdparts: str):
    entries, omitted = root_entries(ra81_root)
    replacements = install_radio_firmware(entries, h3c_wifi)
    replacements.update(native_boot_entries(entries))
    init = b'#!/bin/sh\nexec /sbin/init "$@"\n'
    led_mode, led_config, _, _ = entries['etc/config/xqled']
    system_led = re.search(rb'(?m)^config led sys\n(?:[ \t]+option .+\n)+', led_config)
    assert system_led, 'Unexpected stock system LED definition'
    system_pins = system_led[0]
    # This board's front light uses both GPIO outputs for each color.
    for color, pins in ((b'yellow', b'2 4'), (b'blue', b'3 5'), (b'red', b'2 4'),
                        (b'purple', b'2 3 4 5'), (b'black', b'2 3 4 5')):
        system_pins, changed = re.subn(rb"(option\s+" + color + rb"\s+')[\d ]+'",
                                       rb"\g<1>" + pins + b"'", system_pins)
        assert changed == 1, color
    led_config = led_config[:system_led.start()] + system_pins + led_config[system_led.end():]
    # The system LED owns both GPIO outputs for the shared front light.
    function_led = re.search(rb'(?m)^config led func\n(?:[ \t]+option .+\n)+', led_config)
    assert function_led, 'Unexpected stock network LED definition'
    function_pins, changed = re.subn(rb"(option\s+\w+\s+')[\d ]+'", rb"\g<1>'", function_led[0])
    assert changed == 4
    led_config = led_config[:function_led.start()] + function_pins + led_config[function_led.end():]
    # Use the shared light for the vendor WAN checker's connected and failed states.
    led_config, changed = re.subn(
        rb"(?m)(^config func 'link_(?:connfail|conned)'\n[ \t]+option[ \t]+nled[ \t]+)'func'",
        rb"\g<1>'sys'",
        led_config,
    )
    assert changed == 2, 'Unexpected stock WAN LED states'
    defaults_path = 'usr/share/xiaoqiang/xiaoqiang-defaults.txt'
    defaults_mode, defaults, _, _ = entries[defaults_path]
    defaults, changed = re.subn(rb'(?m)^(wl[01]_ssid=)[^\r\n]+', rb'\g<1>MI-RC3000', defaults)
    assert changed == 2, 'Unexpected stock Wi-Fi defaults'
    network_path = 'etc/init.d/network'
    network_mode, network_init, _, _ = entries[network_path]
    start = b'start_service() {\n'
    assert network_init.count(start) == 1
    network_init = network_init.replace(start, start +
        b'\t/usr/bin/lua /usr/lib/h3c-services/native-network-macs.lua || return 1\n')
    files = {
        'sbin/h3c-init': (init, 0o755),
        'sbin/mount_root': (b'#!/bin/sh\nexit 0\n', 0o755),
        'lib/preinit/04_rc3000_board': ((TOOLS / 'h3c_port/native-board.sh').read_bytes(), 0o644),
        'lib/preinit/39_mount_ubi_data': ((TOOLS / 'h3c_port/native-data.sh').read_bytes(), 0o644),
        'sbin/getmac': ((TOOLS / 'h3c_port/native-getmac.sh').read_bytes(), 0o755),
        'usr/lib/h3c-services/factory-identity.lua': ((TOOLS / 'h3c_port/factory-identity.lua').read_bytes(), 0o644),
        'usr/lib/h3c-services/native-network-macs.lua': ((TOOLS / 'h3c_port/native-network-macs.lua').read_bytes(), 0o644),
        'etc/rc.button/reset': ((TOOLS / 'h3c_port/factory-reset-button.sh').read_bytes(), 0o755),
        'etc/hotplug.d/button/51-reset': (b'#!/bin/sh\n/etc/rc.button/reset\n', 0o755),
        defaults_path: (defaults, stat.S_IMODE(defaults_mode)),
        network_path: (network_init, stat.S_IMODE(network_mode)),
        'usr/lib/h3c-services/assert-storage.lua': ((TOOLS / 'h3c_services/assert-storage.lua').read_bytes(), 0o644),
        'etc/h3c-runtime/expected-mtdparts': ((mtdparts + '\n').encode(), 0o444),
        'etc/config/xqled': (led_config, stat.S_IMODE(led_mode)),
    }
    files.update(native_setup_assets(entries))
    files.update(network_link.replacements(entries))
    for directory, suffix in (('icons', ''), ('icons', '_on'), ('topograph', ''), ('topograph', '_on')):
        images = f'www/xiaoqiang/web/img/{directory}'
        source = f'{images}/router_ra81_101{suffix}.png'
        alias = f'{images}/router_ra81_100{suffix}.png'
        if alias not in entries:
            mode, data, _, _ = entries[source]
            files[alias] = (data, stat.S_IMODE(mode))
    # These Xiaomi executables target a partition layout that does not exist on H3C.
    blocked = ('sbin/mtd', 'sbin/jffs2reset', 'sbin/upgraded', 'usr/sbin/otapredownload')
    for name in blocked:
        assert name in entries, name
        files[name] = (b'#!/bin/sh\necho "This operation requires the AX3000 flash layout" >&2\nexit 125\n', 0o755)
    for name, (data, mode) in files.items():
        put(entries, name, data, mode)
        replacements[name] = sha(data)
    for name in ('rom', 'proc', 'sys', 'dev', 'tmp', 'data', 'userdisk'):
        entries.setdefault(name, (stat.S_IFDIR | 0o755, b'', 0, 0))
    for name, major, minor in [('console', 5, 1), ('null', 1, 3), ('zero', 1, 5),
                                ('random', 1, 8), ('urandom', 1, 9), ('ptmx', 5, 2)]:
        entries['dev/' + name] = (stat.S_IFCHR | 0o600, b'', major, minor)
    return entries, {'build_id': 'H3C-RC3000-D0-Y2-RA81-1.0.68-native', 'profile': 'native',
                     'h3c_replacements': replacements, 'blocked_stock_tools': blocked,
                     'factory_identity': {'source': 'target APPSBLENV and ART', 'board': 'RC3000 D0 Y2 / VER.A'},
                     'omitted_mtd_modules': omitted}
