#!/usr/bin/env python3
"""ArcDrive: writing to an Acorn ADFS / FileCore new-map disc.

Everything that changes a disc is in this file. The rules it follows:

* Order of writes: file data goes into free space first, then the map (both
  copies), then the directory. If it stops half way, the worst case is space
  that is marked used but belongs to no file; no existing file is touched.
* Every sector of the map or of a directory is saved to an undo file before it
  is first overwritten, so a whole session can be put back exactly.
* Every write is read back and compared, and after each change the map and the
  directory are read again from the disc and checked.
* New files always get space of their own (no sharing of a fragment with
  other files). That is always valid for RISC OS; small files just take the
  disc's minimum allocation each.
"""
import os
import re
import struct
import datetime
import collections

from adfs import ADFSError, SECTOR, NEW_DIR_SIZE, zone_check, dir_check, Entry, split_part

UNDO_MAGIC = b'ARCDRIVE-UNDO-1\n'
MAX_ENTRIES = 77
BAD_NAME_CHARS = set(' $&%@\\^:.#*"|\x7f')
EXT_TYPES = {'txt': 0xFFF, 'zip': 0xA91, 'jpg': 0xC85, 'jpeg': 0xC85, 'png': 0xB60,
             'gif': 0x695, 'pdf': 0xADF, 'csv': 0xDFE, 'htm': 0xFAF, 'html': 0xFAF,
             'bmp': 0x69C, 'ps': 0xFF5}


SHARE_MAX = 120        # sectors: files up to 61,440 bytes may share a fragment


class Exists(ADFSError):
    pass


def riscos_stamp(when=None):
    """(low byte of load address, execution address) for a date."""
    when = when or datetime.datetime.now()
    cs = int((when - datetime.datetime(1900, 1, 1)).total_seconds() * 100)
    return (cs >> 32) & 0xFF, cs & 0xFFFFFFFF


def typed(filetype, when=None):
    hi, lo = riscos_stamp(when)
    return 0xFFF00000 | (filetype << 8) | hi, lo


def check_name(name):
    if not name:
        raise ADFSError('Empty file name.')
    if len(name) > 10:
        raise ADFSError('"%s": name is longer than 10 characters.' % name)
    for ch in name:
        if ch in BAD_NAME_CHARS or ord(ch) < 33 or ord(ch) > 255:
            raise ADFSError('"%s": the character "%s" is not allowed in a RISC OS name.' % (name, ch))


def from_host_name(host, is_dir, mtime=None):
    """PC file name -> (RISC OS name, load, exec)."""
    when = datetime.datetime.fromtimestamp(mtime) if mtime else None
    name = host
    load = exe = None
    if not is_dir:
        m = re.match(r'^(.*),([0-9a-fA-F]{3})$', host)
        m2 = re.match(r'^(.*),([0-9a-fA-F]{8})-([0-9a-fA-F]{8})$', host)
        if m:
            name = m.group(1)
            load, exe = typed(int(m.group(2), 16), when)
        elif m2:
            name = m2.group(1)
            load, exe = int(m2.group(2), 16), int(m2.group(3), 16)
        else:
            ext = host.rsplit('.', 1)[-1].lower() if '.' in host else ''
            load, exe = typed(EXT_TYPES.get(ext, 0xFFD), when)
    else:
        load, exe = typed(0xFFD, when)
    name = re.sub(r'%([0-9A-Fa-f]{2})', lambda k: chr(int(k.group(1), 16)), name)
    name = ''.join('/' if c == '.' else c for c in name)
    return name, load, exe


LOG_NAME = 'LongNames'
EXPAND_MAX = 2 * 2**20          # a floppy image is at most 1.6 MB
FLOPPY_EXTS = ('.adf', '.adl', '.img', '.dsk')


class Names:
    """Short names for things whose PC names will not do on a RISC OS disc.

    A name that is too long or has characters RISC OS does not allow becomes
    its first usable letter, an underscore and a number (b_1, b_2 ...), unique
    in its directory. The original names are kept in a text file, LongNames,
    in the directory the files were added to; adding the same things again
    gives them the same short names."""

    def __init__(self, writer, top_addr):
        self.writer, self.top = writer, top_addr
        self.new = {}            # path below the top directory -> original name (this run)
        self.old = {}            # the same, from a LongNames file already there
        self.taken = {}          # directory address -> lower-case names in use
        try:
            _, raws = writer._dir_raw(top_addr)
            raw = writer._find(raws, LOG_NAME)
            if raw is not None and not raw[25] & 0x08:
                text = writer.disc.read_object(int.from_bytes(raw[22:25], 'little'),
                                               int.from_bytes(raw[18:22], 'little'))
                for line in bytes(text).decode('latin-1').splitlines():
                    if '\t' in line and not line.startswith('|'):
                        ro, orig = line.split('\t', 1)
                        self.old[ro.strip()] = orig.strip()
        except ADFSError:
            pass

    def _in_dir(self, addr):
        if addr not in self.taken:
            _, raws = self.writer._dir_raw(addr)
            self.taken[addr] = {_name_key(r).decode('latin-1').lower() for r in raws}
        return self.taken[addr]

    def fit(self, dir_addr, where, name, original):
        """The name to use in the directory at dir_addr (whose path below the
        top directory is `where`) for something called `name` (PC name `original`)."""
        try:
            check_name(name)
            self._in_dir(dir_addr).add(name.lower())
            return name
        except ADFSError:
            pass
        prefix = where + '.' if where else ''
        for known in (self.new, self.old):
            for ro, orig in known.items():
                if orig == original and ro.startswith(prefix) and '.' not in ro[len(prefix):]:
                    self.new[ro] = original
                    return ro[len(prefix):]
        first = next((c for c in name if c not in BAD_NAME_CHARS and 32 < ord(c) < 127), 'x')
        used = self._in_dir(dir_addr)
        n = 1
        while ('%s_%d' % (first, n)).lower() in used or prefix + '%s_%d' % (first, n) in self.old:
            n += 1
        short = '%s_%d' % (first, n)
        used.add(short.lower())
        self.new[prefix + short] = original
        return short

    @property
    def count(self):
        return len(self.new)

    def save(self):
        """Write LongNames into the top directory, if anything was renamed."""
        if not self.new:
            return
        both = dict(self.old)
        both.update(self.new)
        lines = ['| Names shortened by ArcDrive: name on this disc (below this directory), then the original name.']
        lines += ['%s\t%s' % (ro, both[ro]) for ro in sorted(both, key=str.lower)]
        data = ('\n'.join(lines) + '\n').encode('latin-1', 'replace')
        load, exe = typed(0xFFF)
        self.writer.add_file(self.top, LOG_NAME, data, load, exe, replace=True)


