"""Read and adapt the exact RA81 1.0.68 kernel and RC3000 D0 Y2 board data."""
from __future__ import annotations

import hashlib
import lzma
import struct
from typing import Any

import fdt


FIT_SHA256 = "93f16cece71bdff60e1b0cc7811b319ae2e950c881409ad5613b59d009809a3f"
PAYLOAD_SHA256 = "684de1e5e44aba3b569f7b32ab15da225a2f5b3cc4d6948345708bf5733243d7"
RAW_SHA256 = "f3192d69fd56924d2186f961eee5fd10f791bdc8467193d183f300c0420924cf"
DTB_SHA256 = "c85fe18a346dde3755ed2f34797ba0399b7fe2c41eaeb0bb22363ba98f3b072a"
MIBIB_SHA256 = "0b403b917823b51560a52a8b84cc8922e774dbd4530c47989b935dadfbe2e44a"
RAW_SIZE = 6_183_276
VIRTUAL_BASE = 0x81208000
ERASE_SIZE = 0x20000
FLASH_SIZE = 0x8000000
TAIL_START = 0x7D00000
NVRAM_NAME_OFFSET = 0x50E445
NVRAM_NAME_ORIGINAL = b"0:APPSBLENV\0"
NVRAM_NAME_PATCHED = b"xq_nvram\0\0\0\0"
NVRAM_NAME_POINTER_OFFSET = 0x5DC83C
BOOTARGS = ('uart_en=1 console=ttyMSM0,115200n8 rdinit=/init init=/init '
            'cnss2.bdf_integrated=0x10 cnss2.bdf_pci0=0x50 cnss2.bdf_pci1=0x50 '
            'cnss2.skip_radio_bmap=4 loglevel=7 earlycon=msm_serial_dm,0x78af000 '
            'swiotlb=1 panic=5')


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def raw_fdt_properties(blob: bytes) -> dict[tuple[str, str], bytes]:
    """Read FDT tokens independently of the serializer used below."""
    require(len(blob) >= 40, "Truncated FDT header")
    h = struct.unpack_from(">10I", blob)
    require(h[0] == 0xD00DFEED and 40 <= h[1] <= len(blob), "Invalid FDT size/magic")
    require(h[2] + h[9] <= h[1] and h[3] + h[8] <= h[1], "Invalid FDT tables")
    strings = blob[h[3]:h[3] + h[8]]
    result: dict[tuple[str, str], bytes] = {}
    stack: list[str] = []
    pos = h[2]
    while pos + 4 <= h[2] + h[9]:
        tag, = struct.unpack_from(">I", blob, pos)
        pos += 4
        if tag == 1:
            end = blob.index(0, pos, h[2] + h[9])
            stack.append(blob[pos:end].decode("ascii"))
            pos = (end + 4) & ~3
        elif tag == 2:
            require(bool(stack), "Unbalanced FDT nodes")
            stack.pop()
        elif tag == 3:
            size, nameoff = struct.unpack_from(">II", blob, pos)
            pos += 8
            require(pos + size <= h[2] + h[9], "Truncated FDT property")
            name = strings[nameoff:strings.index(0, nameoff)].decode("ascii")
            key = ("/" + "/".join(stack[1:]), name)
            require(key not in result, "Duplicate FDT property")
            result[key] = blob[pos:pos + size]
            pos = (pos + size + 3) & ~3
        elif tag == 4:
            continue
        elif tag == 9:
            require(not stack, "Unclosed FDT node")
            return result
        else:
            raise ValueError(f"Unknown FDT token {tag}")
    raise ValueError("Missing FDT end token")


def _fdt_reservations(blob: bytes) -> list[tuple[int, int]]:
    total, = struct.unpack_from(">I", blob, 4)
    offset, = struct.unpack_from(">I", blob, 16)
    entries = []
    while offset + 16 <= total:
        address, size = struct.unpack_from(">QQ", blob, offset)
        offset += 16
        if address == size == 0:
            return entries
        entries.append((address, size))
    raise ValueError("Unterminated FDT reservation map")


def load_ra81_kernel(source: bytes) -> tuple[bytes, dict[str, Any]]:
    """Extract the compressed kernel from the identified, unmodified FIT."""
    require(sha(source) == FIT_SHA256, "Unrecognized RA81 source FIT")
    props = raw_fdt_properties(source)
    image = "/images/kernel@1"
    for name, value in (("arch", b"arm\0"), ("compression", b"lzma\0"),
                        ("load", struct.pack(">I", 0x41208000)),
                        ("entry", struct.pack(">I", 0x41208000))):
        require(props.get((image, name)) == value, f"Unexpected kernel {name}")
    payload = props[image, "data"]
    require(sha(payload) == PAYLOAD_SHA256, "Unexpected compressed kernel payload")
    kernel = lzma.decompress(payload, format=lzma.FORMAT_ALONE)
    require(len(kernel) == RAW_SIZE and sha(kernel) == RAW_SHA256, "Unexpected raw kernel")
    return kernel, {"fit_sha256": FIT_SHA256,
                    "payload_sha256": PAYLOAD_SHA256, "raw_sha256": RAW_SHA256,
                    "raw_size": RAW_SIZE, "virtual_base": hex(VIRTUAL_BASE),
                    "architecture": "32-bit ARM, little endian, ARM instruction mode"}


