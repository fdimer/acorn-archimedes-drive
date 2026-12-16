"""Two RISC OS discs on one card: the second starts 512 MB in ('::2' on the path).
Needs about 1 GB of (sparse) space in the temporary folder."""
import os, sys, hashlib, tempfile
import adfs, adfswrite
fails = 0
def ok(c, msg):
    global fails
    if not c: fails += 1
    print(('PASS ' if c else 'FAIL ') + msg)
CYL = 16 * 63 * 512
CARD = 2030 * CYL                                # the 1 GB card: 2030 cylinders
tmp = tempfile.mkdtemp(prefix='arcparts'); img = os.path.join(tmp, 'card.img')
with open(img, 'wb') as f: f.truncate(CARD)
first = adfswrite.MAX_DISC // CYL * CYL          # 1040 cylinders
second = (CARD - adfs.PART2) // CYL * CYL        # 989 cylinders
ok(first <= adfs.PART2 and second == 989 * CYL, 'the first disc (1040 cylinders) ends before 512 MB; the second can be 989 cylinders (487 MB)')

def fmt(path, size, name, drive):
    src = adfs.Source(path); src.open_for_write()
    try: adfswrite.format_source(src, size, name, spt=63, heads=16, drive=drive)
    finally: src.close()
def digest(lo, hi):
    h = hashlib.md5()
    with open(img, 'rb') as f:
        f.seek(lo)
        while lo < hi:
            b = f.read(min(1 << 22, hi - lo)); h.update(b); lo += len(b)
    return h.hexdigest()

fmt(img, first, 'HardDisc4', 4)
low = digest(0, adfs.PART2)
fmt(img + '::2', second, 'HardDisc5', 5)
ok(digest(0, adfs.PART2) == low, 'formatting the second part changes nothing in the first 512 MB')
with open(img, 'rb') as f:
    f.seek(adfs.PART2 + 0xC00); boot = f.read(512)
ok(adfs.boot_block_check(boot) == boot[511] and boot[0x1C0 + 1] == 63 and boot[0x1C0 + 2] == 16, "the second disc's boot block is 512 MB + C00h into the card (sector 1,048,582)")

d4, d5 = adfs.open_disc(img), adfs.open_disc(img + '::2')
ok((d4.name, d4.disc_size) == ('HardDisc4', first) and (d5.name, d5.disc_size) == ('HardDisc5', second), 'both open: HardDisc4 (%d MB) and HardDisc5 (%d MB)' % (first >> 20, second >> 20))
ok(d4.check() == [] and d5.check() == [], 'both pass the disc check when blank')
d4.src.close()

# write to the second disc only
w = adfswrite.Writer(d5, os.path.join(tmp, 'undo5.bin'))
big = os.urandom(3 * 2**20 + 123); small = b'second part\n'
root = d5.root
w.make_dir(root, 'Docs')
docs = [e for e in d5.root_dir() if e.name == 'Docs'][0]
w.add_file(root, 'Big', big, load=0xFFFFFD00, exe=0)
w.add_file(docs.addr, 'Note', small, load=0xFFFFFF00, exe=0)
d5.src.close()
ok(digest(0, adfs.PART2) == low, 'writing a 3 MB file and a directory to the second disc leaves the first 512 MB untouched')
d5 = adfs.open_disc(img + '::2')
ok(d5.read_file([e for e in d5.root_dir() if e.name == 'Big'][0]) == big and d5.read_file(d5.lookup('Docs')[0][0]) == small, 'both files read back identical from the second disc')
ok(d5.check() == [], 'the second disc passes the disc check after writing')
d5.src.close()

# and the first disc is still a separate, working disc
high = digest(adfs.PART2, CARD)
d4 = adfs.open_disc(img); w = adfswrite.Writer(d4, os.path.join(tmp, 'undo4.bin'))
w.add_file(d4.root, 'First', b'first part\n', load=0xFFFFFF00, exe=0)
d4.src.close()
ok(digest(adfs.PART2, CARD) == high, 'writing to the first disc leaves everything from 512 MB on untouched')
d4 = adfs.open_disc(img)
ok([e.name for e in d4.root_dir()] == ['First'] and d4.check() == [], "the first disc holds only its own file and passes the check")
d4.src.close()

# an image too small for a second part
small_img = os.path.join(tmp, 'small.img')
with open(small_img, 'wb') as f: f.truncate(100 * CYL)
try: adfs.Source(small_img + '::2'); ok(False, 'a small image has no second part')
except adfs.ADFSError as err: ok('second part' in str(err), 'a small image has no second part: "%s"' % err)
ok(adfswrite.drive_number(r'\\.\PHYSICALDRIVE3::2') == 3 and adfs.split_part('x.img') == ('x.img', 0), 'a drive path with ::2 still names the same Windows drive')
for f in os.listdir(tmp): os.remove(os.path.join(tmp, f))
os.rmdir(tmp)
print('%d FAILED' % fails if fails else 'all passed'); sys.exit(1 if fails else 0)
