"""Makes a two-partition version of the Watford Electronics IDEFS 2.10 ROM (Acorn A3000 IDE interface).

    python two_partitions.py  your_rom_dump.bin  [output.bin]  [--64k]

You supply a dump of your own ROM (32 KB, a 27C256). This file holds only the changes: 160 bytes of
new code and three changed instructions. It contains none of Watford's ROM, and the image it writes
does, so keep that image for your own machine.

What the changed ROM does: when the master drive's shape, as set in IDEForm, holds more than
1,048,576 sectors (512 MB), the first free drive slot becomes a second FileCore drive on the same
card, starting 512 MB in. With one card fitted that is drive :5, next to :4. The first disc is not
touched. The second one has to be formatted from the 512 MB point; ArcDrive does that ("Second part
of the card"). IDEForm must hold the card's real shape for drive 4, or :5 gives "Bad drive".

--64k writes the image twice over (64 KB) for a 27C512 used in the 27C256 socket.

Tested on an A3000 (RISC OS 3.10) with a 1 GB CompactFlash card, and in an ARM2 interpreter against
a model of the drive. Only for the ROM whose check sum is below.
"""
import hashlib
import struct
import sys

SHA256 = '2ab2881455a43272058aa03984ede5248ddcae5b8a1275bc844e72cbb46e6707'       # the IDEFS 2.10 dump this was written for
DIR = 0x800                                     # the ROM's chunk directory
MOD1, MOD1_LEN = 0x900, 0x3684                  # the IDEFS module
MOD2, MOD2_LEN = 0x3F84, 0x0F24                 # the IDEFiler module, which moves up to make room

# The new code, put on the end of the IDEFS module. ARM assembler source:
#
#   P1: ldrb r7, [sl, #7]             ; which part of the drive this drive record is (0 or 1)
#       add  sb, sb, r7, lsl #20      ; sector number + 1,048,576 for the second part
#       ldrb r7, [r5, #2]             ; the instruction the call replaced
#       mov  pc, lr
#   P2: bic  r6, r6, #0xE0000000      ; an error's address: back to an address within the part
#       bic  r0, r2, #0xE0000000      ; the instruction the call replaced
#       mov  pc, lr
#   P3: mov  r0, #0                   ; byte 7 of a drive record is unused by the ROM: 0 in all four
#       strb r0, [ip, #0x2F]
#       strb r0, [ip, #0x3F]
#       strb r0, [ip, #0x4F]
#       strb r0, [ip, #0x5F]
#       ldr  r1, [ip, #0x28]          ; is there a first drive?
#       teq  r1, #0
#       beq  done
#       ldrb r1, [ip, #0x32]          ; its sectors per track,
#       ldrb r2, [ip, #0x33]          ; heads
#       mul  r3, r1, r2
#       ldr  r1, [ip, #0x34]          ; and cylinders (16 bits)
#       bic  r1, r1, #0xFF000000
#       bic  r1, r1, #0x00FF0000
#       mul  r2, r3, r1
#       cmp  r2, #0x100000            ; more than 512 MB?
#       bls  done
#       add  r5, ip, #0x38            ; look for the first free slot after it
#       add  r6, ip, #0x68
#   look: ldr r1, [r5]
#       teq  r1, #0
#       beq  found
#       add  r5, r5, #0x10
#       cmp  r5, r6
#       blt  look
#       b    done
#   found: add r1, ip, #0x28
#       ldm  r1, {r2, r3, r4, r7}     ; a copy of the first drive's record
#       stm  r5, {r2, r3, r4, r7}
#       mov  r1, #1
#       strb r1, [r5, #7]             ; marked as the second part
#   done: pop {r1-r8, lr}             ; the two instructions the branch replaced
#       bics pc, lr, #0x10000000
CODE = bytes.fromhex(
    '0770dae5079a89e00270d5e50ef0a0e1'
    '0e62c6e30e02c2e30ef0a0e10000a0e3'
    '2f00cce53f00cce54f00cce55f00cce5'
    '28109ce5000031e31600000a3210dce5'
    '3320dce5910203e034109ce5ff14c1e3'
    'ff18c1e3930102e0010652e30d00009a'
    '38508ce268608ce2001095e5000031e3'
    '0300000a105085e2060055e1f9ffffba'
    '040000ea28108ce29c0091e89c0085e8'
    '0110a0e30710c5e5fe41bde801f2dee3')
P1, P2, P3 = 0x3F84, 0x3F94, 0x3FA0       # where the three routines land

# The three instructions replaced: (address, what must be there, calls or branches to, is a call)
HOOKS = [(0x34B8, 0xE5D57002, P1, True),        # in the address to cylinder/head/sector routine
         (0x3914, 0xE3C2020E, P2, True),        # in the routine that works out where an error was
         (0x1DA4, 0xE8BD41FE, P3, False)]       # the exit of the routine that fills the drive records


def branch(at, to, link):
    return (0xEB000000 if link else 0xEA000000) | ((to - at - 8) >> 2 & 0xFFFFFF)


def patch(rom):
    if len(rom) == 0x10000 and rom[:0x8000] == rom[0x8000:]:
        rom = rom[:0x8000]
    if len(rom) != 0x8000:
        raise ValueError('The ROM dump should be 32,768 bytes long; this is %d.' % len(rom))
    if hashlib.sha256(rom).hexdigest() != SHA256:
        raise ValueError('This is not the IDEFS 2.10 ROM the changes were written for (or it has '
                         'been changed already). Nothing was written.')
    d = bytearray(rom)
    n = len(CODE)
    assert (P1, P2, P3) == (MOD1 + MOD1_LEN, MOD1 + MOD1_LEN + 16, MOD1 + MOD1_LEN + 28)
    assert struct.unpack_from('<I', d, 0x1DA8)[0] == 0xE3DEF201
    assert set(d[MOD2 + MOD2_LEN:]) == {0xFF} and MOD2 + MOD2_LEN + n <= 0x8000
    for at, was, to, link in HOOKS:
        assert struct.unpack_from('<I', d, at)[0] == was
    filer = bytes(d[MOD2:MOD2 + MOD2_LEN])
    d[MOD2:MOD2 + n] = CODE
    d[MOD2 + n:MOD2 + n + MOD2_LEN] = filer
    struct.pack_into('<II', d, DIR, 0x81 | (MOD1_LEN + n) << 8, MOD1 - DIR)
    struct.pack_into('<II', d, DIR + 8, 0x81 | MOD2_LEN << 8, MOD2 + n - DIR)
    for at, was, to, link in HOOKS:
        struct.pack_into('<I', d, at, branch(at, to, link))
    return bytes(d)


def main(args):
    double = '--64k' in args
    args = [a for a in args if a != '--64k']
    if not args:
        print(__doc__)
        return 2
    out = args[1] if len(args) > 1 else 'IDEFS_2.10_two_partitions%s.bin' % ('_27C512' if double else '')
    try:
        with open(args[0], 'rb') as f:
            image = patch(f.read())
    except (OSError, ValueError) as e:
        print(e)
        return 1
    with open(out, 'wb') as f:
        f.write(image * 2 if double else image)
    print('Wrote %s (%d bytes). Byte sum for the programmer: %08X' % (
        out, len(image) * (2 if double else 1), sum(image) * (2 if double else 1)))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
