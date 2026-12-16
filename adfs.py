#!/usr/bin/env python3
"""ArcDrive core: read an Acorn ADFS / FileCore hard disc ("new map", E format)
from an image file or straight from a drive.

Reading only: the code that changes a disc is in adfswrite.py.

Usage:
    python adfs.py info    SOURCE
    python adfs.py check   SOURCE
    python adfs.py ls      SOURCE [path]
    python adfs.py extract SOURCE DEST_FOLDER [path]

SOURCE is an image file (.img/.hdf), the first of a set of split parts
(name.part0), or on Windows a physical drive such as \\\\.\\PhysicalDrive2
(run as administrator for that).

Extracted files follow the HostFS naming convention used by Arculator and most
RISC OS tools: "name,xxx" for a file of type xxx, "name,llllllll-eeeeeeee" for
a file with load and execution addresses, and '/' in a RISC OS name becomes '.'.
"""
import os
import sys
import datetime

SECTOR = 512
BOOT_BLOCK = 0xC00
DISC_RECORD_IN_BOOT = 0x1C0
NEW_DIR_SIZE = 2048
ILLEGAL = '<>:"\\|?*%'          # not allowed in Windows names (plus our escape)


class ADFSError(Exception):
    pass


# ------------------------------------------------------------------ sources
# A card bigger than 512 MB can hold two RISC OS discs when the interface's ROM
# presents its second half as another drive. The second disc starts exactly
# 512 MB (1,048,576 sectors) in. A path ending in '::2' means that second part.
PART2 = 1 << 29
PART_SUFFIX = '::2'


def split_part(path):
    """('file or drive', byte offset of the RISC OS disc on it)"""
    if path.endswith(PART_SUFFIX):
        return path[:-len(PART_SUFFIX)], PART2
    return path, 0


class Source:
    """A disc, read in whole sectors (raw drives on Windows need that)."""

    def __init__(self, path):
        path, self.base = split_part(path)
        self.path = path
        parts = [path]
        if path.endswith('.part0'):
            stem = path[:-1]
            n = 0
            parts = []
            while os.path.exists(stem + str(n)):
                parts.append(stem + str(n))
                n += 1
        self.files = []
        pos = 0
        for p in parts:
            f = open(p, 'rb', buffering=0)
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            self.files.append((pos, size, f))
            pos += size
        self.raw = len(parts) == 1 and pos == 0
        self.size = max(0, pos - self.base)     # 0 for a raw drive: size unknown
        if not self.raw and self.base and self.size <= 0:
            for _, _, f in self.files:
                f.close()
            raise ADFSError('This image is not big enough to have a second part '
                            '(that starts 512 MB in).')

    def read(self, offset, length):
        if length <= 0:
            return b''
        start = offset - offset % SECTOR
        end = offset + length
        end += -end % SECTOR
        out = bytearray()
        pos = start
        while pos < end:
            want = min(end - pos, 1 << 20)
            chunk = self._read_at(pos, want)
            if not chunk:
                raise ADFSError('read past the end of the disc at offset 0x%X '
                                '(is part of the image missing?)' % pos)
            out += chunk
            pos += len(chunk)
        skip = offset - start
        return bytes(out[skip:skip + length])

    def _read_at(self, pos, want):
        pos += self.base
        if self.raw:
            f = self.files[0][2]
            f.seek(pos)
            return f.read(want)
        for base, size, f in self.files:
            if base <= pos < base + size:
                f.seek(pos - base)
                return f.read(min(want, base + size - pos))
        return b''

    # -- writing (only used by adfswrite.py)
    def open_for_write(self):
        if len(self.files) != 1:
            raise ADFSError('Cannot write to an image that is split into parts.')
        base, size, f = self.files[0]
        new = open(self.path, 'r+b', buffering=0)      # raises if not allowed
        f.close()
        self.files[0] = (base, size, new)
        self.writable = True

    def write(self, offset, data):
        """Write whole sectors, then read them back and compare."""
        if not getattr(self, 'writable', False):
            raise ADFSError('Disc is not open for writing.')
        if self.raw and (offset % SECTOR or len(data) % SECTOR):
            raise ADFSError('Internal error: write is not sector aligned.')
        if not self.raw and offset + len(data) > self.size:
            raise ADFSError('Write past the end of the image file.')
        f = self.files[0][2]
        pos = 0
        while pos < len(data):
            f.seek(self.base + offset + pos)
            n = f.write(data[pos:pos + (1 << 20)])
            if not n:
                raise ADFSError('The drive refused a write at offset 0x%X.' % (offset + pos))
            pos += n
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
        if self.read(offset, len(data)) != bytes(data):
            raise ADFSError('Verify failed: data read back from offset 0x%X is different.' % offset)

    def close(self):
        for _, _, f in self.files:
            f.close()


