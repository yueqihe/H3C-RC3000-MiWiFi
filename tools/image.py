"""Build and verify a UBI system image for the physical RC3000 slot 0."""
from __future__ import annotations

import hashlib
import io
import math
import stat
import struct
import zlib
from typing import Any

import fdt
from dissect.squashfs import SquashFS

import kernel as port


PEB, LEB, MIN_IO, VID_OFFSET, DATA_OFFSET = 131072, 126976, 2048, 2048, 4096
SLOT_OFFSET, SLOT_SIZE = 0x900000, 0x2800000
STOCK_SLOT_OFFSET = 0x3100000
LAYOUT_ID, LAYOUT_COMPAT, AUTORESIZE = 0x7FFFEFFF, 5, 1
VTBL_COUNT, VTBL_SIZE = 128, 172
BAD_AND_RUNTIME_RESERVE_PEBS = 40
EXTRA_INTERNAL_PEBS = 2
MIN_DATA_LEBS = 17
KERNEL_BASE_BOOTARGS = (
    "console=ttyMSM0,115200n8 ubi.mtd=rootfs root=mtd:ubi_rootfs "
    "rootfstype=squashfs rootwait init=/init"
)
PERSISTENT_EXTRA_ARGS = (
    "init=/sbin/h3c-init h3c_port=persistent "
    "uart_en=1 cnss2.bdf_integrated=0x10 cnss2.bdf_pci0=0x50 "
    "cnss2.bdf_pci1=0x50 cnss2.skip_radio_bmap=4 swiotlb=1 loglevel=5 panic=5 "
    "ubi.block=0,1 root=/dev/ubiblock0_1 rootfstype=squashfs rootwait"
)


def ubi_crc(data: bytes) -> int:
    return zlib.crc32(data) ^ 0xFFFFFFFF


def _ec_header(ec: int, image_seq: int) -> bytes:
    head = struct.pack(">4sB3xQIII32x", b"UBI#", 1, ec, VID_OFFSET, DATA_OFFSET, image_seq)
    port.require(len(head) == 60, "Bad EC header layout")
    return head + struct.pack(">I", ubi_crc(head))


def _vid_header(volume_id: int, lnum: int, *, vol_type: int = 1,
                copy_flag: int = 0, compat: int = 0, data_size: int = 0,
                used_ebs: int = 0, data_pad: int = 0, data_crc: int = 0,
                sqnum: int = 0) -> bytes:
    head = struct.pack(">4sBBBBII4xIIII4xQ12x", b"UBI!", 1, vol_type,
                       copy_flag, compat, volume_id, lnum, data_size, used_ebs,
                       data_pad, data_crc, sqnum)
    port.require(len(head) == 60, "Bad VID header layout")
    return head + struct.pack(">I", ubi_crc(head))


def _vtbl_record(name: str = "", reserved_pebs: int = 0, *, flags: int = 0) -> bytes:
    if not name:
        head = bytes(168)
    else:
        raw_name = name.encode("ascii")
        port.require(0 < len(raw_name) < 128 and reserved_pebs > 0,
                     "Bad volume name/reservation")
        head = struct.pack(">IIIBBH128sB23x", reserved_pebs, 1, 0, 1, 0,
                           len(raw_name), raw_name, flags)
    return head + struct.pack(">I", ubi_crc(head))


def _peb(payload: bytes, volume_id: int, lnum: int, image_seq: int,
         *, compat: int = 0) -> bytes:
    port.require(len(payload) <= LEB, "LEB payload too large")
    block = bytearray(b"\xff" * PEB)
    block[:64] = _ec_header(0, image_seq)
    block[VID_OFFSET:VID_OFFSET + 64] = _vid_header(volume_id, lnum, compat=compat)
    block[DATA_OFFSET:DATA_OFFSET + len(payload)] = payload
    return bytes(block)


