"""Drives the window's logic without a screen: tkinter is replaced by stand-ins
and every dialog answers from a script. Checks the flows, not the looks."""
import sys, types, os, shutil, threading
from unittest import mock

answers = []
def dialog(kind):
    def f(*a, **k):
        want, value = answers.pop(0)
        assert want == kind, 'expected %s dialog, got %s %r' % (want, kind, a[1:2] or k.get('title'))
        return value
    return f
class Tree:
    def __init__(self, *a, **k): self.kids = {'': []}; self.par = {}; self.sel = []; self.n = 0
    def heading(self, *a, **k): pass
    column = configure = bind = pack = heading
    def yview(self, *a): pass
    def insert(self, parent, where, text='', values=()):
        self.n += 1; i = 'I%d' % self.n; self.kids[parent].append(i); self.kids[i] = []; self.par[i] = parent; self.text = getattr(self, 'text', {}); self.text[i] = text; return i
    def get_children(self, item=''): return tuple(self.kids.get(item, ()))
    def delete(self, *items):
        for i in items:
            for k in list(self.kids.get(i, ())): self.delete(k)
            self.kids[self.par[i]].remove(i); del self.kids[i]
    def parent(self, i): return self.par[i]
    def selection(self): return tuple(self.sel)
    def selection_remove(self, items): self.sel = [i for i in self.sel if i not in items]
    def identify_row(self, y): return '' if y > 1000 else (self.sel[0] if self.sel else '')
    def focus(self): return self.sel[0] if self.sel else ''
    def find(self, name): return [i for i, t in self.text.items() if t == name and i in self.kids][0]
tk = types.ModuleType('tkinter'); ttk = types.ModuleType('tkinter.ttk')
widget = lambda *a, **k: mock.MagicMock()
tk.Tk = tk.Toplevel = tk.Listbox = widget
class Var:
    def __init__(self, value=''): self.v = value
    def set(self, v): self.v = v
    def get(self): return self.v
tk.StringVar = tk.BooleanVar = Var
ttk.Frame = ttk.Button = ttk.Label = ttk.Scrollbar = ttk.Progressbar = ttk.Checkbutton = widget; ttk.Treeview = Tree
fd = types.ModuleType('fd'); mb = types.ModuleType('mb'); sd = types.ModuleType('sd')
for n in ('askopenfilename', 'askopenfilenames', 'askdirectory', 'asksaveasfilename'): setattr(fd, n, dialog(n))
for n in ('askyesno', 'askyesnocancel', 'askokcancel'): setattr(mb, n, dialog(n))
shown = []
for n in ('showinfo', 'showwarning', 'showerror'): setattr(mb, n, (lambda n: lambda t, m, **k: shown.append((n, m)))(n))
for n in ('askstring', 'askinteger'): setattr(sd, n, dialog(n))
tk.ttk, tk.filedialog, tk.messagebox, tk.simpledialog = ttk, fd, mb, sd
sys.modules.update({'tkinter': tk, 'tkinter.ttk': ttk, 'tkinter.filedialog': fd, 'tkinter.messagebox': mb, 'tkinter.simpledialog': sd})
class Now(threading.Thread):
    def start(self): self.run()
threading.Thread = Now
import arcdrive, adfs
def ok(c, m):
    print(('PASS ' if c else 'FAIL ') + m)
    if not c: print(shown[-3:]); sys.exit(1)
root = mock.MagicMock(); root.after = lambda ms, fn, *a: fn(*a)
arcdrive.HERE = '/tmp/t/guihome'
app = arcdrive.App(root)
IMG = '/tmp/t/gui.img'
if os.path.exists(IMG): os.remove(IMG)
# format a new image, then boot setup straight after
answers[:] = [('askyesnocancel', False), ('asksaveasfilename', IMG), ('askinteger', 100), ('askinteger', 100),
              ('askstring', 'TestDisc'), ('askstring', 'FORMAT'), ('askyesno', True),
              ('askyesnocancel', True), ('askdirectory', '/tmp/t/x1/!Boot'), ('askstring', 'BootDisc'), ('askyesno', True),
              ('askyesno', True), ('askdirectory', '/tmp/t/x1/programs/Zip'), ('askyesno', False), ('askokcancel', True)]
