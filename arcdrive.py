#!/usr/bin/env python3
"""ArcDrive: browse an Acorn Archimedes (RISC OS ADFS) hard disc on a PC, copy
files off it and copy files onto it.

Run:  python arcdrive.py            (then pick a drive or an image file)
      python arcdrive.py FILE       (open an image file straight away)

To use a real drive on Windows, run it as administrator (ArcDrive.bat does).
"""
import os
import sys
import json
import time
import subprocess
import threading
import zipfile
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

import adfs
import adfswrite

FILETYPES = {0xFFF: 'Text', 0xFFB: 'BASIC', 0xFF8: 'Absolute', 0xFFA: 'Module', 0xFFD: 'Data',
             0xFEB: 'Obey', 0xFFE: 'Command', 0xFF9: 'Sprite', 0xAFF: 'Draw', 0xFF6: 'Font',
             0xFEC: 'Template', 0xFF2: 'Config', 0xFCA: 'Squash', 0xDDC: 'Archive',
             0xFC8: 'DOSDisc', 0xFE4: 'DOS', 0xFAE: 'Resource', 0xFEA: 'Desktop',
             0xFFC: 'Utility', 0xFF7: 'BBC font', 0xFED: 'Palette', 0xD94: 'ArtWorks',
             0xBBC: 'BBC ROM', 0xFF5: 'PoScript', 0xFF4: 'Printout', 0xFE0: 'Accessory',
             0xA91: 'Zip'}
HERE = os.path.dirname(os.path.abspath(__file__))
MIN_PART = 20 * 2**20          # the smallest disc worth formatting


def list_drives():
    """Physical drives on Windows: [(device, label)]."""
    if os.name != 'nt':
        return []
    cmd = ['powershell', '-NoProfile', '-Command',
           'Get-CimInstance Win32_DiskDrive | Select-Object DeviceID,Model,Size,InterfaceType,Index'
           ' | ConvertTo-Json']
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        data = json.loads(out) if out.strip() else []
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    if isinstance(data, dict):
        data = [data]
    drives = []
    for d in sorted(data, key=lambda x: x.get('Index') or 0):
        size = int(d.get('Size') or 0)
        label = 'Drive %s: %s, %.1f GB (%s)' % (d.get('Index'), (d.get('Model') or '').strip(),
                                                size / 1e9, d.get('InterfaceType') or '?')
        drives.append((d['DeviceID'], label, size))
    return drives


