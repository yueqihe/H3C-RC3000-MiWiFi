"""Build the RC3000 port using locally supplied firmware inputs."""

import argparse
import json
from pathlib import Path
import shutil

from image import _partition_fdt, build_image, inspect_ubi
from kernel import make_base_dtb, require, sha
from rootfs import assemble_native, squashfs


RA81_ROOT_SHA256 = '0abb01ef3eba7005c8620a397c9eaeb26470b47f57497dd81ae7d3d2cf0329ec'
RA81_HDR1_SHA256 = 'da4eabb4fa02789f8dfed4d6421e8e7c384a956c3011194f14905655f0646409'
RA81_UBI_SHA256 = '75dbf883b32733240fae2ffb71290bebe04a98d7ed2845c1c1b7cad17bda73cc'


def load_ra81_ubi(path: Path) -> bytes:
    data = path.read_bytes()
    if data.startswith(b'HDR1'):
        require(sha(data) == RA81_HDR1_SHA256, 'Unrecognized RA81 1.0.68 HDR1 image')
        start, length = 692, 23_461_888
        data = data[start:start + length]
    require(sha(data) == RA81_UBI_SHA256, 'Unrecognized RA81 1.0.68 UBI image')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ra81', type=Path, required=True, help='Redmi AX3000 RA81 1.0.68 HDR1 or raw UBI')
    parser.add_argument('--h3c-kernel', type=Path, required=True, help='FIT from the original H3C kernel volume')
    parser.add_argument('--h3c-mibib', type=Path, required=True, help='Original H3C 0:MIBIB partition')
    parser.add_argument('--h3c-wifi', type=Path, required=True, help='SquashFS from the original H3C wifi_fw volume')
    parser.add_argument('--sqfstar', default=shutil.which('sqfstar'), help='Path to squashfs-tools sqfstar')
    parser.add_argument('--output', type=Path, required=True, help='New output directory')
    args = parser.parse_args()
    if not args.sqfstar:
        parser.error('Install squashfs-tools or pass --sqfstar')
    sqfstar = shutil.which(args.sqfstar)
    if not sqfstar:
        parser.error('sqfstar executable not found')

    ra81_ubi = load_ra81_ubi(args.ra81)
    volumes = inspect_ubi(ra81_ubi)['volumes']
    ra81_root = volumes['ubi_rootfs']['data']
    require(sha(ra81_root) == RA81_ROOT_SHA256, 'Unrecognized RA81 source root filesystem')
    mibib = args.h3c_mibib.read_bytes()
    base_dtb = make_base_dtb(args.h3c_kernel.read_bytes())
    _, layout = _partition_fdt(base_dtb, mibib, read_only=False)
    entries, files = assemble_native(ra81_root, args.h3c_wifi, layout['mtdparts'])

    args.output.mkdir(parents=True, exist_ok=False)
    rootfs = args.output / 'rootfs.squashfs'
    files['squashfs'] = squashfs(entries, rootfs, args.output, sqfstar)
    artifacts = build_image(rootfs.read_bytes(), ra81_ubi, volumes['kernel']['data'], base_dtb, mibib)
    manifest = artifacts.pop('manifest')
    manifest['rootfs_build'] = files
    manifest['outputs'] = {name: {'bytes': len(data), 'sha256': sha(data)} for name, data in artifacts.items()}
    for name, data in artifacts.items():
        (args.output / name).write_bytes(data)
    (args.output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    print(args.output / 'h3c-rc3000-xiaomi-slot0.ubi')


if __name__ == '__main__':
    main()