app.format_disc()
ok(answers == [] and not [s for s in shown if s[0] == 'showerror'], 'format + boot setup ran through every dialog without an error box')
d = adfs.open_disc(IMG)
names = [e.name for e in d.root_dir()]
ok(d.name == 'BootDisc' and d.map[4 + 7] == 2 and names == ['!Boot', 'Zip'] and d.check() == [], 'new disc: named, boot option 2, !Boot and Zip present, checks clean')
want = sum(len(f) for _, _, f in os.walk('/tmp/t/x1/!Boot')); got = sum(1 for e in d.walk(d.lookup('!Boot')[0]) if not e.is_dir)
ok(want == got, '!Boot has all %d files' % got); d.src.close()
# floppy image into a new directory
answers[:] = [('askopenfilename', '/tmp/t/ADFS_F.adf'), ('askstring', 'Flop')]
app.tree.sel = []; app.add_floppy()
ok(answers == [] and 'Flop' in [e.name for e in app.disc.root_dir()] and len(app.disc.lookup('Flop.Games')[0]) == 4, 'floppy image copied into $.Flop')
# new directory inside Flop, add a file, delete, copy out, check, undo
app.tree.sel = [app.tree.find('Flop')]
answers[:] = [('askstring', 'Sub')]; app.new_dir()
os.makedirs('/tmp/t/gin', exist_ok=True); open('/tmp/t/gin/hello.txt', 'w').write('hi')
answers[:] = [('askopenfilenames', ('/tmp/t/gin/hello.txt',))]; app.add_files()
ok(sorted(e.name for e in app.disc.lookup('Flop')[0]) == ['Games', 'ReadMe', 'Sub', 'hello/txt'], 'new directory and added file appear in $.Flop')
app.on_open(None); app.tree.sel = [app.tree.find('hello/txt')]
answers[:] = [('askokcancel', True)]; app.delete()
ok('hello/txt' not in [e.name for e in app.disc.lookup('Flop')[0]], 'delete removes the file')
shutil.rmtree('/tmp/t/gout', True); app.tree.sel = [app.tree.find('Flop')]
answers[:] = [('askdirectory', '/tmp/t/gout')]; os.makedirs('/tmp/t/gout'); app.copy_selected()
ok(os.path.exists('/tmp/t/gout/Flop/Games/g3,ffb'), 'copy to PC writes the files')
app.check_disc(); ok(shown[-1][0] == 'showinfo' and 'No problems' in shown[-1][1], 'check disc reports no problems')
answers[:] = [('askokcancel', True)]; app.undo()
ok(answers == [] and app.disc is not None and app.disc.root_dir() == [] and app.disc.check() == [], 'undo returns the disc to the freshly formatted state')
# opening a floppy image directly, and refusing to change it
app.open('/tmp/t/L.adl'); ok(app.disc.kind == 'L' and len(app.tree.get_children()) == 2, 'floppy image opens for browsing')
answers[:] = [('askstring', 'X'), ('askokcancel', True)]; app.tree.sel = []; app.new_dir()
ok(shown[-1][0] == 'showerror' and 'Floppy' in shown[-1][1], 'changing a floppy image is refused with a message')

# zip archive with RISC OS types: build one from the extracted !Boot, then use it for boot setup
import zipfile, struct, adfswrite
Z = '/tmp/t/uniboot.zip'
with zipfile.ZipFile(Z, 'w', zipfile.ZIP_DEFLATED) as zf:
    for base, dirs, files in os.walk('/tmp/t/x1/!Boot'):
        if not files and not dirs:       # an empty directory: archives list these by name
            rel = os.path.relpath(base, '/tmp/t/x1').split(os.sep)
            zf.writestr(zipfile.ZipInfo('UniBoot/' + '/'.join(adfswrite.from_host_name(p, True)[0].replace('/', '.') for p in rel) + '/'), '')
        for f in files:
            host = os.path.join(base, f)
            name, load, exe = adfswrite.from_host_name(f, False, os.path.getmtime(host))
            rel = os.path.relpath(base, '/tmp/t/x1').split(os.sep)
            parts = [adfswrite.from_host_name(p, True)[0].replace('/', '.') for p in rel] + [name.replace('/', '.')]
            zi = zipfile.ZipInfo('UniBoot/' + '/'.join(parts)); zi.compress_type = zipfile.ZIP_DEFLATED
            zi.extra = struct.pack('<HH4sIIII', 0x4341, 20, b'ARC0', load, exe, 0x13, 0)
            zf.writestr(zi, open(host, 'rb').read())
IMG2 = '/tmp/t/gui2.img'
if os.path.exists(IMG2): os.remove(IMG2)
shown.clear()
answers[:] = [('askyesnocancel', False), ('asksaveasfilename', IMG2), ('askinteger', 100), ('askinteger', 100),
              ('askstring', 'ZipDisc'), ('askstring', 'FORMAT'), ('askyesno', True),
              ('askyesnocancel', False), ('askopenfilename', Z), ('askstring', 'ZipDisc'), ('askyesno', True),
              ('askyesno', False), ('askokcancel', True)]
