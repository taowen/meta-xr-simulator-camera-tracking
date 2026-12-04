#!/usr/bin/env python3
"""Carve an ELF image out of a raw disk image and report its shape.

The PICO emulator's guest libraries live inside system.img, which is an
ext4 volume wrapped in a GPT partition table.  We do not need a filesystem
driver to get the bytes out: an AArch64 shared object is a contiguous ELF
file, and its own headers tell us exactly how long it is.  So given a byte
offset where the ELF magic sits, we can compute the extent and copy it.

Extent is the max of:
  - every section's sh_offset + sh_size (SHT_NOBITS excluded, it has no file bytes)
  - every program header's p_offset + p_filesz
  - the section header table itself (shoff + shnum * shentsize)

    python tools/pico_extract_so.py --img system.img --offset 0x132D84000 \
        --out libopenmr-backend.so --list

Reads only a few hundred kilobytes of headers plus the carve itself, so it
is usable against a 7 GB image without loading it.

Caveat: a carve is only correct when the bytes really are contiguous.  For a
library stored inside an APK that itself sits on ext4, they may not be.  The
libopenmr-backend.so carve at 0x132D84000 looks fine (valid ELF header, valid
size) but fails the zip CRC check and yields an all-zero section header table.
Verify with the zip local header's crc32/usize; when it mismatches, go through
the filesystem instead (GPT -> super -> ext4 -> APK).
"""

import argparse
import struct
import sys

ELF_MAGIC = b"\x7fELF"
SHT_NOBITS = 8
PT_LOAD = 1

SH_TYPE = {
    0: "NULL", 1: "PROGBITS", 2: "SYMTAB", 3: "STRTAB", 4: "RELA",
    5: "HASH", 6: "DYNAMIC", 7: "NOTE", 8: "NOBITS", 9: "REL",
    10: "SHLIB", 11: "DYNSYM", 14: "INIT_ARRAY", 15: "FINI_ARRAY",
    16: "PREINIT_ARRAY", 17: "GROUP", 18: "SYMTAB_SHNDX",
}

PT_TYPE = {1: "LOAD", 2: "DYNAMIC", 3: "INTERP", 4: "NOTE", 6: "PHDR",
           7: "TLS", 0x6474E550: "GNU_EH_FRAME", 0x6474E551: "GNU_STACK",
           0x6474E552: "GNU_RELRO"}