def patch_nvram_mtd_name(kernel: bytes) -> tuple[bytes, dict[str, Any]]:
    """Redirect block 0 without changing the real H3C boot environment."""
    require(sha(kernel) == RAW_SHA256, "Unexpected raw kernel")
    require(kernel[NVRAM_NAME_OFFSET:NVRAM_NAME_OFFSET + 12] == NVRAM_NAME_ORIGINAL,
            "NVRAM redirection is already applied")
    pointer = struct.pack("<I", VIRTUAL_BASE + NVRAM_NAME_OFFSET)
    references = [i for i in range(len(kernel) - 3) if kernel.startswith(pointer, i)]
    require(references == [NVRAM_NAME_POINTER_OFFSET], "Unexpected NVRAM name references")
    table = 0x817E4838 - VIRTUAL_BASE
    require(struct.unpack_from("<I", kernel, table + 12)[0] == 0 and
            struct.unpack_from("<I", kernel, table + 16)[0] == 0x10000,
            "Unexpected NVRAM block offset/length")
    out = bytearray(kernel)
    out[NVRAM_NAME_OFFSET:NVRAM_NAME_OFFSET + 12] = NVRAM_NAME_PATCHED
    result = bytes(out)
    require(result[:NVRAM_NAME_OFFSET] == kernel[:NVRAM_NAME_OFFSET] and
            result[NVRAM_NAME_OFFSET + 12:] == kernel[NVRAM_NAME_OFFSET + 12:],
            "NVRAM edit escaped its allocated string")
    return result, {"kind": "native_nvram_block0_mtd_redirection",
                    "input_sha256": sha(kernel), "output_sha256": sha(result),
                    "offset": hex(NVRAM_NAME_OFFSET), "size": 12,
                    "before_hex": NVRAM_NAME_ORIGINAL.hex(),
                    "after_hex": NVRAM_NAME_PATCHED.hex(),
                    "unique_reference_offset": hex(NVRAM_NAME_POINTER_OFFSET),
                    "mtd_name": "xq_nvram", "record_size": 0x10000,
                    "format": "LE32 CRC32 over remaining 65532 bytes; NUL-separated key=value",
                    "real_h3c_appsblenv_untouched": True}


def prepare_ra81_kernel(vendor_fit: bytes) -> tuple[bytes, dict[str, Any]]:
    raw, identity = load_ra81_kernel(vendor_fit)
    raw, nvram = patch_nvram_mtd_name(raw)
    payload = lzma.compress(raw, format=lzma.FORMAT_ALONE, preset=6)
    require(lzma.decompress(payload, format=lzma.FORMAT_ALONE) == raw, "LZMA round trip failed")
    return payload, {"identity": identity, "nvram": nvram, "readonly": None,
                     "read_only": False, "raw_sha256": sha(raw),
                     "payload_sha256": sha(payload), "payload_size": len(payload)}


def parse_mibib(mibib: bytes) -> list[dict[str, Any]]:
    require(sha(mibib) == MIBIB_SHA256, "Unrecognized H3C MIBIB backup")
    require(struct.unpack_from("<4I", mibib, 0x800) ==
            (0x55EE73AA, 0xE35EBDDB, 4, 21), "Unexpected MIBIB table header")
    partitions = []
    for index in range(21):
        offset = 0x810 + index * 28
        name = mibib[offset:offset + 16].split(b"\0", 1)[0].decode("ascii")
        start, length, attributes = struct.unpack_from("<3I", mibib, offset + 16)
        partitions.append({"name": name, "offset": start * ERASE_SIZE,
                           "size": length * ERASE_SIZE, "mibib_attributes": attributes,
                           "origin": "original_physical_mibib", "read_only": True})
    require(partitions[15]["offset"] == 0x900000 and
            partitions[16]["offset"] == 0x3100000, "Unexpected physical rootfs slots")
    require(max(p["offset"] + p["size"] for p in partitions) == TAIL_START,
            "Unexpected original partition end")
    return partitions


def make_base_dtb(stock_fit: bytes) -> bytes:
    """Derive the board DT from the target's original H3C FIT."""
    original = raw_fdt_properties(stock_fit)['/images/fdt@mp02.1', 'data']
    tree = fdt.parse_dtb(original)
    require(raw_fdt_properties(tree.to_dtb()) == raw_fdt_properties(original),
            'FDT library changed the original board properties')
    for path in ('/soc/qpic-nand@79b0000', '/soc/qpic-nand@79b0000/nandcs@0',
                 '/soc/spi@78b5000', '/soc/sdhci@7804000'):
        tree.set_property('status', 'disabled', path)
    tree.set_property('bootargs', BOOTARGS, '/chosen')
    for name in ('bootargs-append', 'linux,initrd-start', 'linux,initrd-end'):
        if tree.exist_property(name, '/chosen'):
            tree.remove_property(name, '/chosen')
    tree.set_property('reg', [0, 0x40000000, 0, 0x10000000], '/memory')
    return tree.to_dtb()