class App:
    def __init__(self, root, path=None):
        self.root = root
        self.disc = None
        self.path = None
        self.writer = None
        self.unlock = None
        self.busy = False
        root.title('ArcDrive')
        root.geometry('980x620')
        root.protocol('WM_DELETE_WINDOW', self.quit)

        bar = ttk.Frame(root, padding=(6, 6, 6, 2))
        bar.pack(fill='x')
        bar2 = ttk.Frame(root, padding=(6, 2, 6, 6))
        bar2.pack(fill='x')
        bar3 = ttk.Frame(root, padding=(6, 0, 6, 4))
        bar3.pack(fill='x')
        self.buttons = []

        def button(parent, text, command, always=False):
            b = ttk.Button(parent, text=text, command=command)
            b.pack(side='left', padx=(0, 6))
            if not always:
                b['state'] = 'disabled'
                self.buttons.append(b)
            return b

        button(bar, 'Open drive...', self.pick_drive, True)
        button(bar, 'Open image file...', self.pick_file, True)
        button(bar, 'Copy selected to PC...', self.copy_selected)
        button(bar, 'Copy whole disc to PC...', self.copy_all)
        button(bar, 'Check disc', self.check_disc)
        button(bar, 'Back up disc...', self.backup)
        button(bar, 'Format a disc...', self.format_disc, True)
        ttk.Label(bar2, text='Change the disc:').pack(side='left', padx=(0, 6))
        button(bar2, 'Add files...', self.add_files)
        button(bar2, 'Add folder...', self.add_folder)
        button(bar2, 'Add zip...', self.add_zip)
        button(bar2, 'Add floppy image...', self.add_floppy)
        button(bar2, 'New directory...', self.new_dir)
        button(bar2, 'Delete...', self.delete)
        self.undo_btn = ttk.Button(bar2, text='Undo all changes', command=self.undo, state='disabled')
        self.undo_btn.pack(side='left', padx=(0, 6))
        button(bar2, 'Boot disc setup...', self.boot_setup)
        self.where = tk.StringVar(value='')
        ttk.Label(bar3, textvariable=self.where, anchor='w').pack(side='left')

        cols = ('type', 'size', 'date', 'attr')
        self.tree = ttk.Treeview(root, columns=cols, selectmode='extended')
        self.tree.heading('#0', text='Name')
        for c, t, w in (('type', 'Type', 110), ('size', 'Size', 90), ('date', 'Date', 130),
                        ('attr', 'Access', 60)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor='e' if c == 'size' else 'w', stretch=False)
        self.tree.column('#0', width=400)
        scroll = ttk.Scrollbar(root, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewOpen>>', self.on_open)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.show_target())
        self.tree.bind('<Button-1>', self.on_click, add='+')
        self.tree.bind('<Escape>', lambda e: self.select_root())

        self.bar = ttk.Progressbar(root, mode='determinate', maximum=100)
        self.bar.pack(fill='x', padx=6)
        self.status = tk.StringVar(value='Open a drive or an image file.')
        ttk.Label(root, textvariable=self.status, padding=6, anchor='w').pack(fill='x')
        self.entries = {}      # tree item -> Entry
        if path:
            root.after(100, lambda: self.open(path))

    # ---- helpers
    def enable(self, on):
        on = on and self.disc is not None
        for b in self.buttons:
            b['state'] = 'normal' if on else 'disabled'
        self.undo_btn['state'] = 'normal' if on and self.writer and self.writer.changes else 'disabled'

    def run(self, work, done, message):
        """Run work() off the main thread, then done(result or exception)."""
        if self.busy:
            return
        self.busy = True
        self.enable(False)
        self.status.set(message)
        self.bar.configure(mode='indeterminate')     # until the job reports how far it is
        self.bar.start(20)

        def thread():
            try:
                result = work()
            except Exception as err:          # shown to the user in finish()
                result = err
            self.root.after(0, finish, result)

        def finish(result):
            self.bar.stop()
            self.bar.configure(mode='determinate', value=0)
            self.busy = False
            self.enable(True)
            self.show_space()
            done(result)

        threading.Thread(target=thread, daemon=True).start()

    def progress(self, text, fraction=None):
        self.root.after(0, self.show_progress, text, fraction)

    def show_progress(self, text, fraction):
        if not self.busy:
            return
        self.status.set(text)
        if fraction is not None:
            self.bar.stop()
            self.bar.configure(mode='determinate', value=int(fraction * 100))

    def show_space(self, extra=''):
        if self.disc:
            self.status.set('%s: %.0f MB disc, %.1f MB free. %s' % (
                self.disc.name, self.disc.disc_size / 2**20, self.disc.free_bytes / 2**20, extra))

    def quit(self):
        self.close_disc()
        self.root.destroy()

    def close_disc(self):
        if self.disc:
            self.disc.src.close()
        if self.unlock:
            self.unlock()
        self.disc = self.writer = self.unlock = None
        if getattr(self, 'where', None):
            self.where.set('')

    # ---- opening
    def pick_file(self):
        path = filedialog.askopenfilename(
            title='Open a disc image',
            filetypes=[('Disc images', '*.img *.hdf *.adf *.adl *.dd *.bin *.part0'),
                       ('All files', '*.*')])
        if path:
            self.open(self.which_part(path))

    def which_part(self, path, verb='Open'):
        """For an image big enough to hold two discs, ask which one is meant."""
        try:
            big = not path.endswith('.part0') and os.path.getsize(path) >= adfs.PART2 + MIN_PART
        except OSError:
            big = False
        if not big:
            return path
        second = messagebox.askyesnocancel(
            'ArcDrive', 'This image is bigger than 512 MB, so it can hold two RISC OS discs '
            '(a card split by the two-partition Watford ROM).\n\n'
            'Yes = %s the second part (drive :5)\nNo = the first part (drive :4)' % verb.lower())
        if second is None:
            return None
        return path + adfs.PART_SUFFIX if second else path

    def pick_drive(self, chosen=None, prompt='Pick the Archimedes drive.'):
        drives = list_drives()
        if not drives:
            messagebox.showinfo('ArcDrive', 'No drives found (this works on Windows only).')
            return
        win = tk.Toplevel(self.root)
        win.title('Open drive')
        win.transient(self.root)
        ttk.Label(win, text=prompt, padding=8).pack(anchor='w')
        box = tk.Listbox(win, width=70, height=min(10, len(drives)))
        for _, label, _ in drives:
            box.insert('end', label)
        box.pack(padx=8)
        second = tk.BooleanVar(value=False)
        if any(size >= adfs.PART2 + MIN_PART for _, _, size in drives):
            ttk.Checkbutton(win, variable=second, text='Second part of the card (drive :5 with the '
                            'two-partition Watford ROM)').pack(anchor='w', padx=8, pady=(6, 0))

        def go():
            sel = box.curselection()
            if sel:
                path, label, size = drives[sel[0]]
                if second.get():
                    if size < adfs.PART2 + MIN_PART:
                        messagebox.showerror('ArcDrive', 'That drive is too small to have a second part: '
                                             'the second part starts 512 MB in.')
                        return
                    path, label, size = path + adfs.PART_SUFFIX, label + ', second part', size - adfs.PART2
                win.destroy()
                if chosen:
                    chosen(path, label, size)
                else:
                    self.open(path)
        ttk.Button(win, text='Choose', command=go).pack(pady=8)
        box.bind('<Double-Button-1>', lambda e: go())

    def open(self, path):
        if self.busy or not path:
            return
        try:
            disc = adfs.open_disc(path)
        except PermissionError:
            messagebox.showerror('ArcDrive', 'Windows refused access to that drive.\n\n'
                                 'Close ArcDrive and run it as administrator (ArcDrive.bat).')
            return
        except (adfs.ADFSError, OSError) as err:
            messagebox.showerror('ArcDrive', str(err))
            return
        self.close_disc()
        self.disc = disc
        self.path = path
        self.reload_tree()
        self.root.title('ArcDrive - %s%s' % (disc.name, ' (second part)' if adfs.split_part(path)[1] else ''))
        self.enable(True)
        self.show_target()
        self.show_space(' '.join(disc.warnings))

    def reload_tree(self):
        self.tree.delete(*self.tree.get_children())
        self.entries.clear()
        try:
            self.fill('', self.disc.root_dir())
        except adfs.ADFSError as err:
            messagebox.showerror('ArcDrive', str(err))

    def fill(self, parent, entries):
        for e in sorted(entries, key=lambda x: (not x.is_dir, x.name.lower())):
            if e.is_dir:
                kind, size = 'Directory', ''
            else:
                kind = FILETYPES.get(e.filetype, '&%03X' % e.filetype) if e.has_type else 'Load/exec'
                size = '{:,}'.format(e.length)
            when = e.modified.strftime('%d %b %Y %H:%M') if e.modified else ''
            item = self.tree.insert(parent, 'end', text=e.name,
                                    values=(kind, size, when, e.attr_text))
            self.entries[item] = e
            if e.is_dir:
                self.tree.insert(item, 'end', text='...')      # placeholder until opened

    def on_open(self, _event):
        if self.busy:
            return                 # the disc is in use; open the directory again afterwards
        item = self.tree.focus()
        kids = self.tree.get_children(item)
        if len(kids) == 1 and kids[0] not in self.entries:
            self.refresh(item)

    def refresh(self, item):
        """Read a directory again ('' = the root) and redraw its part of the tree."""
        for kid in self.tree.get_children(item):
            self.forget(kid)
            self.tree.delete(kid)
        try:
            if item:
                e = self.entries[item]
                self.fill(item, self.disc.read_dir(e.addr, e.path))
            else:
                self.fill('', self.disc.root_dir())
        except adfs.ADFSError as err:
            messagebox.showerror('ArcDrive', str(err))

    def forget(self, item):
        for kid in self.tree.get_children(item):
            self.forget(kid)
        self.entries.pop(item, None)

    # ---- copying out
    def selected(self):
        return [i for i in self.tree.selection() if i in self.entries]

    def copy_selected(self):
        chosen = [self.entries[i] for i in self.selected()]
        dirs = [e.path + '.' for e in chosen if e.is_dir]
        chosen = [e for e in chosen if not any(e.path.startswith(d) for d in dirs)]
        if not chosen:
            messagebox.showinfo('ArcDrive', 'Select one or more files or directories first.')
            return
        self.copy_out(chosen)

    def copy_all(self):
        self.copy_out(self.disc.root_dir())

    def copy_out(self, entries):
        dest = filedialog.askdirectory(title='Copy to which folder on the PC?')
        if not dest:
            return
        errors = []
        count = [0]

        def each(e):
            count[0] += 1
            if count[0] % 10 == 0:
                self.progress('Copying... %d files (%s)' % (count[0], e.path))

        def done(result):
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Copy stopped: %s' % result)
                return
            msg = 'Copied %d files, %.1f MB, to %s' % (result[0], result[1] / 2**20, dest)
            self.report(msg, errors)

        self.run(lambda: self.disc.extract(entries, dest, each, errors), done, 'Copying...')

    def report(self, msg, errors):
        self.show_space(msg.split('\n')[0])
        if errors:
            messagebox.showwarning('ArcDrive', '%s\n\n%d problems:\n%s' % (
                msg, len(errors), '\n'.join(errors[:15])))
        else:
            messagebox.showinfo('ArcDrive', msg)

    # ---- checking and backing up
    def check_disc(self):
        def done(result):
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Check stopped: %s' % result)
            elif result:
                messagebox.showwarning('ArcDrive', '%d problems found:\n%s' % (
                    len(result), '\n'.join(result[:20])))
            else:
                messagebox.showinfo('ArcDrive', 'No problems found: the map, its checksums and '
                                    'every directory are consistent.')
        self.run(self.disc.check, done, 'Checking the disc...')

    def backup(self):
        dest = filedialog.asksaveasfilename(
            title='Save a copy of the whole disc as', defaultextension='.img',
            initialfile='%s-%s.img' % (self.disc.name, time.strftime('%Y%m%d-%H%M')),
            filetypes=[('Disc image', '*.img')])
        if not dest:
            return

        def each(pos, total):
            if pos % (4 << 20) == 0 or pos == total:
                self.progress('Backing up... %d of %d MB' % (pos >> 20, total >> 20), pos / total)

        def done(result):
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Backup stopped: %s' % result)
            else:
                messagebox.showinfo('ArcDrive', 'Disc saved to %s' % dest)
        self.run(lambda: self.disc.backup(dest, each), done, 'Backing up...')

    # ---- changing the disc
    def get_writer(self):
        if self.writer:
            return self.writer
        folder = os.path.join(HERE, 'undo')
        undo_path = os.path.join(folder, '%s-%s.undo' % (
            ''.join(c for c in self.disc.name if c.isalnum()) or 'disc', time.strftime('%Y%m%d-%H%M%S')))
        if not messagebox.askokcancel(
                'ArcDrive', 'ArcDrive is about to change this disc.\n\n'
                'An undo file is kept while it works:\n%s\n\n'
                '"Undo all changes" puts the disc back as it is now. A full backup first '
                '("Back up disc...") is still a good idea.\n\nContinue?' % undo_path):
            return None
        try:
            os.makedirs(folder, exist_ok=True)
            number = adfswrite.drive_number(self.path)
            if number is not None and not self.unlock:
                self.unlock = adfswrite.lock_windows_volumes(number)
            self.writer = adfswrite.Writer(self.disc, undo_path)
        except PermissionError:
            messagebox.showerror('ArcDrive', 'Windows refused write access.\n\nRun ArcDrive as '
                                 'administrator, and for an image file check it is not read-only '
                                 'or open in another program.')
        except (adfs.ADFSError, OSError) as err:
            messagebox.showerror('ArcDrive', str(err))
        return self.writer

    def target(self):
        """(tree item, directory address, RISC OS path) that new things go into."""
        sel = self.selected()
        item = sel[0] if sel else ''
        if item and not self.entries[item].is_dir:
            item = self.tree.parent(item)
        if not item:
            return '', self.disc.root, '$'
        e = self.entries[item]
        return item, e.addr, '$.' + e.path

    def show_target(self):
        """Say where new things will go, so it is never a surprise."""
        if not self.disc:
            self.where.set('')
            return
        where = self.target()[2]
        hint = ('' if where == '$' else
                '   (click the empty space below the list, or press Esc, to choose the top level, $)')
        self.where.set('New files and directories go into:  %s%s' % (where, hint))

    def select_root(self):
        self.tree.selection_remove(self.tree.selection())
        self.show_target()

    def on_click(self, event):
        if not self.tree.identify_row(event.y):     # a click below the last row
            self.select_root()

    def fit_names(self, paths):
        """Check the RISC OS name each PC file or folder would get, and ask for
        another where it will not do. Returns ({path: replacement PC-style name
        or None}, {path: RISC OS name}, paths to add)."""
        given, names, keep = {}, {}, []
        for p in paths:
            is_dir = os.path.isdir(p)
            base = os.path.basename(p.rstrip('/\\'))
            typed = None
            while True:
                name = adfswrite.from_host_name(typed or base, is_dir)[0]
                try:
                    adfswrite.check_name(name)
                    break
                except adfs.ADFSError as err:
                    typed = simpledialog.askstring(
                        'ArcDrive', '%s\n\nRISC OS names on this disc are at most 10 characters, '
                        'with no spaces.\n\nName to give "%s" on the disc.\nTo set its RISC OS file '
                        'type too, end the name with a comma and the type, for example  SparkFS,ff8\n'
                        '(Cancel leaves this one out.)' % (err, base),
                        initialvalue=name.replace(' ', '_')[:10])
                    if typed is None:
                        break
                    typed = typed.strip() or None
                    if typed is None:
                        typed = ' '
            if typed is None and name is not None and not self._name_ok(name):
                continue
            given[p], names[p] = typed, name
            keep.append(p)
        return given, names, keep

    @staticmethod
    def _name_ok(name):
        try:
            adfswrite.check_name(name)
            return True
        except adfs.ADFSError:
            return False

    def add_files(self):
        item, addr, where = self.target()
        paths = filedialog.askopenfilenames(title='Add files to %s' % where)
        if paths:
            self.add_paths(item, addr, where, list(paths))

    def add_folder(self):
        item, addr, where = self.target()
        path = filedialog.askdirectory(title='Add a folder (and everything in it) to %s' % where)
        if path:
            self.add_paths(item, addr, where, [path])

    def add_paths(self, item, addr, where, paths):
        try:
            names = {e.name.lower() for e in (self.disc.read_dir(addr) if item else self.disc.root_dir())}
        except adfs.ADFSError as err:
            messagebox.showerror('ArcDrive', str(err))
            return
        # archives and floppy images: unpack each into a directory of its own?
        zips, floppies = adfswrite.find_expandable(paths)
        expand = False
        if zips or floppies:
            found = ' and '.join(x for x in (
                '%d zip archive%s' % (len(zips), '' if len(zips) == 1 else 's') if zips else '',
                '%d floppy image%s' % (len(floppies), '' if len(floppies) == 1 else 's') if floppies else '') if x)
            first = os.path.basename((zips + floppies)[0])
            answer = messagebox.askyesnocancel(
                'ArcDrive', 'There %s %s here (for example "%s").\n\nUnpack each into a directory '
                'of its own, named after it?\n\nYes = unpack them, No = copy them as they are.'
                % ('is' if len(zips) + len(floppies) == 1 else 'are', found, first))
            if answer is None:
                return
            expand = answer
        # names RISC OS cannot use: number them, or let the user type the top-level ones
        auto = True
        bad = adfswrite.long_names(paths)
        if bad:
            answer = messagebox.askyesnocancel(
                'ArcDrive', '%d name%s here will not do on a RISC OS disc (more than 10 characters, '
                'or characters it does not allow).\n\nShorten them automatically? Each becomes its '
                'first letter and a number (for example b_1), and a text file called %s, listing '
                'the original names, is put in %s.\n\nYes = shorten automatically, No = let me type '
                'the names of the ones I picked (names inside folders are still shortened).'
                % (bad, '' if bad == 1 else 's', adfswrite.LOG_NAME, where))
            if answer is None:
                return
            auto = answer
        if auto:
            given = {p: None for p in paths}
            fitted = {p: adfswrite.from_host_name(os.path.basename(p.rstrip('/\\')), os.path.isdir(p))[0]
                      for p in paths}
        else:
            given, fitted, paths = self.fit_names(paths)
        if not paths:
            return
        clash = [p for p in paths if fitted[p].lower() in names]
        replace = False
        if clash:
            answer = messagebox.askyesnocancel(
                'ArcDrive', '%d of these are already in %s (for example "%s").\n\n'
                'Replace files that are already there?\n\nYes = replace, No = keep the ones on '
                'the disc and add the rest.' % (len(clash), where, os.path.basename(clash[0])))
            if answer is None:
                return
            replace = answer
        writer = self.get_writer()
        if not writer:
            return
        errors = []
        count = [0]
        short = adfswrite.Names(writer, addr)

        def each(name):
            count[0] += 1
            self.progress('Adding... %d files (%s)' % (count[0], name))

        def work():
            files = total = 0
            for p in paths:
                f, b = writer.import_host(addr, p, replace, errors, each, name=given[p],
                                          names=short, expand=expand)
                files += f
                total += b
            short.save()
            return files, total

        def done(result):
            self.refresh(item)
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Stopped: %s' % result)
                return
            if not replace:
                kept = sum('is already on the disc' in e for e in errors)
                errors[:] = [e for e in errors if 'is already on the disc' not in e]
                if kept:
                    errors.append('(%d files already on the disc were left alone)' % kept)
            note = ''
            if short.count:
                note = '\n\n%d name%s shortened. The original names are listed in %s in %s.' % (
                    short.count, ' was' if short.count == 1 else 's were', adfswrite.LOG_NAME, where)
            self.report('Added %d files, %.1f MB, to %s%s' % (result[0], result[1] / 2**20, where, note),
                        errors)

        self.run(work, done, 'Adding...')

    def new_dir(self):
        item, addr, where = self.target()
        name = simpledialog.askstring('ArcDrive', 'Name of the new directory in %s\n'
                                      '(up to 10 characters):' % where, parent=self.root)
        if not name:
            return
        try:
            adfswrite.check_name(name)
        except adfs.ADFSError as err:
            messagebox.showerror('ArcDrive', str(err))
            return
        writer = self.get_writer()
        if not writer:
            return

        def done(result):
            self.refresh(item)
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', str(result))
        self.run(lambda: writer.make_dir(addr, name), done, 'Creating directory...')

    def delete(self):
        items = self.selected()
        chosen = [(i, self.entries[i]) for i in items]
        dirs = [e.path + '.' for _, e in chosen if e.is_dir]
        chosen = [(i, e) for i, e in chosen if not any(e.path.startswith(d) for d in dirs)]
        if not chosen:
            messagebox.showinfo('ArcDrive', 'Select what to delete first.')
            return
        names = ', '.join(e.name for _, e in chosen[:6]) + (' ...' if len(chosen) > 6 else '')
        ndirs = sum(e.is_dir for _, e in chosen)
        if not messagebox.askokcancel(
                'ArcDrive', 'Delete %d item%s from the disc?\n\n%s\n\n%s' % (
                    len(chosen), '' if len(chosen) == 1 else 's', names,
                    'Directories are deleted with everything in them.' if ndirs else ''),
                icon='warning'):
            return
        writer = self.get_writer()
        if not writer:
            return
        parents = {}
        for i, e in chosen:
            p = self.tree.parent(i)
            parents.setdefault(p, []).append(e.name)
        errors = []

        def work():
            n = 0
            for p, names_in in parents.items():
                addr = self.entries[p].addr if p else self.disc.root
                for name in names_in:
                    try:
                        writer.delete(addr, name)
                        n += 1
                    except adfs.ADFSError as err:
                        errors.append(str(err))
            return n

        def done(result):
            for p in parents:
                self.refresh(p)
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Stopped: %s' % result)
            elif errors:
                self.report('Deleted %d items' % result, errors)

        self.run(work, done, 'Deleting...')

    # ---- zip archives
    def open_zip(self, title):
        """Ask for a zip archive; returns its path, or None."""
        path = filedialog.askopenfilename(
            title=title, filetypes=[('Zip archives', '*.zip *.arc'), ('All files', '*.*')])
        if not path:
            return None
        try:
            typed = adfswrite.zip_has_types(path)
        except (OSError, ValueError, zipfile.BadZipFile) as err:
            messagebox.showerror('ArcDrive', 'Cannot read that archive: %s' % err)
            return None
        if not typed and not messagebox.askokcancel(
                'ArcDrive', 'This archive carries no RISC OS file types, so it was probably not '
                'made on RISC OS.\n\nFiles will get a type from a ",xxx" ending or their extension, '
                'or else Data. RISC OS programs copied this way usually will not run.\n\nGo on?',
                icon='warning'):
            return None
        return path

    def add_zip(self):
        item, addr, where = self.target()
        path = self.open_zip('Zip archive to unpack into %s' % where)
        if not path:
            return
        writer = self.get_writer()
        if not writer:
            return
        errors = []
        count = [0]

        def each(fname):
            count[0] += 1
            self.progress('Unpacking... %d files (%s)' % (count[0], fname))

        def done(result):
            self.refresh(item)
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Stopped: %s' % result)
                return
            note = ''
            if short.count:
                note = '\n\n%d name%s shortened. The original names are listed in %s in %s.' % (
                    short.count, ' was' if short.count == 1 else 's were', adfswrite.LOG_NAME, where)
            self.report('Unpacked %d files, %.1f MB, into %s%s' % (result[0], result[1] / 2**20, where, note),
                        errors)

        short = adfswrite.Names(writer, addr)

        def work():
            result = adfswrite.import_zip(writer, addr, path, '', False, errors, each, short)
            short.save()
            return result

        self.run(work, done, 'Unpacking...')

    # ---- floppy images
    def add_floppy(self):
        item, addr, where = self.target()
        path = filedialog.askopenfilename(
            title='Floppy image to copy onto the disc',
            filetypes=[('Floppy images', '*.adf *.adl *.img *.dsk'), ('All files', '*.*')])
        if not path:
            return
        try:
            floppy = adfs.open_disc(path)
            top = floppy.root_dir()
        except (adfs.ADFSError, OSError) as err:
            messagebox.showerror('ArcDrive', '%s\n\n%s' % (path, err))
            return
        stem = os.path.splitext(os.path.basename(path))[0]
        default = ''.join(c for c in stem if c not in adfswrite.BAD_NAME_CHARS and 32 < ord(c) < 127)[:10]
        name = simpledialog.askstring(
            'ArcDrive', 'Floppy "%s" has %d items at its top level.\n\n'
            'Copy it into a new directory in %s called\n(leave empty to copy straight into %s):'
            % (floppy.name, len(top), where, where), initialvalue=default, parent=self.root)
        if name is None:
            floppy.src.close()
            return
        name = name.strip()
        try:
            if name:
                adfswrite.check_name(name)
        except adfs.ADFSError as err:
            floppy.src.close()
            messagebox.showerror('ArcDrive', str(err))
            return
        writer = self.get_writer()
        if not writer:
            floppy.src.close()
            return
        errors = []
        count = [0]

        def each(fname):
            count[0] += 1
            self.progress('Copying from floppy image... %d files (%s)' % (count[0], fname))

        def work():
            dest = addr
            if name:
                try:
                    dest = writer.make_dir(addr, name)
                except adfswrite.Exists:
                    match = [e for e in self.disc.read_dir(addr) if e.name.lower() == name.lower()]
                    if not match or not match[0].is_dir:
                        raise
                    dest = match[0].addr
            return adfswrite.import_entries(writer, dest, floppy, top, False, errors, each)

        def done(result):
            floppy.src.close()
            self.refresh(item)
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Stopped: %s' % result)
                return
            self.report('Copied %d files, %.0f K, from the floppy image' % (result[0], result[1] / 1024),
                        errors)

        self.run(work, done, 'Copying from floppy image...')

    # ---- formatting
    def format_disc(self):
        if self.busy:
            return
        answer = messagebox.askyesnocancel(
            'ArcDrive', 'Format a disc: everything on it will be erased.\n\n'
            'Yes = a drive plugged into this PC\nNo = an image file (new or existing)')
        if answer is None:
            return
        if answer:
            self.pick_drive(self.format_target, 'Pick the drive to FORMAT. Everything on it will be erased.')
            return
        path = filedialog.asksaveasfilename(
            title='Image file to format (new or existing)', defaultextension='.img',
            confirmoverwrite=False, filetypes=[('Disc image', '*.img *.hdf')])
        if path:
            label = os.path.basename(path)
            size = os.path.getsize(path) if os.path.exists(path) else None
            if size:
                path = self.which_part(path, 'Format')
                if not path:
                    return
                if adfs.split_part(path)[1]:
                    label, size = label + ', second part', size - adfs.PART2
            self.format_target(path, label, size)

    def format_target(self, path, label, size):
        cyl = 16 * 63 * 512
        limit = adfswrite.MAX_DISC // cyl * cyl
        is_drive = adfswrite.drive_number(path) is not None
        real, base = adfs.split_part(path)
        name, spt, heads, default = ('HardDisc5' if base else 'HardDisc4'), 63, 16, None
        if self.disc and self.path == path:
            self.close_disc()
            self.tree.delete(*self.tree.get_children())
            self.entries.clear()
            self.enable(False)
        if size:
            try:
                old = adfs.open_disc(path)
                if old.kind == 'hard' and old.ss == 512:
                    name, spt, heads, default = old.name or name, old.spt, old.heads, old.disc_size
                old.src.close()
            except (adfs.ADFSError, OSError):
                pass
        cyl = spt * heads * 512
        if size is None:
            mb = simpledialog.askinteger('ArcDrive', 'Size of the new image file in MB (20 to 511):',
                                         initialvalue=500, minvalue=20, maxvalue=511, parent=self.root)
            if not mb:
                return
            size = mb * 2**20 // cyl * cyl
            default = size
        most = min(size, limit) // cyl * cyl
        if most < 20 * 2**20:
            messagebox.showerror('ArcDrive', 'That is too small to format (20 MB is the least).')
            return
        default = min(default or most, most)
        mb = simpledialog.askinteger(
            'ArcDrive', 'Size of the RISC OS disc in MB.\n\n%s holds %.0f MB; RISC OS 3.1 can use '
            'at most %d MB of a disc.%s' % (
                label, size / 2**20, limit // 2**20,
                '\nThe disc on it now is %d MB.' % (default // 2**20) if default != most else ''),
            initialvalue=default // 2**20, minvalue=20, maxvalue=most // 2**20, parent=self.root)
        if not mb:
            return
        nbytes = default if mb == default // 2**20 else mb * 2**20 // cyl * cyl
        name = simpledialog.askstring('ArcDrive', 'Name of the new disc (up to 10 characters):',
                                      initialvalue=name, parent=self.root)
        if not name:
            return
        try:
            adfswrite.check_disc_name(name)
        except adfs.ADFSError as err:
            messagebox.showerror('ArcDrive', str(err))
            return
        big = '\n\nThis drive is %.0f GB, large for an Archimedes disc. Check it is the right one.' \
            % (size / 1e9) if is_drive and size > 4e9 else ''
        typed = simpledialog.askstring(
            'ArcDrive', 'This erases everything on\n\n%s\n\nand cannot be undone.%s\n\n'
            'Type FORMAT to go ahead:' % (label, big), parent=self.root)
        if typed != 'FORMAT':
            return

        def work():
            release = None
            try:
                if is_drive:
                    release = adfswrite.lock_windows_volumes(adfswrite.drive_number(path))
                elif not os.path.exists(real) or os.path.getsize(real) < base + nbytes:
                    with open(real, 'ab') as f:
                        f.truncate(base + nbytes)
                src = adfs.Source(path)
                try:
                    src.open_for_write()
                    return adfswrite.format_source(
                        src, nbytes, name, spt=spt, heads=heads, drive=5 if base else 4,
                        progress=lambda done, total, what: self.progress(
                            'Formatting: %s...' % what, done / total))
                finally:
                    src.close()
            finally:
                if release:
                    release()

        def done(result):
            if isinstance(result, PermissionError):
                messagebox.showerror('ArcDrive', 'Windows refused write access. Run ArcDrive as '
                                     'administrator (ArcDrive.bat).')
                return
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Format failed: %s' % result)
                return
            self.open(path)
            if self.disc and messagebox.askyesno(
                    'ArcDrive', 'Formatted: "%s", %d MB.\n\nSet it up as a boot disc now?'
                    % (name, nbytes // 2**20)):
                self.boot_setup()

        self.run(work, done, 'Formatting...')

    # ---- boot disc
    def boot_setup(self):
        if not self.disc or self.busy:
            return
        if self.disc.kind != 'hard':
            messagebox.showinfo('ArcDrive', 'Boot disc setup is for hard discs.')
            return
        root_entries = self.disc.root_dir()
        has_boot = any(e.name.lower() == '!boot' for e in root_entries)
        replace_boot = False
        if has_boot:
            answer = messagebox.askyesnocancel(
                'ArcDrive', 'This disc already has a !Boot.\n\nYes = replace it with one from the PC\n'
                'No = keep it, and just set the other boot options')
            if answer is None:
                return
            replace_boot = answer
        folder = boot_zip = boot_prefix = None
        from_folder = True
        if replace_boot or not has_boot:
            from_folder = messagebox.askyesnocancel(
                'ArcDrive', 'Where is the !Boot to copy?\n\nYes = in a folder on the PC\n'
                'No = in a zip archive (for example a downloaded UniBoot)')
            if from_folder is None:
                return
        if not from_folder:
            boot_zip = self.open_zip('Zip archive holding !Boot')
            if not boot_zip:
                return
            boot_prefix = adfswrite.zip_find_dir(boot_zip, '!Boot')
            if boot_prefix is None:
                messagebox.showerror('ArcDrive', 'There is no !Boot directory in that archive.')
                return
        elif replace_boot or not has_boot:
            folder = filedialog.askdirectory(
                title='Pick the !Boot (UniBoot) folder on the PC: the one holding !Run, Choices, Resources...')
            if not folder:
                return
            inner = [n for n in os.listdir(folder) if n.lower() == '!boot' and os.path.isdir(os.path.join(folder, n))]
            if inner and not any(n.lower().startswith('!run') for n in os.listdir(folder)):
                folder = os.path.join(folder, inner[0])
            if not any(n.lower().startswith('!run') for n in os.listdir(folder)):
                if not messagebox.askokcancel(
                        'ArcDrive', 'That folder has no !Run file, so it does not look like a !Boot.\n\n'
                        'Use it anyway?', icon='warning'):
                    return
        name = simpledialog.askstring('ArcDrive', 'Disc name (up to 10 characters):',
                                      initialvalue=self.disc.name, parent=self.root)
        if not name:
            return
        try:
            adfswrite.check_disc_name(name)
        except adfs.ADFSError as err:
            messagebox.showerror('ArcDrive', str(err))
            return
        run_boot = messagebox.askyesno('ArcDrive', 'Run !Boot when the Archimedes starts up from this disc?')
        extras = []
        while messagebox.askyesno(
                'ArcDrive', 'Copy %s folder from the PC onto the disc as well?\n(for example !System, '
                'the IDE utilities or your programs)%s' % (
                    'another' if extras else 'a',
                    '\n\nChosen so far: ' + ', '.join(os.path.basename(x) for x in extras) if extras else '')):
            extra = filedialog.askdirectory(title='Folder to copy onto the disc')
            if extra:
                extras.append(extra)
        writer = self.get_writer()
        if not writer:
            return
        errors = []
        count = [0]

        def each(fname):
            count[0] += 1
            self.progress('Setting up the boot disc... %d files (%s)' % (count[0], fname))

        def work():
            files = 0
            root = self.disc.root
            if folder or boot_zip:
                if replace_boot:
                    writer.delete(root, '!Boot', force=True)
                boot = writer.make_dir(root, '!Boot')
            if folder:
                for child in sorted(os.listdir(folder)):
                    files += writer.import_host(boot, os.path.join(folder, child), True, errors, each)[0]
            if boot_zip:
                files += adfswrite.import_zip(writer, boot, boot_zip, boot_prefix, True, errors, each)[0]
            for extra in extras:
                files += writer.import_host(root, extra, True, errors, each)[0]
            adfswrite.set_disc_options(writer, name=name, boot_option=2 if run_boot else 0)
            return files, self.disc.check()

        def done(result):
            self.reload_tree()
            if isinstance(result, Exception):
                messagebox.showerror('ArcDrive', 'Stopped: %s' % result)
                return
            files, problems = result
            self.root.title('ArcDrive - %s' % self.disc.name)
            msg = 'Boot disc "%s" set up: %d files copied, !Boot %s at start-up. Disc check: %s.' % (
                name, files, 'runs' if run_boot else 'does not run',
                'no problems' if not problems else '%d problems' % len(problems))
            if run_boot:
                msg += ('\n\nIf the Archimedes does not already start from its IDE disc, set that '
                        'once at the * prompt:\n*Configure FileSystem IDEFS\n*Configure Boot\n'
                        '(the default IDE drive is set in !IDEForm, under Options).')
            self.report(msg, errors + problems)

        self.run(work, done, 'Setting up the boot disc...')

    def undo(self):
        if not self.writer or not messagebox.askokcancel(
                'ArcDrive', 'Put the disc back exactly as it was before the first change made '
                'in this session?'):
            return
        undo_path, path = self.writer.undo_path, self.path
        try:
            n = adfswrite.undo(self.disc.src, undo_path)
        except (adfs.ADFSError, OSError) as err:
            messagebox.showerror('ArcDrive', 'Undo failed: %s' % err)
            return
        unlock, self.unlock = self.unlock, None      # keep the drive locked over the reopen
        self.close_disc()
        self.open(path)
        self.unlock = unlock
        if not self.disc:
            self.enable(False)
            return
        messagebox.showinfo('ArcDrive', 'Disc restored (%d sectors put back).' % n)


def main():
    root = tk.Tk()
    App(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == '__main__':
    main()