def inspect_ubi(blob: bytes) -> dict[str, Any]:
    """Validate standard EC/VID/VTBL CRCs and recover dynamic volume bytes."""
    port.require(bool(blob) and len(blob) % PEB == 0, "UBI must contain whole PEBs")
    layouts, blocks, image_sequences = {}, {}, set()
    for offset in range(0, len(blob), PEB):
        block = blob[offset:offset + PEB]
        if block == b"\xff" * PEB:
            continue
        ec = block[:64]
        port.require(ec[:5] == b"UBI#\x01" and
                     struct.unpack_from(">I", ec, 60)[0] == ubi_crc(ec[:60]), "Invalid EC header")
        vo, do, image_seq = struct.unpack_from(">III", ec, 16)
        port.require((vo, do) == (VID_OFFSET, DATA_OFFSET), "Unexpected UBI geometry")
        image_sequences.add(image_seq)
        vid = block[vo:vo + 64]
        port.require(vid[:5] == b"UBI!\x01" and
                     struct.unpack_from(">I", vid, 60)[0] == ubi_crc(vid[:60]), "Invalid VID header")
        kind, copy_flag, compat = vid[5:8]
        vol, lnum = struct.unpack_from(">II", vid, 8)
        port.require(kind == 1 and copy_flag == 0, "Only clean dynamic UBI volumes are supported")
        if vol == LAYOUT_ID:
            port.require(compat == LAYOUT_COMPAT and lnum in (0, 1) and lnum not in layouts,
                         "Invalid layout volume")
            layouts[lnum] = block[do:do + VTBL_COUNT * VTBL_SIZE]
        else:
            port.require(vol < VTBL_COUNT and compat == 0, "Unsupported volume ID/compatibility")
            port.require(lnum not in blocks.setdefault(vol, {}), "Duplicate volume LEB")
            blocks[vol][lnum] = block[do:]
    port.require(len(image_sequences) == 1 and set(layouts) == {0, 1}, "Incomplete UBI layout")
    port.require(layouts[0] == layouts[1], "VTBL copies disagree")
    volumes = {}
    for vol in range(VTBL_COUNT):
        record = layouts[0][vol * VTBL_SIZE:(vol + 1) * VTBL_SIZE]
        port.require(struct.unpack_from(">I", record, 168)[0] == ubi_crc(record[:168]), "Invalid VTBL CRC")
        reserved, align, pad, kind, marker, length = struct.unpack_from(">IIIBBH", record)
        if length == 0:
            port.require(record[:168] == bytes(168), "Nonempty unused VTBL record")
            continue
        port.require(0 < length < 128 and align == 1 and pad == 0 and kind == 1
                     and marker == 0 and record[144] in (0, AUTORESIZE), "Unsupported VTBL fields")
        name = record[16:16 + length].decode("ascii")
        port.require(name not in volumes and reserved > 0, "Duplicate name/empty reservation")
        mapping = blocks.pop(vol, {})
        port.require(all(n < reserved for n in mapping), "LEB exceeds volume reservation")
        high = max(mapping, default=-1)
        data = b"".join(mapping.get(n, b"\xff" * LEB) for n in range(high + 1))
        volumes[name] = {"id": vol, "reserved_pebs": reserved,
                         "flags": record[144], "mapped_pebs": len(mapping), "data": data}
    port.require(not blocks, "PEBs reference an absent volume")
    port.require(sum(v["flags"] == AUTORESIZE for v in volumes.values()) <= 1,
                 "Multiple autoresize volumes")
    return {"image_seq": next(iter(image_sequences)), "pebs": len(blob) // PEB,
            "volumes": volumes}


def _validate_against_official_ubi(reference: bytes) -> dict[str, Any]:
    """Byte-for-byte header/record checks against the real RA81 source image."""
    parsed = inspect_ubi(reference)
    port.require(port.sha(parsed["volumes"]["kernel"]["data"]) == port.FIT_SHA256,
                 "Reference UBI does not contain the identified official kernel")
    for offset in range(0, len(reference), PEB):
        block = reference[offset:offset + PEB]
        ec = struct.unpack_from(">Q", block, 8)[0]
        seq = struct.unpack_from(">I", block, 24)[0]
        port.require(_ec_header(ec, seq) == block[:64], "EC encoder differs from reference")
        vid = block[VID_OFFSET:VID_OFFSET + 64]
        vol, lnum = struct.unpack_from(">II", vid, 8)
        ds, used, pad, crc = struct.unpack_from(">4I", vid, 20)
        sqnum, = struct.unpack_from(">Q", vid, 40)
        encoded = _vid_header(vol, lnum, vol_type=vid[5], copy_flag=vid[6], compat=vid[7],
                              data_size=ds, used_ebs=used, data_pad=pad, data_crc=crc, sqnum=sqnum)
        port.require(encoded == vid, "VID encoder differs from reference")
    layout = reference[DATA_OFFSET:DATA_OFFSET + VTBL_COUNT * VTBL_SIZE]
    for vol in range(VTBL_COUNT):
        record = layout[vol * VTBL_SIZE:(vol + 1) * VTBL_SIZE]
        reserved, _, _, _, _, length = struct.unpack_from(">IIIBBH", record)
        name = record[16:16 + length].decode("ascii")
        port.require(_vtbl_record(name, reserved, flags=record[144]) == record,
                     "VTBL encoder differs from reference")
    return {"method": "Python standard UBI EC/VID/VTBL encoding; no external ubinize command",
            "reference_sha256": port.sha(reference),
            "reference_pebs_checked": len(reference) // PEB,
            "official_kernel_identity_verified": True,
            "ec_vid_vtbl_byte_identical_roundtrip": True}