class Interleaved:
    """A double-sided floppy image stored track by track with the sides
    alternating (.adl), read in ADFS L order: all of side 0, then side 1."""
    TRACK = 16 * 256

    def __init__(self, source, tracks=80):
        self.inner = source
        self.path = source.path
        self.size = source.size
        self.raw = False
        self.tracks = tracks

    def read(self, offset, length):
        out = bytearray()
        while length > 0:
            track, within = divmod(offset, self.TRACK)
            side, track = divmod(track, self.tracks)
            n = min(length, self.TRACK - within)
            out += self.inner.read((track * 2 + side) * self.TRACK + within, n)
            offset += n
            length -= n
        return bytes(out)

    def close(self):
        self.inner.close()


# ------------------------------------------------------------------ checks
def boot_block_check(block):
    s = 0
    for i in range(510, -1, -1):
        s = (s & 0xFF) + (s >> 8) + block[i]
    return s & 0xFF


def zone_check(zone):
    """Check byte of one map zone (goes in byte 0 of the zone)."""
    v0 = v1 = v2 = v3 = 0
    for i in range(len(zone) - 4, 0, -4):
        v0 += zone[i] + (v3 >> 8)
        v3 &= 0xFF
        v1 += zone[i + 1] + (v0 >> 8)
        v0 &= 0xFF
        v2 += zone[i + 2] + (v1 >> 8)
        v1 &= 0xFF
        v3 += zone[i + 3] + (v2 >> 8)
        v2 &= 0xFF
    v0 += v3 >> 8
    v1 += zone[1] + (v0 >> 8)
    v2 += zone[2] + (v1 >> 8)
    v3 += zone[3] + (v2 >> 8)
    return (v0 ^ v1 ^ v2 ^ v3) & 0xFF


def dir_check(d):
    """Check byte of a 2048-byte ('new') directory."""
    def ror13(v):
        return ((v >> 13) | (v << 19)) & 0xFFFFFFFF
    last = 5
    while last < NEW_DIR_SIZE - 41 and d[last] != 0:
        last += 26
    c = 0
    i = 0
    while True:
        c = int.from_bytes(d[i:i + 4], 'little') ^ ror13(c)
        i += 4
        if i >= (last & ~3):
            break
    while i < last:
        c = d[i] ^ ror13(c)
        i += 1
    for j in range(NEW_DIR_SIZE - 40, NEW_DIR_SIZE - 4, 4):
        c = int.from_bytes(d[j:j + 4], 'little') ^ ror13(c)
    return (c ^ (c >> 8) ^ (c >> 16) ^ (c >> 24)) & 0xFF


# ------------------------------------------------------------------ entries
class Entry:
    def __init__(self, name, load, exe, length, addr, attr, parent_path):
        self.name = name
        self.load = load
        self.exec = exe
        self.length = length
        self.addr = addr
        self.attr = attr
        self.path = (parent_path + '.' + name) if parent_path else name

    @property
    def is_dir(self):
        return bool(self.attr & 0x08)

    @property
    def has_type(self):
        return (self.load >> 20) == 0xFFF

    @property
    def filetype(self):
        return (self.load >> 8) & 0xFFF if self.has_type else None

    @property
    def modified(self):
        """Date stamp (only files with a type have one)."""
        if not self.has_type:
            return None
        cs = ((self.load & 0xFF) << 32) | self.exec
        try:
            return datetime.datetime(1900, 1, 1) + datetime.timedelta(seconds=cs / 100)
        except OverflowError:
            return None

    @property
    def attr_text(self):
        a = self.attr
        return ''.join(c for bit, c in ((3, 'D'), (2, 'L'), (1, 'W'), (0, 'R')) if a >> bit & 1)

    def host_name(self):
        """File name to use on Windows (HostFS convention)."""
        out = []
        for ch in self.name:
            if ch == '/':
                out.append('.')
            elif ch == '.':
                out.append('/')      # cannot happen in a RISC OS leaf name
            elif ch in ILLEGAL or ord(ch) < 32:
                out.append('%%%02X' % ord(ch))
            else:
                out.append(ch)
        name = ''.join(out)
        if name.split('.')[0].upper() in ('CON', 'PRN', 'AUX', 'NUL', 'COM1', 'COM2', 'COM3',
                                           'COM4', 'LPT1', 'LPT2', 'LPT3'):
            name = '%' + '%02X' % ord(name[0]) + name[1:]
        if name.endswith(('.', ' ')):
            name = name[:-1] + '%%%02X' % ord(name[-1])
        if self.is_dir:
            return name
        if self.has_type:
            return '%s,%03x' % (name, self.filetype)
        return '%s,%08x-%08x' % (name, self.load, self.exec)


