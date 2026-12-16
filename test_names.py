"""Automatic short names (b_1, b_2 ...) with the LongNames list, and unpacking of
zip archives and floppy images found inside a folder."""
import os, sys, shutil, tempfile, zipfile
import adfs, adfswrite
fails = 0
def ok(c, msg):
    global fails
    if not c: fails += 1
    print(('PASS ' if c else 'FAIL ') + msg)
tmp = tempfile.mkdtemp(prefix='arcnames'); img = os.path.join(tmp, 'd.img')
with open(img, 'wb') as f: f.truncate(40 * 2**20)
s = adfs.Source(img); s.open_for_write(); adfswrite.format_source(s, 40 * 2**20 // (16*63*512) * (16*63*512), 'Names', spt=63, heads=16); s.close()
src = os.path.join(tmp, 'Stuff'); os.makedirs(os.path.join(src, 'a folder with a long name'))
files = {'blalalalalallal.txt': b'one', 'blalalalalalXXX.txt': b'two', 'short.txt': b'three', 'my file,ffb': b'basic',
         os.path.join('a folder with a long name', 'inner document.txt'): b'four'}
for name, data in files.items():
    with open(os.path.join(src, name), 'wb') as f: f.write(data)
with zipfile.ZipFile(os.path.join(src, 'Pack.zip'), 'w') as z:
    z.writestr('notes.txt', 'zipped'); z.writestr('deep/another long name here.txt', 'deep')
FLOPPY = '/tmp/t/ADFS_E.adf'
if os.path.exists(FLOPPY): shutil.copy(FLOPPY, os.path.join(src, 'Floppy1.adf'))

def tree(d, entries=None, pre=''):
    out = {}
    for e in (entries if entries is not None else d.root_dir()):
        if e.is_dir: out.update(tree(d, d.read_dir(e.addr, e.path), pre + e.name + '.'))
        else: out[pre + e.name] = e
    return out
def add(expand, replace=False):
    d = adfs.open_disc(img); w = adfswrite.Writer(d, os.path.join(tmp, 'undo')); errors = []
    names = adfswrite.Names(w, d.root)
    n = w.import_host(d.root, src, replace, errors, names=names, expand=expand); names.save()
    d.src.close(); d = adfs.open_disc(img)
    return d, tree(d), errors, names, n

ok(adfswrite.long_names([src]) == (6 if os.path.exists(FLOPPY) else 5), 'the names in the folder that will not do on RISC OS are counted')
z, f = adfswrite.find_expandable([src])
ok(len(z) == 1 and len(f) == (1 if os.path.exists(FLOPPY) else 0), 'the zip archive and the floppy image inside the folder are found')

d, t, errors, names, n = add(expand=True)
ok(errors == [] and d.check() == [], 'the folder is added with no problems and the disc checks clean')
ok(d.read_file(t['Stuff.b_1']) == b'two' and d.read_file(t['Stuff.b_2']) == b'one', 'two names that would be the same when cut to 10 characters become b_1 and b_2')
ok(t['Stuff.m_1'].filetype == 0xFFB and d.read_file(t['Stuff.m_1']) == b'basic', 'a name with a space becomes m_1 and keeps the file type from its ,ffb ending')
ok(d.read_file(t['Stuff.a_1.i_1']) == b'four' and d.read_file(t['Stuff.short/txt']) == b'three', 'a long folder name and the long name inside it are both shortened; a name that fits is left alone')
ok(d.read_file(t['Stuff.Pack.notes/txt']) == b'zipped' and d.read_file(t['Stuff.Pack.deep.a_1']) == b'deep' and 'Stuff.Pack/zip' not in t, 'the zip is unpacked into a directory called Pack, not copied as a file')
log = d.read_file(t['LongNames']).decode('latin-1')
want = ['Stuff.b_1\tblalalalalalXXX.txt', 'Stuff.b_2\tblalalalalallal.txt', 'Stuff.m_1\tmy file,ffb', 'Stuff.a_1\ta folder with a long name',
        'Stuff.a_1.i_1\tinner document.txt', 'Stuff.Pack.deep.a_1\tanother long name here.txt']
ok(all(w in log for w in want) and t['LongNames'].filetype == 0xFFF, 'LongNames, a text file beside the folder, lists every shortened name with its original')
if os.path.exists(FLOPPY):
    fl = adfs.open_disc(FLOPPY); ftree = tree(fl); fl.src.close()
    inside = {k[len('Stuff.Floppy1.'):]: v for k, v in t.items() if k.startswith('Stuff.Floppy1.')}
    ok(set(inside) == set(ftree) and len(inside) > 0, 'the floppy image is unpacked into a directory called Floppy1 with all %d of its files' % len(ftree))
before = set(t); d.src.close()

d, t2, errors, names, n = add(expand=True, replace=True)
ok(set(t2) == before and errors == [] and d.check() == [], 'adding the same folder again (replacing) gives the same short names: nothing is numbered twice')
d.src.close()

# a name already in use is not taken again
d = adfs.open_disc(img); w = adfswrite.Writer(d, os.path.join(tmp, 'undo'))
sub = w.make_dir(d.root, 'Other'); w.add_file(sub, 'b_1', b'mine', 0xFFFFFF00, 0)
names = adfswrite.Names(w, sub); w.import_host(sub, os.path.join(src, 'blalalalalallal.txt'), names=names); names.save()
d.src.close(); d = adfs.open_disc(img); t3 = tree(d)
ok(d.read_file(t3['Other.b_1']) == b'mine' and d.read_file(t3['Other.b_2']) == b'one', 'a short name already on the disc is not reused: the new file becomes b_2')
d.src.close()

# without expanding, and without a Names object, things are as before
d = adfs.open_disc(img); w = adfswrite.Writer(d, os.path.join(tmp, 'undo')); errors = []
sub = w.make_dir(d.root, 'Plain'); w.import_host(sub, os.path.join(src, 'Pack.zip'), errors=errors)
w.import_host(sub, os.path.join(src, 'blalalalalallal.txt'), errors=errors)
d.src.close(); d = adfs.open_disc(img); t4 = tree(d)
ok('Plain.Pack/zip' in t4 and len(errors) == 1 and 'longer than 10' in errors[0], 'left alone, a zip is copied as a file and a long name is still refused with a message')
d.src.close(); shutil.rmtree(tmp)
print('%d FAILED' % fails if fails else 'all passed'); sys.exit(1 if fails else 0)