def build_ubi(kernel_fit: bytes, rootfs: bytes) -> tuple[bytes, dict[str, Any]]:
    """Pack two populated dynamic volumes plus empty autoresizing rootfs_data."""
    port.require(bool(kernel_fit) and bool(rootfs), "Empty kernel/rootfs")
    counts = [math.ceil(len(kernel_fit) / LEB), math.ceil(len(rootfs) / LEB)]
    image_pebs = 2 + sum(counts)
    minimum = image_pebs + BAD_AND_RUNTIME_RESERVE_PEBS + EXTRA_INTERNAL_PEBS + MIN_DATA_LEBS
    port.require(minimum <= SLOT_SIZE // PEB, "Rootfs leaves insufficient data/reserve space")
    seq = int.from_bytes(hashlib.sha256(kernel_fit + rootfs).digest()[:4], "big") or 1
    records = [_vtbl_record("kernel", counts[0]), _vtbl_record("ubi_rootfs", counts[1]),
               _vtbl_record("rootfs_data", 1, flags=AUTORESIZE)]
    records += [_vtbl_record()] * (VTBL_COUNT - len(records))
    table = b"".join(records)
    chunks = [_peb(table, LAYOUT_ID, n, seq, compat=LAYOUT_COMPAT) for n in (0, 1)]
    for vol, data in enumerate((kernel_fit, rootfs)):
        chunks += [_peb(data[n * LEB:(n + 1) * LEB], vol, n, seq)
                   for n in range(counts[vol])]
    blob = b"".join(chunks)
    decoded = inspect_ubi(blob)
    for name, original in (("kernel", kernel_fit), ("ubi_rootfs", rootfs)):
        actual = decoded["volumes"][name]["data"]
        port.require(actual[:len(original)] == original and
                     actual[len(original):] == b"\xff" * (len(actual) - len(original)),
                     "UBI payload roundtrip failed")
    data_vol = decoded["volumes"]["rootfs_data"]
    port.require(data_vol["mapped_pebs"] == 0 and data_vol["flags"] == AUTORESIZE,
                 "Data volume must start empty and autoresize on attach")
    return blob, {"size": len(blob), "sha256": port.sha(blob), "image_seq": seq,
                  "target_offset": hex(SLOT_OFFSET), "target_size": SLOT_SIZE,
                  "geometry": {"peb": PEB, "leb": LEB, "min_io": MIN_IO,
                               "vid_offset": VID_OFFSET, "data_offset": DATA_OFFSET},
                  "volumes": [{"id": 0, "name": "kernel", "type": "dynamic",
                                "reserved_pebs": counts[0], "payload_size": len(kernel_fit),
                                "payload_sha256": port.sha(kernel_fit)},
                               {"id": 1, "name": "ubi_rootfs", "type": "dynamic",
                                "reserved_pebs": counts[1], "payload_size": len(rootfs),
                                "payload_sha256": port.sha(rootfs)},
                               {"id": 2, "name": "rootfs_data", "type": "dynamic",
                                "initial_reserved_pebs": 1, "autoresize": True,
                                "initial_mapped_pebs": 0}],
                  "capacity_budget": {"slot_pebs": SLOT_SIZE // PEB, "image_pebs": image_pebs,
                                      "conservative_bad_runtime_reserve_pebs": BAD_AND_RUNTIME_RESERVE_PEBS,
                                      "extra_internal_pebs": EXTRA_INTERNAL_PEBS,
                                      "minimum_data_lebs": MIN_DATA_LEBS,
                                      "data_lebs_after_budget": SLOT_SIZE // PEB - image_pebs
                                      - BAD_AND_RUNTIME_RESERVE_PEBS - EXTRA_INTERNAL_PEBS},
                  "notes": ["Unmapped rootfs_data is empty, not a preformatted UBIFS filesystem",
                            "Autoresize and first UBIFS mount change only the new target slot",
                            "Actual data capacity depends on the bootloader/kernel UBI reserve policy",
                            "This is raw UBI, not a Xiaomi HDR1 or H3C web-upgrade container"]}


def _compact_size(size: int) -> str:
    if size % (1024 * 1024) == 0:
        return f"{size // (1024 * 1024)}m"
    port.require(size % 1024 == 0, "MTD size is not KiB-aligned")
    return f"{size // 1024}k"


def _mtdparts(partitions: list[dict[str, Any]]) -> str:
    cursor, terms = 0, []
    for part in sorted(partitions, key=lambda p: p["offset"]):
        port.require(part["offset"] == cursor, "Compact map requires contiguous physical partitions")
        port.require(not any(c in part["name"] for c in "(),;"), "Invalid MTD label")
        term = _compact_size(part["size"]) + f"({part['name']})"
        terms.append(term + ("ro" if part["read_only"] else ""))
        cursor += part["size"]
    port.require(cursor == port.FLASH_SIZE, "Partition map does not cover the physical NAND")
    return "mtdparts=qcom_nand.0:" + ",".join(terms)


def _partition_fdt(base_dtb: bytes, mibib: bytes, *, read_only: bool, reclaim_stock_slot: bool = False) -> tuple[bytes, dict[str, Any]]:
    base, metadata = port.build_h3c_readonly_fdt(base_dtb, mibib)
    before = port.raw_fdt_properties(base)

    tree = fdt.parse_dtb(base)
    parts = [dict(p) for p in metadata["partitions"]]
    writable = set() if read_only else {"rootfs", "xq_nvram", "bdata"}
    if reclaim_stock_slot:
        port.require(not read_only, "User storage requires a writable build")
        slot = next(part for part in parts if part["offset"] == STOCK_SLOT_OFFSET)
        port.require(slot["name"] == "rootfs_1" and slot["size"] == SLOT_SIZE,
                     "Unexpected original slot geometry")
        slot["name"] = "user_storage"
        writable.add("user_storage")
    for part in parts:
        part["read_only"] = part["name"] not in writable
        if not part["read_only"]:
            tree.remove_property("read-only", part["dt_path"])
    mapping = _mtdparts(parts)
    chip = "/soc/qpic-nand@79b0000/nandcs@0"
    tree.set_property("linux,part-probe", "cmdlinepart", chip)
    if not read_only:
        tree.set_property("bootargs", KERNEL_BASE_BOOTARGS, "/chosen")
        for name in ("linux,initrd-start", "linux,initrd-end"):
            if tree.exist_property(name, "/chosen"):
                tree.remove_property(name, "/chosen")
    extra = mapping if read_only else PERSISTENT_EXTRA_ARGS + " " + mapping
    append = " " + extra  # scan_chosen uses strlcat; it does not insert a space.
    tree.set_property("bootargs-append", append, "/chosen")
    base_args = tree.get_property("bootargs", "/chosen").data[0]
    port.require(len(base_args.encode()) + len(append.encode()) + 1 <= 1024,
                 "DT command line exceeds the real kernel's 1024-byte limit")
    port.require(256 + len(append.encode()) + 1 <= 1024,
                 "Insufficient headroom for bootipq-supplied base arguments")
    result = tree.to_dtb()
    after = port.raw_fdt_properties(result)
    allowed = {(chip, "linux,part-probe"), ("/chosen", "bootargs"),
               ("/chosen", "bootargs-append"), ("/chosen", "linux,initrd-start"),
               ("/chosen", "linux,initrd-end")}
    allowed |= {(p["dt_path"], "read-only") for p in parts}
    changed = [k for k in before.keys() | after.keys() if before.get(k) != after.get(k)]
    port.require(all(k in allowed for k in changed), "Unrelated persistent DT change")
    port.require(port._fdt_reservations(result) == port._fdt_reservations(base),
                 "Memory reservation map changed")
    port.require(after[chip, "linux,part-probe"] == b"cmdlinepart\0", "Wrong parser priority")
    for part in parts:
        actual = (part["dt_path"], "read-only") in after
        port.require(actual == part["read_only"], "DT/cmdline read-only maps disagree")
    protected = [p for p in parts if p["origin"] == "original_physical_mibib"
                 and p["offset"] != SLOT_OFFSET and p["name"] != "user_storage"]
    port.require(all(p["read_only"] for p in protected), "Original H3C area became writable")
    return result, {"kind": "readonly_probe" if read_only else "persistent_slot0",
                    "sha256": port.sha(result), "base_sha256": port.sha(base),
                    "partitions": parts, "mtdparts": mapping, "bootargs": base_args,
                    "bootargs_append": append, "command_line_limit": 1024,
                    "dt_combined_length_with_nul": len(base_args) + len(append) + 1,
                    "maximum_bootloader_base_length": 1023 - len(append),
                    "parser": "cmdlinepart only; U-Boot partition node fixes are not authoritative",
                    "rootfs_name_is_fixed_physical_slot0": True,
                    "required_runtime_checks": [
                        "After bootm prep verify bootargs-append survives and no command line truncation occurs",
                        "After boot verify /proc/cmdline contains the complete qcom_nand.0 map",
                        "Verify all 24 MTD names, offsets, lengths, flags and ECC8/512 before starting vendor services",
                        "Verify the writable flags match the selected partition map",
                        "Do not apply Xiaomi flag_boot_rootfs to H3C slot selection",
                    ]}


def make_kernel_fit(kernel_lzma: bytes, dtb: bytes) -> bytes:

    tree = fdt.FDT()
    tree.set_property("description", "H3C RC3000 D0 Y2 Xiaomi port; physical slot 0")
    tree.set_property("#address-cells", 1)
    for name, payload, kind, compression in (("kernel@1", kernel_lzma, "kernel", "lzma"),
                                             ("fdt@mp02.1", dtb, "flat_dt", "none")):
        path = "/images/" + name
        for key, value in (("description", name), ("type", kind), ("arch", "arm"),
                           ("compression", compression)):
            tree.set_property(key, value, path)
        if kind == "kernel":
            tree.set_property("os", "linux", path)
            tree.set_property("load", 0x41208000, path)
            tree.set_property("entry", 0x41208000, path)
        tree.add_item(fdt.PropBytes("data", data=payload), path)
        for number, algo, value in ((1, "crc32", struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF)),
                                    (2, "sha1", hashlib.sha1(payload).digest())):
            hp = path + f"/hash@{number}"
            tree.set_property("algo", algo, hp)
            tree.add_item(fdt.PropBytes("value", data=value), hp)
    tree.set_property("default", "config@mp02.1", "/configurations")
    for key, value in (("description", "H3C RC3000 physical slot 0"),
                       ("kernel", "kernel@1"), ("fdt", "fdt@mp02.1")):
        tree.set_property(key, value, "/configurations/config@mp02.1")
    blob = tree.to_dtb(version=17, last_comp_version=16, boot_cpuid_phys=0)
    props = port.raw_fdt_properties(blob)
    for name, original in (("kernel@1", kernel_lzma), ("fdt@mp02.1", dtb)):
        path = "/images/" + name
        port.require(props[path, "data"] == original, "FIT payload serialization changed")
        port.require(props[path + "/hash@1", "value"] == struct.pack(">I", zlib.crc32(original) & 0xFFFFFFFF)
                     and props[path + "/hash@2", "value"] == hashlib.sha1(original).digest(), "FIT hash mismatch")
    return blob