# ------------------------------------------------------------------ the disc
class Disc:
    kind = 'hard'             # 'hard' (has a boot block) or 'E' (floppy, map at the start)

    def __init__(self, source, floppy=False):
        self.src = source
        self.warnings = []
        if floppy:
            self.kind = 'E'
            self._parse_record(source.read(4, 60))
        else:
            boot = source.read(BOOT_BLOCK, SECTOR)
            if boot_block_check(boot) != boot[511]:
                self.warnings.append('boot block checksum does not match')
            self._parse_record(boot[DISC_RECORD_IN_BOOT:DISC_RECORD_IN_BOOT + 60])
        self._load_map()

    # -- disc record
    def _parse_record(self, dr):
        self.log2ss = dr[0]
        self.spt = dr[1]
        self.heads = dr[2]
        self.idlen = dr[4]
        self.log2bpmb = dr[5]
        self.nzones = dr[9] | (dr[42] << 8)
        self.zone_spare = dr[10] | (dr[11] << 8)
        self.root = int.from_bytes(dr[12:16], 'little')
        self.disc_size = int.from_bytes(dr[16:20], 'little') | (int.from_bytes(dr[36:40], 'little') << 32)
        self.share = dr[40]
        self.ss = 1 << self.log2ss if self.log2ss < 16 else 0
        if self.ss not in (256, 512, 1024, 2048, 4096) or not self.nzones or not self.idlen \
                or self.zone_spare >= 8 * self.ss or not self.spt or not self.heads:
            raise ADFSError('No RISC OS (FileCore new-map) disc found here.')
        self.bpmb = 1 << self.log2bpmb
        self.zone_bits = 8 * self.ss - self.zone_spare
        self.ids_per_zone = self.zone_bits // (self.idlen + 1)
        self.map_addr = max(0, ((self.nzones // 2) * self.zone_bits - 480) * self.bpmb)
        self.cylinders = self.disc_size // (self.spt * self.heads * self.ss)

    # -- map
    def _map_ok(self, m):
        cross = 0
        for z in range(self.nzones):
            zone = m[z * self.ss:(z + 1) * self.ss]
            if zone_check(zone) != zone[0]:
                return False
            cross ^= zone[3]
        return cross == 0xFF

    def _load_map(self):
        size = self.nzones * self.ss
        m = self.src.read(self.map_addr, size)
        if not self._map_ok(m):
            m2 = self.src.read(self.map_addr + size, size)
            if self._map_ok(m2):
                self.warnings.append('first copy of the map is damaged; using the second')
                m = m2
            else:
                raise ADFSError('Both copies of the disc map fail their checksums.')
        self.map = bytearray(m)
        self.map_copies_match = (self.src.read(self.map_addr + size, size) == m)
        self.index_map()

    def zone_range(self, z):
        """First and one-past-last allocation bit of zone z."""
        start = 32 + (480 if z == 0 else 0)
        end = 32 + min(self.zone_bits,
                       -(-self.disc_size // self.bpmb) + 480 - z * self.zone_bits)
        return start, end

    def bit_to_disc(self, z, p):
        return (z * self.zone_bits + (p - 32) - 480) * self.bpmb

    def decode_zone(self, z):
        """Fragments of zone z as [start bit, length in bits, id or None if free]."""
        bits = int.from_bytes(self.map[z * self.ss:(z + 1) * self.ss], 'little')
        start, end = self.zone_range(z)
        idlen = self.idlen
        idmask = (1 << idlen) - 1
        free = set()
        link = (bits >> 8) & 0x7FFF
        p = 8
        while link:
            p += link
            if p >= end or p < start or p in free:
                raise ADFSError('Free-space chain in map zone %d is broken.' % z)
            free.add(p)
            link = (bits >> p) & idmask
        out = []
        p = start
        while p < end:
            if end - p <= idlen:
                raise ADFSError('Map zone %d is damaged (short fragment at the end).' % z)
            rest = (bits >> (p + idlen)) & ((1 << (end - p - idlen)) - 1)
            if not rest:
                raise ADFSError('Map zone %d is damaged (fragment without an end).' % z)
            length = idlen + (rest & -rest).bit_length()
            if p in free:
                free.discard(p)
                out.append([p, length, None])
            else:
                out.append([p, length, (bits >> p) & idmask])
            p += length
        if free:
            raise ADFSError('Free-space chain in map zone %d does not match the fragments.' % z)
        return out

    def index_map(self):
        dr = self.map[4:64]
        self.name = bytes(dr[22:32]).split(b'\r')[0].split(b'\0')[0].decode('latin-1').rstrip()
        self.zones = [self.decode_zone(z) for z in range(self.nzones)]
        self.fragments = {}       # id -> [(zone, disc offset, bytes)]
        self.free_bytes = 0
        for z, frags in enumerate(self.zones):
            for p, length, fid in frags:
                if fid is None:
                    self.free_bytes += length * self.bpmb
                else:
                    self.fragments.setdefault(fid, []).append(
                        (z, self.bit_to_disc(z, p), length * self.bpmb))
        for fid, frags in self.fragments.items():
            # the map/root object (id 2) is searched for from the middle zone
            home = self.nzones // 2 if fid == 2 else fid // self.ids_per_zone
            frags.sort(key=lambda f: ((f[0] - home) % self.nzones, f[1]))

    # -- objects
    def locate(self, addr, length):
        """Where an object's bytes are on the disc: [(disc offset, bytes)]."""
        fid = addr >> 8
        sector = addr & 0xFF
        frags = self.fragments.get(fid)
        if not frags:
            raise ADFSError('Object 0x%X is not in the disc map.' % addr)
        skip = (sector - 1) << (self.log2ss + self.share) if sector else 0
        out = []
        left = length
        for _, off, nbytes in frags:
            if left <= 0:
                break
            if skip >= nbytes:
                skip -= nbytes
                continue
            take = min(nbytes - skip, left)
            out.append((off + skip, take))
            left -= take
            skip = 0
        if left > 0:
            raise ADFSError('Object 0x%X is shorter in the map than its catalogue length.' % addr)
        return out

    def allocated(self, addr):
        """Bytes the map gives to an object's fragment id."""
        return sum(f[2] for f in self.fragments.get(addr >> 8, []))

    def read_object(self, addr, length):
        return b''.join(self.src.read(off, n) for off, n in self.locate(addr, length))

    def read_dir(self, addr, path=''):
        d = self.read_object(addr, NEW_DIR_SIZE)
        if d[1:5] not in (b'Hugo', b'Nick') or d[-5:-1] != d[1:5] or d[0] != d[-6]:
            if d[4:8] == b'SBPr':
                raise ADFSError('This disc uses long file names (F+ format), not supported yet.')
            raise ADFSError('Directory "%s" is broken.' % (path or '$'))
        if dir_check(d) != d[-1]:
            raise ADFSError('Directory "%s" fails its checksum.' % (path or '$'))
        entries = []
        p = 5
        while p + 26 <= NEW_DIR_SIZE - 41 and d[p] != 0:
            e = d[p:p + 26]
            raw = e[:10].split(b'\r')[0].split(b'\0')[0]
            name = raw.decode('latin-1')
            entries.append(Entry(name,
                                 int.from_bytes(e[10:14], 'little'),
                                 int.from_bytes(e[14:18], 'little'),
                                 int.from_bytes(e[18:22], 'little'),
                                 int.from_bytes(e[22:25], 'little'),
                                 e[25], path))
            p += 26
        return entries

    def root_dir(self):
        return self.read_dir(self.root)

    def lookup(self, path):
        """Entries of the directory at a RISC OS path such as 'programs.Games'."""
        entries = self.root_dir()
        done = ''
        for part in [x for x in path.replace('$', '').split('.') if x]:
            match = [e for e in entries if e.name.lower() == part.lower() and e.is_dir]
            if not match:
                raise ADFSError('No directory "%s" in "%s".' % (part, done or '$'))
            entries = self.read_dir(match[0].addr, match[0].path)
            done = match[0].path
        return entries, done

    def read_file(self, entry):
        return self.read_object(entry.addr, entry.length) if entry.length else b''

    def walk(self, entries=None):
        """Every entry on the disc, directories before their contents."""
        if entries is None:
            entries = self.root_dir()
        for e in entries:
            yield e
            if e.is_dir:
                try:
                    sub = self.read_dir(e.addr, e.path)
                except ADFSError as err:
                    self.warnings.append('%s: %s' % (e.path, err))
                    continue
                yield from self.walk(sub)

    # -- copying out
    def extract(self, entries, dest, progress=None, errors=None):
        """Copy entries (and everything under directories) into dest.
        Returns (files, bytes)."""
        os.makedirs(dest, exist_ok=True)
        files = total = 0
        for e in entries:
            target = os.path.join(dest, e.host_name())
            try:
                if e.is_dir:
                    sub = self.read_dir(e.addr, e.path)
                    f, b = self.extract(sub, target, progress, errors)
                    files += f
                    total += b
                    continue
                data = self.read_file(e)
                with open(target, 'wb') as out:
                    out.write(data)
                when = e.modified
                if when and when.year >= 1980:
                    try:
                        ts = when.timestamp()
                        os.utime(target, (ts, ts))
                    except (OSError, OverflowError, ValueError):
                        pass
                files += 1
                total += len(data)
                if progress:
                    progress(e)
            except (ADFSError, OSError) as err:
                if errors is None:
                    raise
                errors.append('%s: %s' % (e.path, err))
        return files, total

    def check(self):
        """Check the whole disc's structure. Returns a list of problems (empty = good)."""
        problems = []
        size = self.nzones * self.ss
        m1 = self.src.read(self.map_addr, size)
        m2 = self.src.read(self.map_addr + size, size)
        if m1 != m2:
            problems.append('the two copies of the map differ')
        if not self._map_ok(m1):
            problems.append('map checksums are wrong')
        if m1 != bytes(self.map):
            problems.append('map on disc differs from the one in memory')
        try:
            for z in range(self.nzones):
                self.decode_zone(z)
        except ADFSError as err:
            problems.append(str(err))
            return problems
        used = {}                 # id -> [(first byte, last byte + 1, path)]
        stack = [(self.root, '', None)]
        seen = set()
        while stack:
            addr, path, parent = stack.pop()
            if addr in seen:
                problems.append('directory %s appears twice' % (path or '$'))
                continue
            seen.add(addr)
            try:
                raw = self.read_object(addr, NEW_DIR_SIZE)
                entries = self.read_dir(addr, path)
            except ADFSError as err:
                problems.append(str(err))
                continue
            if parent is not None and int.from_bytes(raw[2010:2013], 'little') != parent:
                problems.append('%s: wrong parent pointer' % path)
            names = [e.name.upper() for e in entries]
            if names != sorted(names) or len(set(names)) != len(names):
                problems.append('%s: entries out of order or duplicated' % (path or '$'))
            objects = [(addr, NEW_DIR_SIZE, 'directory ' + (path or '$'))] if parent is None else []
            objects += [(e.addr, NEW_DIR_SIZE if e.is_dir else e.length, e.path) for e in entries]
            for oaddr, length, opath in objects:
                fid, sector = oaddr >> 8, oaddr & 0xFF
                if length == 0 and oaddr == 1:
                    continue          # empty files have no space on the disc
                if fid not in self.fragments:
                    problems.append('%s: not in the map' % opath)
                    continue
                first = (sector - 1) << (self.log2ss + self.share) if sector else 0
                if first + length > self.allocated(oaddr):
                    problems.append('%s: longer than its space in the map' % opath)
                round_up = -(-length // self.ss) * self.ss
                used.setdefault(fid, []).append((first, first + round_up, opath, sector))
            for e in entries:
                if e.is_dir:
                    stack.append((e.addr, e.path, addr))
        for fid, objs in used.items():
            objs.sort()
            if len(objs) > 1 and any(o[3] == 0 for o in objs):
                problems.append('fragment %X is shared but %s claims all of it' % (fid, objs[0][2]))
            for a, b in zip(objs, objs[1:]):
                if b[0] < a[1] and b[1] > b[0] and a[1] > a[0]:
                    problems.append('%s and %s overlap' % (a[2], b[2]))
        for fid in self.fragments:
            if fid > 2 and fid not in used:
                problems.append('fragment %X is allocated but no file uses it' % fid)
        return problems

    def backup(self, dest, progress=None):
        """Copy the whole RISC OS disc to an image file."""
        with open(dest, 'wb') as out:
            pos = 0
            while pos < self.disc_size:
                n = min(1 << 20, self.disc_size - pos)
                out.write(self.src.read(pos, n))
                pos += n
                if progress:
                    progress(pos, self.disc_size)

    def summary(self):
        return ('Disc name     : %s\n'
                'Size          : %.1f MB (%d cylinders, %d heads, %d sectors/track)\n'
                'Free          : %.1f MB\n'
                'Sector size   : %d bytes\n'
                'Map           : %d zones at 0x%X, %d-bit IDs, %d bytes per map bit'
                % (self.name, self.disc_size / 2**20, self.cylinders, self.heads, self.spt,
                   self.free_bytes / 2**20, self.ss, self.nzones, self.map_addr, self.idlen,
                   self.bpmb))


class OldDisc(Disc):
    """Old-map ADFS floppies: S, M and L (BBC and early Archimedes, 'Hugo'
    directories of 47 entries) and D (800K, 2048-byte directories).
    Files are single unbroken runs; addresses count 256-byte units."""

    def __init__(self, source, kind):
        self.src = source
        self.kind = kind                       # 'L' (covers S, M and L) or 'D'
        self.warnings = []
        fsm = source.read(0, 512)
        self.disc_size = int.from_bytes(fsm[0xFC:0xFF], 'little') * 256
        used = fsm[0x1FE]
        self.free_bytes = sum(int.from_bytes(fsm[0x100 + i:0x103 + i], 'little')
                              for i in range(0, min(used, 246), 3)) * 256
        self.root = 4 if kind == 'D' else 2
        self.ss = 1024 if kind == 'D' else 256
        self.spt, self.heads, self.cylinders = (5, 2, 80) if kind == 'D' else (16, 1, 0)
        raw = self.read_object(self.root, 2048 if kind == 'D' else 1280)
        title = raw[2013:2032] if kind == 'D' else raw[0x4D9:0x4EC]
        self.name = bytes(b & 0x7F for b in title).split(b'\r')[0].split(b'\0')[0].decode('latin-1').strip()
        if self.name in ('', '$'):
            self.name = os.path.splitext(os.path.basename(source.path))[0]
        self.fragments = {}
        self.map_copies_match = False

    def read_object(self, addr, length):
        return self.src.read(addr * 256, length)

    def locate(self, addr, length):
        return [(addr * 256, length)]

    def allocated(self, addr):
        return self.disc_size - addr * 256

    def read_dir(self, addr, path=''):
        if self.kind == 'D':
            d = self.read_object(addr, NEW_DIR_SIZE)
            if d[1:5] not in (b'Hugo', b'Nick') or d[-5:-1] != d[1:5]:
                raise ADFSError('Directory "%s" is broken.' % (path or '$'))
            limit = NEW_DIR_SIZE - 41
        else:
            d = self.read_object(addr, 1280)
            if d[1:5] != b'Hugo' or d[0x4FB:0x4FF] != b'Hugo':
                raise ADFSError('Directory "%s" is broken.' % (path or '$'))
            limit = 5 + 47 * 26
        entries = []
        p = 5
        while p + 26 <= limit and d[p] != 0:
            e = d[p:p + 26]
            if self.kind == 'D':
                attr = e[25]
                raw = e[:10]
            else:
                attr = sum(bit for i, bit in ((0, 1), (1, 2), (2, 4), (3, 8)) if e[i] & 0x80)
                raw = bytes(b & 0x7F for b in e[:10])
            name = raw.split(b'\r')[0].split(b'\0')[0].decode('latin-1').rstrip()
            entries.append(Entry(name,
                                 int.from_bytes(e[10:14], 'little'),
                                 int.from_bytes(e[14:18], 'little'),
                                 int.from_bytes(e[18:22], 'little'),
                                 int.from_bytes(e[22:25], 'little'),
                                 attr, path))
            p += 26
        return entries

    def check(self):
        problems = []
        for e in self.walk():
            if not e.is_dir and e.addr * 256 + e.length > max(self.disc_size, self.src.size):
                problems.append('%s: runs past the end of the disc' % e.path)
        return problems + self.warnings

    def backup(self, dest, progress=None):
        raise ADFSError('Backing up is for hard discs; a floppy image is already a file.')

    def summary(self):
        return ('Disc name     : %s\n'
                'Format        : ADFS %s floppy, %d K\n'
                'Free          : %d K' % (self.name, 'D' if self.kind == 'D' else 'S/M/L',
                                           self.disc_size // 1024, self.free_bytes // 1024))


def _sane_record(dr):
    return dr[0] in (8, 9, 10, 11, 12) and dr[1] and dr[2] and 0 < dr[4] <= 21 and dr[9] \
        and int.from_bytes(dr[16:20], 'little') > 0


def open_disc(path):
    """Work out what kind of ADFS disc this is and open it."""
    src = Source(path)
    try:
        boot = src.read(BOOT_BLOCK, SECTOR)
    except ADFSError:
        boot = bytes(SECTOR)
    rec = boot[DISC_RECORD_IN_BOOT:DISC_RECORD_IN_BOOT + 60]
    if _sane_record(rec) and boot_block_check(boot) == boot[511]:
        return Disc(src)
    try:
        head = src.read(0, 2048)
    except ADFSError:
        head = bytes(2048)
    rec0 = head[4:64]
    if _sane_record(rec0) and rec0[9] == 1 and rec0[0] >= 8:
        ss = 1 << rec0[0]
        zone = src.read(0, ss)
        if zone_check(zone) == zone[0]:
            return Disc(src, floppy=True)
    if head[0x201:0x205] == b'Hugo':
        if int.from_bytes(head[0xFC:0xFF], 'little') != 0xA00:
            return OldDisc(src, 'L')           # S or M: single sided
        # L (640K, double sided): the image may hold the sides track by track
        # (.adl, usual) or one after the other. Take the one that reads cleanly.
        order = [Interleaved(src), src]
        if not path.lower().endswith('.adl'):
            order.reverse()
        for candidate in order:
            disc = OldDisc(candidate, 'L')
            if not disc.check():
                return disc
            disc.warnings = []
        return OldDisc(order[0], 'L')
    if head[0x401:0x405] in (b'Nick', b'Hugo'):
        return OldDisc(src, 'D')
    if _sane_record(rec):
        return Disc(src)                       # warns about the boot block checksum
    src.close()
    raise ADFSError('No RISC OS (ADFS) disc found here.')


# ------------------------------------------------------------------ command line
def main(argv):
    if len(argv) < 3 or argv[1] not in ('info', 'ls', 'extract', 'check'):
        print(__doc__)
        return 2
    try:
        disc = open_disc(argv[2])
        if argv[1] == 'info':
            print(disc.summary())
            nf = nd = nb = 0
            for e in disc.walk():
                if e.is_dir:
                    nd += 1
                else:
                    nf += 1
                    nb += e.length
            print('Contents      : %d files in %d directories, %.1f MB' % (nf, nd, nb / 2**20))
        elif argv[1] == 'check':
            problems = disc.check()
            print('No problems found.' if not problems else '\n'.join(problems))
        elif argv[1] == 'ls':
            entries, where = disc.lookup(argv[3] if len(argv) > 3 else '')
            print('Directory $%s' % ('.' + where if where else ''))
            for e in entries:
                kind = 'Dir' if e.is_dir else ('%03X' % e.filetype if e.has_type else 'l/e')
                when = e.modified.strftime('%Y-%m-%d %H:%M') if e.modified else ''
                print('  %-10s %-4s %-4s %10s  %s' % (e.name, e.attr_text, kind,
                                                      '' if e.is_dir else e.length, when))
        else:
            if len(argv) < 4:
                print(__doc__)
                return 2
            entries, where = disc.lookup(argv[4] if len(argv) > 4 else '')
            errors = []
            files, total = disc.extract(entries, argv[3], errors=errors)
            print('Copied %d files, %.1f MB, to %s' % (files, total / 2**20, argv[3]))
            for line in errors:
                print('  problem:', line)
        for w in disc.warnings:
            print('warning:', w)
    except ADFSError as err:
        print('Error:', err)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