def can_expand(host_path):
    """'zip' or 'floppy' if this PC file is an archive or floppy image that can
    be unpacked into a directory of its own; otherwise None."""
    import zipfile
    low = host_path.lower()
    try:
        if low.endswith('.zip') and zipfile.is_zipfile(host_path):
            return 'zip'
        if low.endswith(FLOPPY_EXTS) and 0 < os.path.getsize(host_path) <= EXPAND_MAX:
            import adfs
            disc = adfs.open_disc(host_path)
            disc.src.close()
            return 'floppy'
    except (ADFSError, OSError):
        pass
    return None


def find_expandable(paths):
    """(zips, floppy images) among these PC files and inside these folders."""
    zips, floppies = [], []
    def look(p):
        kind = can_expand(p)
        if kind:
            (zips if kind == 'zip' else floppies).append(p)
    for p in paths:
        if os.path.isdir(p):
            for folder, _, names in os.walk(p):
                for n in sorted(names):
                    look(os.path.join(folder, n))
        else:
            look(p)
    return zips, floppies


def long_names(paths):
    """How many of these PC files and folders (and what is inside the folders)
    have names that will not do on a RISC OS disc."""
    n = 0
    def bad(base, is_dir):
        try:
            check_name(from_host_name(base, is_dir)[0])
            return 0
        except ADFSError:
            return 1
    for p in paths:
        n += bad(os.path.basename(p.rstrip('/\\')), os.path.isdir(p))
        if os.path.isdir(p):
            for folder, dirs, names in os.walk(p):
                n += sum(bad(d, True) for d in dirs) + sum(bad(f, False) for f in names)
    return n


def _name_key(raw_entry):
    name = bytes(raw_entry[:10]).split(b'\r')[0].split(b'\0')[0]
    return name.upper()