def validate_rootfs(rootfs: bytes) -> dict[str, Any]:

    fs = SquashFS(io.BytesIO(rootfs))
    port.require(fs.major == 4 and fs.sb.compression == 4 and fs.size <= len(rootfs),
                 "Expected complete SquashFS 4 with XZ compression")
    init_hashes = {}
    for path in ("/init", "/sbin/h3c-init"):
        try:
            node = fs.get(path)
            if node.is_symlink():
                node = node.link_inode
        except Exception as exc:
            raise ValueError(f"Persistent rootfs must supply executable {path}") from exc
        port.require(node.is_file() and node.mode & stat.S_IXUSR, f"Rootfs {path} is not executable")
        init = node.open().read()
        port.require(init.startswith(b"#!") or init.startswith(b"\x7fELF\x01\x01"),
                     f"Unexpected {path} format")
        port.require(not any(x in init for x in (b"RAM_PROBE_ISOLATION_FAILED", b"RAM_ISOLATION_FAILED",
                                                b"USERSPACE_RAM_ISOLATION_FAILED")),
                     "RAM-only isolation init cannot boot a persistent NAND system")
        init_hashes[path] = port.sha(init)
    try:
        factory_identity = fs.get('/usr/lib/h3c-services/factory-identity.lua').is_file()
    except (KeyError, FileNotFoundError):
        factory_identity = False
    return {"sha256": port.sha(rootfs), "size": len(rootfs), "squashfs_bytes_used": fs.size,
            "per_device_factory_identity": factory_identity,
            "block_size": fs.block_size, "init_sha256": init_hashes["/init"],
            "kernel_init_path": "/sbin/h3c-init", "init_paths_sha256": init_hashes,
            "runtime_contract": ["/init verifies the actual MTD map before vendor services",
                                 "Mount the rootfs_data UBI volume as /data; do not format original H3C regions",
                                 "Seed MAC/identity from this H3C's factory data, never CR8808 factory records",
                                 "Disable stock Xiaomi OTA, recovery-format and boot-slot writers"],
            "runtime_contract_tested": False}