app.format_disc()
ok(answers == [] and not [s for s in shown if s[0] != 'showinfo'], 'boot setup from a zip archive ran without an error or warning')
a = adfs.open_disc(IMG); b = adfs.open_disc(IMG2)
wa = adfswrite.Writer(a, '/tmp/t/u9.bin'); ba = wa.make_dir(a.root, '!Boot')
for c in sorted(os.listdir('/tmp/t/x1/!Boot')): wa.import_host(ba, os.path.join('/tmp/t/x1/!Boot', c))
def tree(d): return {e.path: (e.is_dir, e.filetype, e.load >> 8 if e.has_type else e.load, None if e.is_dir else d.read_file(e)) for e in d.walk(d.lookup('!Boot')[0])}
ok(tree(a) == tree(b) and len(tree(b)) > 262 and b.check() == [], '!Boot from the zip is identical to !Boot from the folder: names, types, contents')
# plain zip unpacked into a directory
with zipfile.ZipFile('/tmp/t/plain.zip', 'w') as zf:
    zf.writestr('docs/readme.txt', 'hello'); zf.writestr('docs/Prog,ffb', 'x'); zf.writestr('top.dat', 'y')
answers[:] = [('askopenfilename', '/tmp/t/plain.zip'), ('askokcancel', True), ('askokcancel', True)]
app.tree.sel = []; app.add_zip()
got = {e.path: e.filetype for e in app.disc.walk() if not e.path.startswith('!Boot')}
ok(got == {'docs': 0xFFD, 'docs.readme/txt': 0xFFF, 'docs.Prog': 0xFFB, 'top/dat': 0xFFD}, 'plain zip unpacked with types from endings and extensions, after a warning')
# a PC name too long for RISC OS: ArcDrive asks for another, keeps the type from the ending
open('/tmp/t/gin/spark_s.bin', 'wb').write(b'abc'); open('/tmp/t/gin/toolongname,ff8', 'wb').write(b'xyz')
answers[:] = [('askopenfilenames', ('/tmp/t/gin/spark_s.bin', '/tmp/t/gin/toolongname,ff8', '/tmp/t/gin/hello.txt')),
              ('askyesnocancel', False),
              ('askstring', 'also much too long'), ('askstring', 'SparkFS,ff8'), ('askstring', None)]
app.tree.sel = []; app.add_files()
got = {e.name: e.filetype for e in app.disc.root_dir()}
ok(answers == [] and got.get('SparkFS') == 0xFF8 and got.get('hello/txt') == 0xFFF and 'toolongnam' not in got
   and app.disc.check() == [], 'too-long name: asks again until it fits and takes a type, Cancel leaves that file out, the rest are added')
# the same files with "shorten automatically": numbered names, and a list of the originals
import zipfile as _zf
answers[:] = [('askstring', 'Auto')]; app.tree.sel = []; app.new_dir()
answers[:] = [('askopenfilenames', ('/tmp/t/gin/spark_s.bin', '/tmp/t/gin/toolongname,ff8', '/tmp/t/gin/hello.txt')),
              ('askyesnocancel', True)]
app.tree.sel = [app.tree.find('Auto')]; app.add_files()
auto = {e.name: e for e in app.disc.lookup('Auto')[0]}
log = app.disc.read_file(auto['LongNames']).decode('latin-1') if 'LongNames' in auto else ''
ok(answers == [] and set(auto) == {'t_1', 's_1', 'hello/txt', 'LongNames'}
   and auto['t_1'].filetype == 0xFF8 and 't_1\ttoolongname,ff8' in log and 's_1\tspark_s.bin' in log and app.disc.check() == [],
   'shorten automatically: toolongname,ff8 becomes t_1 with its type kept, spark_s.bin becomes s_1, and LongNames lists the originals')
# a folder holding a zip archive: offered, and unpacked into a directory of its own
os.makedirs('/tmp/t/gexp/sub', exist_ok=True)
with _zf.ZipFile('/tmp/t/gexp/sub/Archive.zip', 'w') as z:
    z.writestr('readme.txt', 'in the zip'); z.writestr('a very long file name.txt', 'long')
open('/tmp/t/gexp/plain.txt', 'w').write('plain')
answers[:] = [('askdirectory', '/tmp/t/gexp'), ('askyesnocancel', True), ('askyesnocancel', True)]
app.tree.sel = [app.tree.find('Auto')]; app.add_folder()
inz = {e.name: e for e in app.disc.lookup('Auto.gexp.sub.Archive')[0]}
ok(answers == [] and set(inz) == {'readme/txt', 'a_1'} and app.disc.read_file(inz['readme/txt']) == b'in the zip'
   and 'gexp.sub.Archive.a_1\ta very long file name.txt' in app.disc.read_file({e.name: e for e in app.disc.lookup('Auto')[0]}['LongNames']).decode('latin-1')
   and app.disc.check() == [], 'a zip inside a folder is offered and unpacked into its own directory, long names inside it numbered and listed')
# the destination line, and choosing the top level again
app.tree.sel = [app.tree.find('docs')]; app.show_target()
inside = app.where.get()
app.on_click(types.SimpleNamespace(y=5000))
ok('$.docs' in inside and app.tree.sel == [] and app.where.get().rstrip().endswith('$'), 'destination line follows the selection; a click on empty space chooses $')

