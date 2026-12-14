import os, sys, hashlib, random, shutil, filecmp
import adfs, adfswrite
ORIG, WORK = '/tmp/t/orig.img', '/tmp/t/work.img'
def ok(c, msg):
    print(('PASS ' if c else 'FAIL ') + msg)
    if not c: sys.exit(1)
d = adfs.open_disc(WORK)
ok(d.check() == [], 'original disc checks clean')
orig_map = bytes(d.map)
orig_root = d.read_object(d.root, 2048)
w = adfswrite.Writer(d, '/tmp/t/undo.bin')
# 1. re-encoding every zone gives the same bytes
ok(all(w._encode_zone(z, d.zones[z]) == d.map[z*d.ss:(z+1)*d.ss] for z in range(d.nzones)), 'all 64 map zones re-encode byte for byte')
# 2. new directory and files of awkward sizes
t = w.make_dir(d.root, 'Test')
rnd = random.Random(1)
sizes = [0, 1, 511, 512, 2047, 2048, 2049, 32767, 32768, 32769, 100000, 9*2**20+123, 20*2**20+7]
blobs = {}
for i, n in enumerate(sizes):
    data = rnd.randbytes(n); blobs['f%d' % i] = data
    w.add_file(t, 'f%d' % i, data, *adfswrite.typed(0xFFD))
ok(d.check() == [], 'disc checks clean after adding 13 files (0 bytes to 20 MB)')
d2 = adfs.open_disc(WORK)
es, _ = d2.lookup('Test')
ok(all(d2.read_file(e) == blobs[e.name] for e in es) and len(es) == len(sizes), 'all files read back identical from a fresh open')
big = [e for e in es if e.name == 'f12'][0]
ok(len(d2.fragments[big.addr >> 8]) > 1, '20 MB file spans several fragments (%d)' % len(d2.fragments[big.addr >> 8]))
# 3. replace, exists, bad names
try: w.add_file(t, 'F3', b'x'); ok(False, 'duplicate refused')
except adfswrite.Exists: ok(True, 'duplicate name (different case) refused')
w.add_file(t, 'f3', b'replaced', replace=True)
ok(d.read_file([e for e in d.lookup('Test')[0] if e.name == 'f3'][0]) == b'replaced' and d.check() == [], 'replace works, disc clean')
for bad in ('waytoolongname', 'a b', 'a.b', ''):
    try: w.add_file(t, bad, b'x'); ok(False, 'bad name refused')
    except adfs.ADFSError: pass
ok(True, 'bad names refused')
# 4. delete everything added: map must be exactly as it started
w.delete(d.root, 'Test')
ok(d.check() == [], 'disc clean after deleting the directory tree')
ok(bytes(d.map) == orig_map, 'map is byte-identical to the original after add + delete')
# 5. round trip of the whole disc contents
shutil.rmtree('/tmp/t/x1', True); shutil.rmtree('/tmp/t/x2', True)
d.extract(d.root_dir(), '/tmp/t/x1')
c = w.make_dir(d.root, 'Copy')
errs = []
n = sum(w.import_host(c, os.path.join('/tmp/t/x1', f), errors=errs)[0] for f in sorted(os.listdir('/tmp/t/x1')))
ok(errs == [] and n == 878, 'copied all %d files of the disc back onto it under Copy' % n)
ok(d.check() == [], 'disc clean after copying 878 files in')
d3 = adfs.open_disc(WORK)
d3.extract(d3.lookup('Copy')[0], '/tmp/t/x2')
def same(a, b):
    c = filecmp.dircmp(a, b)
    if c.left_only or c.right_only or c.funny_files: return False
    if any(not filecmp.cmp(os.path.join(a, f), os.path.join(b, f), False) for f in c.common_files): return False
    return all(same(os.path.join(a, s), os.path.join(b, s)) for s in c.common_dirs)
ok(same('/tmp/t/x1', '/tmp/t/x2'), 'copy extracted again matches the original: names, types, contents')
# 6. fill the disc
k = 0
try:
    while True:
        w.add_file(d.root, 'fill%d' % k, b'\xAA' * (30*2**20)); k += 1
except adfs.ADFSError as e:
    ok('full' in str(e).lower(), 'disc full reported after %d x 30 MB (%s)' % (k, e))
ok(d.check() == [], 'disc clean when full (%.1f MB free)' % (d.free_bytes/2**20))
# 7. original files untouched
d4 = adfs.open_disc(WORK); shutil.rmtree('/tmp/t/x3', True)
d4.extract([e for e in d4.root_dir() if e.name in ('!Boot','Backup','PC','programs','TextFile')], '/tmp/t/x3')
ok(same('/tmp/t/x1', '/tmp/t/x3'), 'original files unchanged after all of that')
# 8. undo
d.src.close()
src = adfs.Source(WORK); nrec = adfswrite.undo(src, '/tmp/t/undo.bin'); src.close()
d5 = adfs.open_disc(WORK)
ok(bytes(d5.map) == orig_map and d5.read_object(d5.root, 2048) == orig_root and d5.check() == [], 'undo file (%d sectors) restores the original map and root directory' % nrec)