def set_rc3000_board_wiring(tree):
    gpio_controller = '/soc/pinctrl@1000000'
    gpio = tree.get_property('phandle', gpio_controller).data[0]
    for node in ('dp1', 'dp2'):
        path = '/soc/' + node
        for name in ('local-mac-address', 'mac-address'):
            if tree.exist_property(name, path):
                tree.remove_property(name, path)

    # Xiaomi's system and network LED names on the RC3000's red/green outputs.
    tree.set_property('compatible', 'gpio-leds', '/soc/leds')
    for label, pin, state in [('led_yellow', 17, 'on'), ('led_blue', 19, 'off'),
                              ('net_yellow', 23, 'off'), ('net_blue', 24, 'off')]:
        path = '/soc/leds/' + label
        tree.set_property('label', label, path)
        tree.set_property('gpio', [gpio, pin, 0], path)
        tree.set_property('default-state', state, path)


def set_rc3000_buttons(tree):
    keys = '/soc/gpio_keys'
    mesh = keys + '/button@1'
    assert tree.get_property('gpios', mesh).data[1:] == [38, 1]
    # The H3C WPS key occupies the physical pairing role of the AX3000 Mesh key.
    tree.set_property('label', 'mesh', mesh)
    tree.set_property('linux,code', 265, mesh)

    gpio_controller = '/soc/pinctrl@1000000'
    reset_group = gpio_controller + '/reset_button_pins/reset_button'
    assert tree.get_property('pins', reset_group).data == ['gpio34']
    gpio = tree.get_property('phandle', gpio_controller).data[0]
    reset = keys + '/button@2'
    tree.set_property('label', 'rest', reset)
    tree.set_property('linux,code', 408, reset)
    tree.set_property('gpios', [gpio, 34, 1], reset)
    tree.set_property('linux,input-type', 1, reset)
    tree.set_property('debounce-interval', 60, reset)