class Elf:
    def __init__(self, fh, base):
        self.base = base
        fh.seek(base)
        hdr = fh.read(64)
        if hdr[:4] != ELF_MAGIC:
            raise SystemExit(f"no ELF magic at {hex(base)}: {hdr[:8]!r}")
        if hdr[4] != 2 or hdr[5] != 1:
            raise SystemExit("only ELF64 little-endian is supported")
        (self.e_type, self.e_machine, _ver, self.e_entry, self.e_phoff,
         self.e_shoff, _flags, _ehsize, self.e_phentsize, self.e_phnum,
         self.e_shentsize, self.e_shnum, self.e_shstrndx) = struct.unpack_from(
            "<HHIQQQIHHHHHH", hdr, 16)

        fh.seek(base + self.e_phoff)
        ph = fh.read(self.e_phentsize * self.e_phnum)
        self.phdrs = []
        for i in range(self.e_phnum):
            (p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz,
             p_align) = struct.unpack_from("<IIQQQQQQ", ph, i * self.e_phentsize)
            self.phdrs.append(dict(type=p_type, flags=p_flags, offset=p_offset,
                                   vaddr=p_vaddr, filesz=p_filesz,
                                   memsz=p_memsz, align=p_align))

        fh.seek(base + self.e_shoff)
        sh = fh.read(self.e_shentsize * self.e_shnum)
        self.shdrs = []
        for i in range(self.e_shnum):
            (sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link,
             sh_info, sh_addralign, sh_entsize) = struct.unpack_from(
                "<IIQQQQIIQQ", sh, i * self.e_shentsize)
            self.shdrs.append(dict(name_off=sh_name, type=sh_type,
                                   flags=sh_flags, addr=sh_addr,
                                   offset=sh_offset, size=sh_size,
                                   link=sh_link, info=sh_info,
                                   entsize=sh_entsize))

        # section header string table
        strtab_off = self.shdrs[self.e_shstrndx]["offset"] if self.e_shstrndx else 0
        strtab_size = self.shdrs[self.e_shstrndx]["size"] if self.e_shstrndx else 0
        fh.seek(base + strtab_off)
        strtab = fh.read(strtab_size)
        for s in self.shdrs:
            end = strtab.find(b"\0", s["name_off"])
            s["name"] = strtab[s["name_off"]:end].decode("utf-8", "replace")

    def extent(self):
        end = self.e_shoff + self.e_shnum * self.e_shentsize
        for s in self.shdrs:
            if s["type"] != SHT_NOBITS:
                end = max(end, s["offset"] + s["size"])
        for p in self.phdrs:
            end = max(end, p["offset"] + p["filesz"])
        return end

    def summary(self):
        m = {3: "ET_DYN", 2: "ET_EXEC", 1: "ET_REL"}
        out = [f"{m.get(self.e_type, self.e_type)}  e_machine=0x{self.e_machine:x}"
               f"  entry=0x{self.e_entry:x}  size={self.extent():,} B "
               f"({self.extent() / 1048576:.2f} MiB)",
               f"phdrs={self.e_phnum}  shdrs={self.e_shnum}", "", "  PROGRAM HEADERS"]
        for i, p in enumerate(self.phdrs):
            out.append(f"   [{i}] {PT_TYPE.get(p['type'], hex(p['type'])):<12}"
                       f" off=0x{p['offset']:<9x} vaddr=0x{p['vaddr']:<10x}"
                       f" filesz=0x{p['filesz']:<9x} memsz=0x{p['memsz']:<9x}"
                       f" align=0x{p['align']:x}")
        out += ["", "  SECTIONS"]
        for s in self.shdrs:
            out.append(f"   {s['name'][:24]:<24} {SH_TYPE.get(s['type'], hex(s['type'])):<10}"
                       f" addr=0x{s['addr']:<10x} off=0x{s['offset']:<9x}"
                       f" size=0x{s['size']:<9x} entsize={s['entsize']}")
        return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--img", required=True, help="raw image containing the ELF")
    ap.add_argument("--offset", required=True, help="byte offset of \\x7fELF, e.g. 0x132D84000")
    ap.add_argument("--out", help="write the carved image here")
    ap.add_argument("--list", action="store_true", help="print headers and sections")
    ap.add_argument("--dump-strtab", metavar="SECTION",
                    help="print a section's bytes as strings (e.g. .dynstr)")
    args = ap.parse_args()

    off = int(args.offset, 0)
    with open(args.img, "rb") as fh:
        elf = Elf(fh, off)
        if args.list:
            print(elf.summary())
        if args.dump_strtab:
            sec = next((s for s in elf.shdrs if s["name"] == args.dump_strtab), None)
            if sec is None:
                raise SystemExit(f"no section {args.dump_strtab}")
            fh.seek(off + sec["offset"])
            blob = fh.read(sec["size"])
            for chunk in blob.split(b"\0"):
                if len(chunk) >= 3:
                    print(chunk.decode("utf-8", "replace"))
        if args.out:
            size = elf.extent()
            fh.seek(off)
            with open(args.out, "wb") as out:
                left = size
                while left:
                    buf = fh.read(min(1 << 20, left))
                    if not buf:
                        raise SystemExit("unexpected EOF while carving")
                    out.write(buf)
                    left -= len(buf)
            print(f"\nwrote {args.out}  {size:,} B ({size / 1048576:.2f} MiB)")


if __name__ == "__main__":
    sys.exit(main())
