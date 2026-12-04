#!/usr/bin/env python3
"""Pull the hand-tracking payload out of the PICO Emulator package without
downloading it.

The Windows emulator is published as a single 4.7 GB ZIP64 archive whose
system image alone is 11.8 GB uncompressed. The hand-tracking payload is a
folder of three files, so the useful access pattern is:

    1. HTTP Range the last 64 KB, find the ZIP64 end-of-central-directory
       (PK\\x06\\x06) and its locator (PK\\x06\\x07);
    2. Range the central directory, walk the entries, resolve the ZIP64 extra
       field so offsets above the 4 GB boundary survive;
    3. Range each wanted entry's local header, skip name + extra field, then
       Range exactly `csize` bytes and inflate.

Total transfer for the hand-tracking payload is ~4 MB instead of 4.7 GB.

Usage:
    python tools/fetch_pico.py --list                 # 6.3 by default
    python tools/fetch_pico.py --version 6.0 --list
    python tools/fetch_pico.py --out .pico-raw \\
        handtracking/hand_depth_runtime.conf \\
        handtracking/hand_detector.onnx \\
        handtracking/hand_landmarks_detector.onnx \\
        handtracking/hand_landmarker.task \\
        handtracking/libhand_landmarker.dll

Only stdlib is used; working through a proxy that supports Range works fine.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import struct
import sys
import urllib.request
import zlib

URL = (
    "https://lf-devtools.picoxr.com/obj/spatial-toolbox/online/emulator/"
    "pico_emulator_20260729_v6.0.0_win.zip"
)
PREFIX = "swan_rls_spaceos_K_pico_emulator_win64_20260729_ide/"

# 6.3 moved the hand-tracking inference from TFLite to ONNX Runtime / DirectML
# and added two .onnx models; everything else in handtracking/ is unchanged.
PACKAGES = {
    "6.3": (
        "https://lf-devtools.picoxr.com/obj/spatial-toolbox/online/emulator/"
        "pico_emulator_20261201_v6.3.0_win.zip",
        "swan_rls_spaceos_K_pico_emulator_win64_20261130/",
    ),
    "6.0": (URL, PREFIX),
}
TAIL = 1 << 16


def fetch(byte_range: str, tries: int = 5) -> bytes:
    last = None
    for _ in range(tries):
        try:
            req = urllib.request.Request(URL, headers={"Range": f"bytes={byte_range}"})
            with urllib.request.urlopen(req, timeout=300) as resp:
                return resp.read()
        except Exception as exc:  # flaky CDN, retry on short reads
            last = exc
    raise SystemExit(f"range {byte_range} failed: {last}")


def central_directory() -> tuple[bytes, int]:
    tail = fetch(f"-{TAIL}")
    locator = tail.rfind(b"PK\x06\x07")
    if locator >= 0:
        z64 = struct.unpack("<Q", tail[locator + 8 : locator + 16])[0]
        head = fetch(f"{z64}-{z64 + 55}")
        fields = struct.unpack("<IQHHIIQQQQ", head[:56])
        _, _, _, _, _, _, _, total, cd_size, cd_off = fields
    else:
        # 6.3 is under 4 GB and uses the classic end-of-central-directory record
        eocd = tail.rfind(b"PK\x05\x06")
        if eocd < 0:
            raise SystemExit("no end-of-central-directory record found")
        _, _, _, _, total, cd_size, cd_off, _ = struct.unpack(
            "<IHHHHIIH", tail[eocd : eocd + 22])
    cd = fetch(f"{cd_off}-{cd_off + cd_size - 1}")
    return cd, total


def entries(cd: bytes):
    """Yield (name, usize, csize, method, local_header_offset)."""
    pos = 0
    while pos < len(cd) - 4 and cd[pos : pos + 4] == b"PK\x01\x02":
        f = struct.unpack("<HHHHHHIIIHHHHHII", cd[pos + 4 : pos + 46])
        (_, _, _, method, _, _, _, csize, usize, fnl, efl, fcl, _, _, _, lho) = f
        name = cd[pos + 46 : pos + 46 + fnl].decode("utf-8", "replace")
        extra = cd[pos + 46 + fnl : pos + 46 + fnl + efl]
        # ZIP64 extended information: present fields appear in the documented
        # order, but only for the values that overflowed in the fixed header.
        q = 0
        while q < len(extra) - 4:
            hid, hsz = struct.unpack("<HH", extra[q : q + 4])
            if hid == 1:
                vals = extra[q + 4 : q + 4 + hsz]
                k = 0
                if usize == 0xFFFFFFFF:
                    usize = struct.unpack("<Q", vals[k : k + 8])[0]
                    k += 8
                if csize == 0xFFFFFFFF:
                    csize = struct.unpack("<Q", vals[k : k + 8])[0]
                    k += 8
                if lho == 0xFFFFFFFF:
                    lho = struct.unpack("<Q", vals[k : k + 8])[0]
            q += 4 + hsz
        yield name, usize, csize, method, lho
        pos += 46 + fnl + efl + fcl


def extract(name: str, csize: int, method: int, lho: int) -> bytes:
    header = fetch(f"{lho}-{lho + 29}")
    sig, _, _, _, _, _, _, _, _, fnl, efl = struct.unpack("<IHHHHHIIIHH", header[:30])
    if sig != 0x04034B50:
        raise SystemExit(f"{name}: local header signature mismatch at {lho}")
    start = lho + 30 + fnl + efl
    raw = fetch(f"{start}-{start + csize - 1}")
    if method == 0:
        return raw
    if method == 8:
        return zlib.decompress(raw, -15)
    raise SystemExit(f"{name}: unsupported compression method {method}")


def main() -> int:
    global URL, PREFIX
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", help="entry names, with or without the package prefix")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out", default=".pico-raw")
    ap.add_argument("--version", default="6.3", choices=sorted(PACKAGES),
                    help="which emulator package to read (default 6.3)")
    args = ap.parse_args()

    URL, PREFIX = PACKAGES[args.version]
    cd, total = central_directory()
    table = list(entries(cd))
    if args.list:
        print(f"{total} entries in the central directory")
        for name, usize, csize, method, lho in table:
            short = name[len(PREFIX):] if name.startswith(PREFIX) else name
            print(f"{usize:>14} {csize:>12} m{method} {short}")
        return 0

    if not args.names:
        ap.error("give at least one entry name, or use --list")

    wanted = {PREFIX + n if not n.startswith(PREFIX) else n for n in args.names}
    os.makedirs(args.out, exist_ok=True)
    found = 0
    for name, usize, csize, method, lho in table:
        if name not in wanted:
            continue
        data = extract(name, csize, method, lho)
        short = name[len(PREFIX):]
        dest = os.path.join(args.out, short.replace("/", os.sep))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(data)
        print(f"{len(data):>10}  sha256 {hashlib.sha256(data).hexdigest()[:16]}…  {short}")
        if len(data) != usize:
            print("  WARNING: inflated size differs from the declared size", file=sys.stderr)
        found += 1
    missing = wanted - {name for name, *_ in table}
    for name in sorted(missing):
        print(f"not in archive: {name}", file=sys.stderr)
    return 0 if found else 1


if __name__ == "__main__":
    raise SystemExit(main())