def build_image(rootfs: bytes, ra81_ubi: bytes, vendor_fit: bytes, base_dtb: bytes, mibib: bytes) -> dict:
    fs = validate_rootfs(rootfs)
    port.require(fs['per_device_factory_identity'], 'Expected the RC3000 native root filesystem')
    tooling = _validate_against_official_ubi(ra81_ubi)
    payload, kernel = port.prepare_ra81_kernel(vendor_fit)
    dtb, dt = _partition_fdt(base_dtb, mibib, read_only=False)
    tree = fdt.parse_dtb(dtb)
    set_rc3000_board_wiring(tree)
    set_rc3000_buttons(tree)
    dtb = tree.to_dtb()
    dt['sha256'] = port.sha(dtb)
    fit = make_kernel_fit(payload, dtb)
    ubi, ubi_manifest = build_ubi(fit, rootfs)
    manifest = {'target': 'H3C RC3000 D0 Y2 / VER.A', 'kernel': kernel, 'rootfs': fs,
                'fdt': dt, 'ubi': ubi_manifest, 'ubi_tooling': tooling,
                'fit_sha256': port.sha(fit), 'kernel_fit_size': len(fit),
                'bootconfig_included': False, 'stock_slot_reused_as_user_storage': False}
    return {'h3c-rc3000-xiaomi-slot0.ubi': ubi, 'kernel.itb': fit, 'h3c-mp02.1.dtb': dtb,
            'manifest': manifest}