class Writer:
    def __init__(self, disc, undo_path, _allow_floppy=False):
        if getattr(disc, 'kind', '') != 'hard' and not _allow_floppy:
            raise ADFSError('Floppy images can be read but not changed.')
        if disc.warnings:
            raise ADFSError('Not writing to this disc: ' + '; '.join(disc.warnings))
        if not disc.map_copies_match:
            raise ADFSError('Not writing to this disc: its two map copies differ.')
        if disc.share:
            raise ADFSError('Not writing to this disc: its format (large share size) is not supported yet.')
        self.disc = disc
        self.undo_path = undo_path
        self.saved = set()
        self.users = None
        self.spans = None
        self.changes = 0
        disc.src.open_for_write()
        with open(undo_path, 'wb') as f:
            f.write(UNDO_MAGIC)

    # ------------------------------------------------------------ low level
    def _save_old(self, offset, length):
        todo = [s for s in range(offset // SECTOR, (offset + length) // SECTOR) if s not in self.saved]
        if not todo:
            return
        with open(self.undo_path, 'ab') as f:
            for s in todo:
                f.write(struct.pack('<QI', s * SECTOR, SECTOR) + self.disc.src.read(s * SECTOR, SECTOR))
            f.flush()
            os.fsync(f.fileno())
        self.saved.update(todo)

    def _write_meta(self, offset, data):
        self._save_old(offset, len(data))
        self.disc.src.write(offset, bytes(data))

    # ------------------------------------------------------------ the map
    def _encode_zone(self, z, frags):
        d = self.disc
        start, end = d.zone_range(z)
        bits = int.from_bytes(d.map[z * d.ss:(z + 1) * d.ss], 'little')
        bits &= ~(((1 << (end - start)) - 1) << start)
        pos = start
        first_free = prev_free = None
        for p, length, fid in frags:
            if p != pos or length < d.idlen + 1:
                raise ADFSError('Internal error: bad fragment list for zone %d.' % z)
            bits |= 1 << (p + length - 1)
            if fid is None:
                if prev_free is None:
                    first_free = p
                else:
                    bits |= (p - prev_free) << prev_free
                prev_free = p
            else:
                if not 0 < fid < (1 << d.idlen):
                    raise ADFSError('Internal error: bad fragment id.')
                bits |= fid << p
            pos += length
        if pos != end:
            raise ADFSError('Internal error: fragments do not fill zone %d.' % z)
        bits &= ~(0x7FFF << 8)
        if first_free is not None:
            bits |= (first_free - 8) << 8
        zone = bytearray(bits.to_bytes(d.ss, 'little'))
        zone[0] = zone_check(zone)
        return zone

    def _commit_map(self, zones, dirty):
        """Write the changed zones (both copies), then re-read and check."""
        d = self.disc
        size = d.nzones * d.ss
        new = {z: self._encode_zone(z, zones[z]) for z in sorted(dirty)}
        before = bytes(d.map)
        try:
            for z, zone in new.items():
                d.map[z * d.ss:(z + 1) * d.ss] = zone
            if not d._map_ok(d.map):
                raise ADFSError('Internal error: new map fails its own checksums. Nothing written.')
            d.index_map()
            if d.zones != zones:
                raise ADFSError('Internal error: new map does not decode to what was intended. '
                                'Nothing written.')
        except ADFSError:
            d.map[:] = before
            d.index_map()
            raise
        for copy in (0, 1):
            for z, zone in new.items():
                self._write_meta(d.map_addr + copy * size + z * d.ss, zone)
        if d.src.read(d.map_addr, size) != bytes(d.map) or d.src.read(d.map_addr + size, size) != bytes(d.map):
            raise ADFSError('Map on the disc is not what was written.')

    def _copy_zones(self):
        return [[list(f) for f in z] for z in self.disc.zones]

    def _alloc(self, zones, nbytes):
        """Give nbytes to a new fragment id. Returns (id, [(zone, bit, bits)], dirty zones)."""
        d = self.disc
        minb = d.idlen + 1
        need = max(-(-nbytes // d.bpmb), minb)
        used = set(d.fragments) | {0, 1, 2}

        def free_id(z):
            for i in range(z * d.ids_per_zone, min((z + 1) * d.ids_per_zone, 1 << d.idlen)):
                if i not in used:
                    return i
            return None

        def take(z, idx, n, fid):
            p, length, _ = zones[z][idx]
            if length - n < minb:
                n = length
            zones[z][idx] = [p, n, fid]
            if length > n:
                zones[z].insert(idx + 1, [p + n, length - n, None])
            return (z, p, n)

        # one piece: the smallest free fragment that fits
        best = None
        for z in range(d.nzones):
            if free_id(z) is None:
                continue
            for idx, (p, length, fid) in enumerate(zones[z]):
                if fid is None and length >= need and (best is None or length < best[0]):
                    best = (length, z, idx)
        if best:
            _, z, idx = best
            fid = free_id(z)
            return fid, [take(z, idx, need, fid)], {z}

        # several pieces, in the order RISC OS will read them
        free_in = [sum(f[1] for f in zl if f[2] is None) for zl in zones]
        if sum(free_in) < need:
            raise ADFSError('Disc full.')
        for home in sorted(range(d.nzones), key=lambda z: -free_in[z]):
            fid = free_id(home)
            if fid is None or not free_in[home]:
                continue
            trial = [[list(f) for f in zl] for zl in zones]
            left = need
            pieces = []
            dirty = set()
            for k in range(d.nzones):
                z = (home + k) % d.nzones
                idx = 0
                while idx < len(trial[z]) and left > 0:
                    p, length, f = trial[z][idx]
                    if f is None:
                        n = min(length, max(left, minb))
                        if length - n < minb:
                            n = length
                        trial[z][idx] = [p, n, fid]
                        if length > n:
                            trial[z].insert(idx + 1, [p + n, length - n, None])
                        pieces.append((z, p, n))
                        dirty.add(z)
                        left -= n
                    idx += 1
                if left <= 0:
                    break
            if left <= 0:
                for z in dirty:
                    zones[z] = trial[z]
                return fid, pieces, dirty
        raise ADFSError('Disc full.')

    def _free(self, zones, fid):
        dirty = set()
        for z, zl in enumerate(zones):
            if not any(f[2] == fid for f in zl):
                continue
            dirty.add(z)
            merged = []
            for p, length, f in zl:
                if f == fid:
                    f = None
                if f is None and merged and merged[-1][2] is None:
                    merged[-1][1] += length
                else:
                    merged.append([p, length, f])
            zones[z] = merged
        return dirty

    # ------------------------------------------------------------ directories
    def _dir_raw(self, addr):
        d = self.disc.read_object(addr, NEW_DIR_SIZE)
        if d[1:5] not in (b'Hugo', b'Nick') or d[-5:-1] != d[1:5] or d[0] != d[-6] \
                or dir_check(d) != d[-1]:
            raise ADFSError('Directory is damaged; not changing it.')
        raws = []
        p = 5
        while p + 26 <= NEW_DIR_SIZE - 41 and d[p] != 0:
            raws.append(bytes(d[p:p + 26]))
            p += 26
        return d, raws

    def _dir_build(self, old, raws):
        if len(raws) > MAX_ENTRIES:
            raise ADFSError('Directory full (77 entries is the limit).')
        raws = sorted(raws, key=_name_key)
        keys = [_name_key(r) for r in raws]
        if len(set(keys)) != len(keys):
            raise ADFSError('Internal error: duplicate name in directory.')
        new = bytearray(NEW_DIR_SIZE)
        seq = ((old[0] >> 4) * 10 + (old[0] & 15) + 1) % 100      # sequence number is BCD
        new[0] = (seq // 10) << 4 | seq % 10
        new[1:5] = old[1:5]
        new[5:5 + 26 * len(raws)] = b''.join(raws)
        new[2007:2042] = old[2007:2042]
        new[2042] = new[0]
        new[2043:2047] = old[1:5]
        new[2047] = dir_check(new)
        return new

    def _dir_write(self, addr, new):
        pos = 0
        for off, n in self.disc.locate(addr, NEW_DIR_SIZE):
            self._write_meta(off, new[pos:pos + n])
            pos += n
        if self.disc.read_object(addr, NEW_DIR_SIZE) != bytes(new):
            raise ADFSError('Directory on the disc is not what was written.')

    @staticmethod
    def _raw_entry(name, load, exe, length, addr, attr):
        nb = name.encode('latin-1')
        if len(nb) < 10:
            nb += b'\r'
        nb = nb.ljust(10, b'\0')
        return nb + struct.pack('<III', load, exe, length) + addr.to_bytes(3, 'little') + bytes([attr])

    @staticmethod
    def _find(raws, name):
        key = name.encode('latin-1').upper()
        for r in raws:
            if _name_key(r) == key:
                return r
        return None

    @staticmethod
    def _entry_of(raw):
        return Entry(bytes(raw[:10]).split(b'\r')[0].split(b'\0')[0].decode('latin-1'),
                     int.from_bytes(raw[10:14], 'little'), int.from_bytes(raw[14:18], 'little'),
                     int.from_bytes(raw[18:22], 'little'), int.from_bytes(raw[22:25], 'little'),
                     raw[25], '')

    # ------------------------------------------------------------ who uses what
    def _count_users(self):
        if self.users is None:
            users = collections.Counter()
            spans = collections.defaultdict(dict)    # object id -> {first sector: sectors} of its sharers
            users[self.disc.root >> 8] += 1
            for e in self.disc.walk():
                if not (e.length == 0 and e.addr == 1):
                    users[e.addr >> 8] += 1
                    if e.addr & 0xFF:
                        spans[e.addr >> 8][(e.addr & 0xFF) - 1] = self._sectors(
                            NEW_DIR_SIZE if e.is_dir else e.length)
            if self.disc.warnings:
                raise ADFSError('Could not read the whole disc: ' + self.disc.warnings[-1])
            self.users, self.spans = users, spans
        return self.users

    @staticmethod
    def _sectors(nbytes):
        return max(1, -(-nbytes // SECTOR))

    def _share(self, dir_addr, raws, data):
        """Put a small file in spare room of a fragment that this directory or
        one of its files already owns, as RISC OS does. Returns the indirect
        address, or None if nothing has room.

        A file with a fragment of its own (address offset 0) makes FileCore
        search the map to measure it each time it is opened; a sharer does not."""
        need = self._sectors(len(data))
        if need > SHARE_MAX:
            return None
        self._count_users()
        d = self.disc
        ids = []
        if dir_addr & 0xFF and (dir_addr >> 8) > 2:
            ids.append(dir_addr >> 8)
        for r in raws:
            a = int.from_bytes(r[22:25], 'little')
            if r[25] & 0x08:
                continue                 # a subdirectory's fragment is for its own files
            if a & 0xFF and (a >> 8) > 2 and (a >> 8) not in ids and (a >> 8) in self.spans:
                ids.append(a >> 8)
        for fid in ids:
            used = self.spans.get(fid)
            if not used:
                continue                 # a directory's own fragment is always in spans; be strict
            room = min(sum(f[2] for f in d.fragments[fid]) // SECTOR, 255)
            at = 0
            for start in sorted(used):
                if start - at >= need:
                    break
                at = max(at, start + used[start])
            if at + need > room or at > 254:
                continue
            addr = (fid << 8) | (at + 1)
            padded = bytes(data) + b'\0' * (-len(data) % SECTOR)
            pos = 0
            for off, n in d.locate(addr, len(padded)):
                d.src.write(off, padded[pos:pos + n])     # spare room in its own fragment: no undo needed
                pos += n
            used[at] = need
            self.users[fid] += 1
            return addr
        return None

    def _subtree(self, entry):
        """Indirect addresses of an entry and everything under it."""
        out = [entry.addr] if not (entry.length == 0 and entry.addr == 1) else []
        if entry.is_dir:
            for e in self.disc.read_dir(entry.addr, entry.name):
                out += self._subtree(e)
        return out

    def _release(self, addrs):
        users = self._count_users()
        zones = self._copy_zones()
        dirty = set()
        for a in addrs:
            fid = a >> 8
            users[fid] -= 1
            if a & 0xFF:
                self.spans.get(fid, {}).pop((a & 0xFF) - 1, None)
            if users[fid] <= 0 and fid > 2:
                del users[fid]
                self.spans.pop(fid, None)
                dirty |= self._free(zones, fid)
        if dirty:
            self._commit_map(zones, dirty)

    # ------------------------------------------------------------ operations
    def _store(self, data):
        """Put data in new space. Returns the indirect address."""
        d = self.disc
        zones = self._copy_zones()
        fid, pieces, dirty = self._alloc(zones, len(data))
        padded = bytes(data) + b'\0' * (-len(data) % SECTOR)
        pos = 0
        for z, p, n in pieces:
            chunk = padded[pos:pos + n * d.bpmb]
            if chunk:
                d.src.write(d.bit_to_disc(z, p), chunk)       # free space: no undo needed
            pos += n * d.bpmb
        self._commit_map(zones, dirty)
        return fid

    def add_file(self, dir_addr, name, data, load=None, exe=None, attr=0x03, replace=False):
        check_name(name)
        if load is None:
            load, exe = typed(0xFFD)
        old, raws = self._dir_raw(dir_addr)
        existing = self._find(raws, name)
        if existing is not None:
            if existing[25] & 0x08:
                raise ADFSError('"%s" is a directory on the disc.' % name)
            if not replace:
                raise Exists('"%s" is already on the disc.' % name)
            if existing[25] & 0x04:
                raise ADFSError('"%s" is locked on the disc.' % name)
            raws = [r for r in raws if r is not existing]
        if len(raws) >= MAX_ENTRIES:
            raise ADFSError('Directory full (77 entries is the limit).')
        if existing is not None:
            self._count_users()          # before anything changes
        if len(data):
            addr = self._share(dir_addr, raws, data)
            if addr is None:
                self._count_users()
                fid = self._store(data)
                small = self._sectors(len(data)) <= SHARE_MAX
                addr = (fid << 8) | (1 if small else 0)   # small: at the start of a fragment others can join
                if small:
                    self.spans[fid][0] = self._sectors(len(data))
                self.users[fid] += 1
        else:
            addr = 1
        new = self._dir_build(old, raws + [self._raw_entry(name, load, exe, len(data), addr, attr)])
        self._dir_write(dir_addr, new)
        if len(data) and self.disc.read_object(addr, len(data)) != bytes(data):
            raise ADFSError('"%s": file read back from the disc is different.' % name)
        if existing is not None:
            e = self._entry_of(existing)
            if not (e.length == 0 and e.addr == 1):
                self._release([e.addr])
        self.changes += 1
        return addr

    def make_dir(self, dir_addr, name):
        check_name(name)
        old, raws = self._dir_raw(dir_addr)
        if self._find(raws, name) is not None:
            raise Exists('"%s" is already on the disc.' % name)
        if len(raws) >= MAX_ENTRIES:
            raise ADFSError('Directory full (77 entries is the limit).')
        nb = name.encode('latin-1') + b'\r'
        new_dir = bytearray(NEW_DIR_SIZE)
        new_dir[1:5] = b'Nick'
        new_dir[2010:2013] = dir_addr.to_bytes(3, 'little')
        new_dir[2013:2013 + len(nb)] = nb
        new_dir[2032:2042] = nb[:10].ljust(10, b'\0')
        new_dir[2043:2047] = b'Nick'
        new_dir[2047] = dir_check(new_dir)
        self._count_users()
        fid = self._store(new_dir)
        addr = (fid << 8) | 1
        self.users[fid] += 1
        self.spans[fid][0] = self._sectors(NEW_DIR_SIZE)
        load, exe = typed(0xFFD)
        new = self._dir_build(old, raws + [self._raw_entry(name, load, exe, NEW_DIR_SIZE, addr, 0x08)])
        self._dir_write(dir_addr, new)
        self.disc.read_dir(addr, name)             # must parse and pass its checksum
        self.changes += 1
        return addr

    def delete(self, dir_addr, name, force=False):
        old, raws = self._dir_raw(dir_addr)
        raw = self._find(raws, name)
        if raw is None:
            raise ADFSError('"%s" is not in that directory.' % name)
        if raw[25] & 0x04 and not force:
            raise ADFSError('"%s" is locked.' % name)
        entry = self._entry_of(raw)
        self._count_users()
        addrs = self._subtree(entry)
        self._dir_write(dir_addr, self._dir_build(old, [r for r in raws if r is not raw]))
        self._release(addrs)
        self.changes += 1

    def subdir(self, dir_addr, name, what='a folder on the PC'):
        """The address of the directory `name` in a directory, made if it is not there."""
        check_name(name)
        _, raws = self._dir_raw(dir_addr)
        raw = self._find(raws, name)
        if raw is None:
            return self.make_dir(dir_addr, name)
        if raw[25] & 0x08:
            return int.from_bytes(raw[22:25], 'little')
        raise ADFSError('"%s" is a file on the disc, but %s.' % (name, what))

    def import_host(self, dir_addr, host_path, replace=False, errors=None, progress=None,
                    name=None, names=None, where='', expand=False):
        """Copy a PC file or folder (and everything in it) into a directory.
        name: a name to use in place of its PC name, read the same way
        (so "SparkFS,ff8" gives the name SparkFS and the type FF8).
        names: a Names object; names that will not do are then shortened and
        remembered instead of being refused. where: the directory's path below
        the one the Names object belongs to.
        expand: unpack zip archives and floppy images into directories of their own.
        Returns (files, bytes)."""
        files = total = 0
        base = os.path.basename(host_path.rstrip('/\\'))
        try:
            is_dir = os.path.isdir(host_path)
            kind = can_expand(host_path) if expand and not is_dir and not name else None
            if kind:
                stem = os.path.splitext(base)[0]
                dname = from_host_name(stem, True)[0]
                if names:
                    dname = names.fit(dir_addr, where, dname, base)
                sub = self.subdir(dir_addr, dname, 'an archive or floppy image on the PC')
                inner = where + '.' + dname if where else dname
                if kind == 'zip':
                    return import_zip(self, sub, host_path, '', replace, errors, progress, names, inner)
                import adfs
                floppy = adfs.open_disc(host_path)
                try:
                    return import_entries(self, sub, floppy, floppy.root_dir(), replace, errors, progress)
                finally:
                    floppy.src.close()
            name, load, exe = from_host_name(name or base, is_dir, os.path.getmtime(host_path))
            if names:
                name = names.fit(dir_addr, where, name, base)
            if is_dir:
                sub = self.subdir(dir_addr, name)
                inner = where + '.' + name if where else name
                for child in sorted(os.listdir(host_path)):
                    f, b = self.import_host(sub, os.path.join(host_path, child), replace, errors, progress,
                                            names=names, where=inner, expand=expand)
                    files += f
                    total += b
            else:
                with open(host_path, 'rb') as f:
                    data = f.read()
                self.add_file(dir_addr, name, data, load, exe, replace=replace)
                files, total = 1, len(data)
                if progress:
                    progress(name)
        except (ADFSError, OSError) as err:
            if errors is None:
                raise
            errors.append('%s: %s' % (host_path, err))
        return files, total


def import_entries(writer, dir_addr, src_disc, entries, replace=False, errors=None, progress=None):
    """Copy files and directories straight from another disc (for example a
    floppy image), keeping load/exec addresses, dates and access. Returns (files, bytes)."""
    files = total = 0
    for e in entries:
        try:
            if e.is_dir:
                check_name(e.name)
                _, raws = writer._dir_raw(dir_addr)
                raw = writer._find(raws, e.name)
                if raw is None:
                    sub = writer.make_dir(dir_addr, e.name)
                elif raw[25] & 0x08:
                    sub = int.from_bytes(raw[22:25], 'little')
                else:
                    raise ADFSError('"%s" is a file on the disc, but a directory in the image.' % e.name)
                f, b = import_entries(writer, sub, src_disc, src_disc.read_dir(e.addr, e.path),
                                      replace, errors, progress)
                files += f
                total += b
            else:
                data = src_disc.read_file(e)
                writer.add_file(dir_addr, e.name, data, e.load, e.exec, (e.attr & 0x37) or 0x03, replace)
                files += 1
                total += len(data)
                if progress:
                    progress(e.name)
        except (ADFSError, OSError) as err:
            if errors is None:
                raise
            errors.append('%s: %s' % (e.path, err))
    return files, total


# ---------------------------------------------------------------- zip archives
# RISC OS archivers (SparkFS, SparkPlug, Info-ZIP) keep each file's load and
# execution address in an extra field: id 0x4341 ("AC"), then "ARC0", load,
# exec, attributes, and a zero word. Inside such archives '.' in a name stands
# for RISC OS '/'.
def _zip_riscos(info):
    """(load, exec, ADFS attribute byte) from a zip entry, or None."""
    extra = info.extra
    pos = 0
    while pos + 4 <= len(extra):
        tag, size = struct.unpack('<HH', extra[pos:pos + 4])
        body = extra[pos + 4:pos + 4 + size]
        if tag == 0x4341 and len(body) >= 16 and body[:4] == b'ARC0':
            load, exe, attr = struct.unpack('<III', body[4:16])
            adfs_attr = (attr & 0x33) | (0x04 if attr & 0x08 else 0)
            return load, exe, adfs_attr or 0x03
        pos += 4 + size
    return None


def _zip_name(info):
    name = info.filename
    if not info.flag_bits & 0x800:             # not UTF-8: RISC OS names are Latin-1
        try:
            name = name.encode('cp437').decode('latin-1')
        except UnicodeError:
            pass
    return name


def zip_find_dir(zip_path, wanted):
    """Path inside the archive (ending in '/') of the first directory called
    `wanted`, shallowest first; None if there isn't one."""
    import zipfile
    best = None
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            parts = _zip_name(info).split('/')
            for i, part in enumerate(parts[:-1]):
                if part.lower() == wanted.lower() and (best is None or i < best.count('/') - 1):
                    best = '/'.join(parts[:i + 1]) + '/'
    return best


def zip_has_types(zip_path):
    """True if the archive carries RISC OS file types."""
    import zipfile
    with zipfile.ZipFile(zip_path) as zf:
        return any(_zip_riscos(i) for i in zf.infolist())


def import_zip(writer, dir_addr, zip_path, prefix='', replace=False, errors=None, progress=None,
               names=None, where=''):
    """Copy the contents of a zip archive (or of the directory `prefix` inside
    it) into a directory, keeping RISC OS file types. names, where: as for
    Writer.import_host. Returns (files, bytes)."""
    import zipfile
    files = total = 0
    dirs = {(): (dir_addr, where)}

    def get_dir(parts):
        """(address, path below the Names directory) for these (name, original) pairs."""
        if parts in dirs:
            return dirs[parts]
        parent, pwhere = get_dir(parts[:-1])
        name, original = parts[-1]
        if names:
            name = names.fit(parent, pwhere, name, original)
        addr = writer.subdir(parent, name, 'a directory in the archive')
        dirs[parts] = (addr, pwhere + '.' + name if pwhere else name)
        return dirs[parts]

    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            full = _zip_name(info)
            if not full.startswith(prefix) or full == prefix:
                continue
            try:
                is_dir = full.endswith('/')
                comps = [c for c in full[len(prefix):].split('/') if c]
                if not comps:
                    continue
                ro = _zip_riscos(info)
                when = datetime.datetime(*info.date_time).timestamp() if info.date_time[0] >= 1980 else None
                parts = []
                for i, comp in enumerate(comps):
                    last = i == len(comps) - 1
                    if ro is not None or not last or is_dir:
                        parts.append((comp.replace('.', '/') if ro is not None
                                      else from_host_name(comp, True)[0], comp))
                    else:
                        leaf, load, exe = from_host_name(comp, False, when)
                        parts.append((leaf, comp))
                if is_dir:
                    get_dir(tuple(parts))
                    continue
                parent, pwhere = get_dir(tuple(parts[:-1]))
                if ro is not None:
                    load, exe, attr = ro
                else:
                    attr = 0x03
                leaf = parts[-1][0]
                if names:
                    leaf = names.fit(parent, pwhere, leaf, parts[-1][1])
                data = zf.read(info)
                writer.add_file(parent, leaf, data, load, exe, attr, replace)
                files += 1
                total += len(data)
                if progress:
                    progress(leaf)
            except (ADFSError, OSError, zipfile.BadZipFile, NotImplementedError) as err:
                if errors is None:
                    raise
                errors.append('%s: %s' % (full, err))
    return files, total


def undo(source, undo_path):
    """Put back every map and directory sector saved in an undo file."""
    with open(undo_path, 'rb') as f:
        if f.read(len(UNDO_MAGIC)) != UNDO_MAGIC:
            raise ADFSError('Not an ArcDrive undo file.')
        records = []
        while True:
            head = f.read(12)
            if not head:
                break
            off, n = struct.unpack('<QI', head)
            data = f.read(n)
            if len(head) != 12 or len(data) != n or n != SECTOR:
                break                      # a record cut short was never acted on
            records.append((off, data))
    if not getattr(source, 'writable', False):
        source.open_for_write()
    for off, data in records:
        source.write(off, data)
    return len(records)


# ---------------------------------------------------------------- Windows drives
def drive_number(path):
    path = split_part(path)[0]
    m = re.match(r'^\\\\\.\\PHYSICALDRIVE(\d+)$', path, re.I)
    return int(m.group(1)) if m else None


def lock_windows_volumes(disk_number):
    """Windows refuses writes to a drive while it has a volume (drive letter)
    mounted on it. Lock and dismount this drive's volumes; they stay locked
    until the returned handles are closed. Refuses the Windows system drive."""
    import ctypes
    import string
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                    ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    invalid = wintypes.HANDLE(-1).value

    class DeviceNumber(ctypes.Structure):
        _fields_ = [('DeviceType', wintypes.DWORD), ('DeviceNumber', wintypes.DWORD),
                    ('PartitionNumber', wintypes.DWORD)]

    system = (os.environ.get('SystemDrive') or 'C:')[0].upper()
    handles = []
    mask = k32.GetLogicalDrives()
    n = wintypes.DWORD()
    for i, letter in enumerate(string.ascii_uppercase):
        if not (mask >> i) & 1 or k32.GetDriveTypeW(letter + ':\\') not in (2, 3):
            continue
        h = k32.CreateFileW('\\\\.\\%s:' % letter, 0xC0000000, 3, None, 3, 0, None)
        if h == invalid or h is None:
            continue
        num = DeviceNumber()
        ok = k32.DeviceIoControl(h, 0x2D1080, None, 0, ctypes.byref(num), ctypes.sizeof(num),
                                 ctypes.byref(n), None)
        if not ok or num.DeviceNumber != disk_number:
            k32.CloseHandle(h)
            continue
        if letter == system:
            k32.CloseHandle(h)
            for other in handles:
                k32.CloseHandle(other)
            raise ADFSError('That is the Windows system drive. Not writing to it.')
        if not k32.DeviceIoControl(h, 0x90018, None, 0, None, 0, ctypes.byref(n), None):
            k32.CloseHandle(h)
            for other in handles:
                k32.CloseHandle(other)
            raise ADFSError('Could not lock drive %s: - close any Explorer window or program '
                            'using it and try again.' % letter)
        k32.DeviceIoControl(h, 0x90020, None, 0, None, 0, ctypes.byref(n), None)
        handles.append(h)

    def release():
        for h in handles:
            k32.CloseHandle(h)
    return release


# ---------------------------------------------------------------- formatting
# The method is the one the Watford IDEForm / Acorn HForm programs use: pick
# the spare bits per zone that need the fewest zones and put the map nearest
# the start of a cylinder; mark the boot area and the map + root directory as
# fragment 2; everything else free.
BOOT_ADDR, BOOT_SIZE, ZONE0_BITS = 0xC00, 0x200, 480
MAX_DISC = 1 << 29          # RISC OS 3.1 (FileCore before 3.6) cannot go past 512 MB


def default_alloc(size):
    kb = size // 1024
    return 512 if kb < 40 * 1024 else (2048 if kb > 180 * 1024 else 1024)


def format_params(size, alloc, spt, heads, ss=512):
    """Returns dict(idlen, spare, zones, map_addr, crucial) or raises."""
    map_bits = size // alloc
    best = None
    for spare in range(32, ss * 8 - ZONE0_BITS - 64 + 1):
        used = ss * 8 - spare
        whole, odd = divmod(map_bits + ZONE0_BITS, used)
        zones = whole + (1 if odd else 0)
        map_zone = zones // 2
        map_addr = (used * map_zone - ZONE0_BITS) * alloc if map_zone else 0
        idlen = 10
        while True:
            idlen += 1
            if (used // (idlen + 1)) * whole + odd // (idlen + 1) <= 2 ** idlen:
                break
        if 0 < spare - 32 <= idlen or 0 < odd <= idlen:
            continue
        if idlen > 15 or zones > 127:
            raise ADFSError('Allocation unit too small for a disc this size.')
        if best is not None and zones > best['zones']:
            break
        cyl_off = map_addr % (ss * spt * heads)
        if best is None or cyl_off < best['cyl_off']:
            best = dict(idlen=idlen, spare=spare, zones=zones, map_addr=map_addr, cyl_off=cyl_off)
        if best['cyl_off'] == 0:
            break
    if best is None or best['zones'] < 2:
        raise ADFSError('Cannot format a disc of this size.')
    crucial = max(best['zones'] * ss * 2 + NEW_DIR_SIZE, alloc * (best['idlen'] + 1))
    crucial += -crucial % alloc
    best['crucial'] = crucial
    return best


def build_format(size, name, spt=63, heads=16, alloc=None, boot_option=0, drive=4, disc_id=None):
    """Returns (params, boot block, map, root directory) for a blank disc."""
    ss, log2ss = 512, 9
    if size % (ss * spt * heads) or size <= 0:
        raise ADFSError('Disc size must be a whole number of cylinders.')
    if size > MAX_DISC:
        raise ADFSError('RISC OS 3.1 cannot use more than 512 MB of a disc.')
    check_disc_name(name)
    alloc = alloc or default_alloc(size)
    p = format_params(size, alloc, spt, heads, ss)
    idlen, spare, zones = p['idlen'], p['spare'], p['zones']
    used = ss * 8 - spare
    root = 0x200 + zones * 2 + 1
    if disc_id is None:
        disc_id = int.from_bytes(os.urandom(2), 'little')

    rec = bytearray(60)
    rec[0], rec[1], rec[2] = log2ss, spt, heads
    rec[4], rec[5], rec[7], rec[9] = idlen, alloc.bit_length() - 1, boot_option, zones
    rec[10:12] = spare.to_bytes(2, 'little')
    rec[12:16] = root.to_bytes(4, 'little')
    rec[16:20] = size.to_bytes(4, 'little')
    rec[20:22] = disc_id.to_bytes(2, 'little')
    rec[22:32] = name.encode('latin-1').ljust(10, b' ')
    rec[34] = drive

    boot = bytearray(ss)
    boot[0:4] = (0x20000000).to_bytes(4, 'little')          # empty defect list
    boot[0x1B4:0x1B8] = (0x0D0C200A).to_bytes(4, 'little')  # drive timing bytes, as IDEForm writes
    boot[0x1C0:0x1D4] = rec[:20]
    boot[0x1C7] = 0
    boot[511] = _boot_sum(boot)

    total_bits = size // alloc + ZONE0_BITS
    m = bytearray(zones * ss)
    for z in range(zones):
        bits = 1 << 23
        used_end = 32 + min(used, total_bits - z * used)
        pos = 32

        def frag(bits, pos, length, value):
            if length <= idlen:
                raise ADFSError('Internal error building the map.')
            return bits | (value << pos) | (1 << (pos + length - 1))

        if z == 0:
            pos += ZONE0_BITS
            n = max((BOOT_ADDR + BOOT_SIZE) // alloc, idlen + 1)
            bits = frag(bits, pos, n, 2)
            pos += n
        elif z == zones // 2:
            n = p['crucial'] // alloc
            bits = frag(bits, pos, n, 2)
            pos += n
        if used_end > pos:
            bits = frag(bits, pos, used_end - pos, 0)        # the free space
            bits |= (pos - 8) << 8
        if ss * 8 > used_end:
            bits = frag(bits, used_end, ss * 8 - used_end, 1)    # spare bits and past the disc end
        zone = bytearray(bits.to_bytes(ss, 'little'))
        if z == 0:
            zone[4:64] = rec
            zone[3] = 0xFF
        zone[0] = zone_check(zone)
        m[z * ss:(z + 1) * ss] = zone

    rootdir = bytearray(NEW_DIR_SIZE)
    rootdir[1:5] = b'Hugo'
    rootdir[2010:2013] = root.to_bytes(3, 'little')
    rootdir[2013] = rootdir[2032] = ord('$')
    rootdir[2043:2047] = b'Hugo'
    rootdir[2047] = dir_check(rootdir)
    p.update(alloc=alloc, root=root, size=size)
    return p, bytes(boot), bytes(m), bytes(rootdir)


def _boot_sum(block):
    s = 0
    for i in range(510, -1, -1):
        s = (s & 0xFF) + (s >> 8) + block[i]
    return s & 0xFF


def check_disc_name(name):
    if not 1 <= len(name) <= 10:
        raise ADFSError('A disc name is 1 to 10 characters.')
    for ch in name:
        if ch in BAD_NAME_CHARS or ord(ch) < 33 or ord(ch) > 126:
            raise ADFSError('The character "%s" is not allowed in a disc name.' % ch)


def format_source(source, size, name, progress=None, **options):
    """Write a blank RISC OS disc onto an open, writable Source. Everything on
    it is lost. progress(done, total, what) is called before each step.
    Returns the parameters used."""
    p, boot, m, rootdir = build_format(size, name, **options)
    if not source.raw and source.size < size:
        raise ADFSError('The image file is smaller than the disc size asked for.')
    steps = [('clearing the start of the disc', 0, bytes(BOOT_ADDR)),
             ('writing the map', p['map_addr'], m),
             ('writing the second copy of the map', p['map_addr'] + len(m), m),
             ('writing the root directory', p['map_addr'] + 2 * len(m), rootdir),
             ('writing the boot block', BOOT_ADDR, boot)]   # last: the disc only becomes valid now
    for i, (what, offset, data) in enumerate(steps):
        if progress:
            progress(i, len(steps) + 1, what)
        source.write(offset, data)
    if progress:
        progress(len(steps), len(steps) + 1, 'checking')
    return p


def set_disc_options(writer, name=None, boot_option=None):
    """Change the disc name and/or boot option (0 none, 1 load, 2 run, 3 exec)."""
    d = writer.disc
    zone = bytearray(d.map[:d.ss])
    if name is not None:
        check_disc_name(name)
        zone[4 + 22:4 + 32] = name.encode('latin-1').ljust(10, b' ')
    if boot_option is not None:
        if boot_option not in (0, 1, 2, 3):
            raise ADFSError('Boot option must be 0 to 3.')
        zone[4 + 7] = boot_option
    zone[0] = zone_check(zone)
    size = d.nzones * d.ss
    for copy in (0, 1):
        writer._write_meta(d.map_addr + copy * size, zone)
    d.map[:d.ss] = zone
    d.index_map()
    writer.changes += 1