def build_h3c_readonly_fdt(base_dtb: bytes, mibib: bytes) -> tuple[bytes, dict[str, Any]]:
    """Enable NAND reads using the tested RAM DT and an entirely read-only map."""
    require(sha(base_dtb) == DTB_SHA256, "Use the identified, tested RAM-03 board DT")
    partitions = parse_mibib(mibib)
    # Four erase blocks each provide bad-block margin, not redundant records.
    partitions += [
        {"name": "xq_nvram", "offset": TAIL_START, "size": 4 * ERASE_SIZE,
         "origin": "previously_unallocated_tail", "read_only": True},
        {"name": "bdata", "offset": TAIL_START + 4 * ERASE_SIZE, "size": 4 * ERASE_SIZE,
         "origin": "previously_unallocated_tail", "read_only": True},
        {"name": "xq_reserved", "offset": TAIL_START + 8 * ERASE_SIZE,
         "size": FLASH_SIZE - TAIL_START - 8 * ERASE_SIZE,
         "origin": "previously_unallocated_tail", "read_only": True},
    ]
    ordered = sorted(partitions, key=lambda p: p["offset"])
    for index, part in enumerate(ordered):
        require(part["offset"] % ERASE_SIZE == 0 and part["size"] % ERASE_SIZE == 0,
                "Unaligned partition")
        require(part["size"] > 0 and part["offset"] + part["size"] <= FLASH_SIZE,
                "Out-of-range partition")
        if index:
            require(ordered[index - 1]["offset"] + ordered[index - 1]["size"] <= part["offset"],
                    "Overlapping physical partitions")

    before = raw_fdt_properties(base_dtb)
    tree = fdt.parse_dtb(base_dtb)
    require(raw_fdt_properties(tree.to_dtb()) == before, "FDT serializer changes property bytes")
    controller = "/soc/qpic-nand@79b0000"
    chip = controller + "/nandcs@0"
    partpath = chip + "/partitions"
    require(tree.exist_node(chip) and not tree.get_node(chip).nodes,
            "Unexpected existing partition children")
    tree.set_property("status", "okay", controller)
    tree.set_property("status", "okay", chip)
    tree.set_property("nand-ecc-strength", 8, chip)
    tree.set_property("nand-ecc-step-size", 512, chip)
    tree.set_property("linux,part-probe", "ofpart", chip)
    tree.set_property("compatible", "fixed-partitions", partpath)
    tree.set_property("#address-cells", 1, partpath)
    tree.set_property("#size-cells", 1, partpath)
    for part in partitions:
        path = partpath + f"/partition@{part['offset']:x}"
        tree.set_property("label", part["name"], path)
        tree.set_property("reg", [part["offset"], part["size"]], path)
        tree.set_property("read-only", None, path)
        part["dt_path"] = path
    dtb = tree.to_dtb()
    after = raw_fdt_properties(dtb)
    reservations = _fdt_reservations(base_dtb)
    require(_fdt_reservations(dtb) == reservations, "FDT reservation map changed")
    allowed = {(controller, "status"), (chip, "status"), (chip, "nand-ecc-strength"),
               (chip, "nand-ecc-step-size"), (chip, "linux,part-probe")}
    changes = [k for k in before.keys() | after.keys() if before.get(k) != after.get(k)]
    require(all(k in allowed or k[0] == partpath or k[0].startswith(partpath + "/")
                for k in changes), "Unexpected unrelated board DT modification")
    for part in partitions:
        require(after.get((part["dt_path"], "read-only")) == b"", "Writable partition generated")
        require(after[part["dt_path"], "reg"] == struct.pack(">II", part["offset"], part["size"]),
                "Partition serialization mismatch")
    for other_storage in ("/soc/spi@78b5000", "/soc/sdhci@7804000"):
        require(after[other_storage, "status"] == b"disabled\0", "Other storage must stay disabled")
    return dtb, {"kind": "first_nand_readonly_probe_dt", "input_sha256": sha(base_dtb),
                  "output_sha256": sha(dtb), "all_partitions_read_only": True,
                  "nand_ecc_strength": 8, "nand_ecc_step_size": 512,
                  "partition_source": "physical MIBIB, not dynamically renamed SMEM labels",
                  "partitions": partitions, "bad_block_margin_is_not_redundancy": True,
                  "reservation_map_preserved": True,
                  "reservation_map": [[hex(a), hex(s)] for a, s in reservations],
                  "property_changes": [list(k) for k in sorted(changes)],
                  "required_pre_go_checks": [
                      "Use the matching entry-guarded kernel; read-only child flags do not protect a writable master device",
                      "After bootm prep, confirm NAND ECC8/512, linux,part-probe=ofpart and all 24 read-only partition nodes",
                      "Check U-Boot has not replaced, removed, appended conflicting or dynamically renamed partition nodes",
                      "Verify all physical offsets; preserve SPI/SDHCI disabled, RAM initrd and tested radio settings",
                      "This static map is for a RAM probe: do not reuse bootipq's dynamic ubi.mtd=rootfs for arbitrary slots",
                  ], "runtime_validation_pending": True}
