# ArcDrive

Browse an Acorn Archimedes (RISC OS ADFS) hard disc on a Windows PC, copy
files off it and onto it, read floppy images, format a disc and set it up as
a boot disc, without an emulator.

## Running it

- **The real drive:** plug it in, cancel any Windows "Format" or "Initialize"
  prompt, then double-click `ArcDrive.bat`. It asks for administrator rights,
  which Windows requires for direct access to a drive. Click "Open drive..."
  and pick the Archimedes drive by its model and size.
- **An image file:** `python arcdrive.py`, then "Open image file...". No
  administrator rights needed.

Needs Python 3 with tkinter (included in the standard Windows Python).

## What the buttons do

| Button | What it does |
|---|---|
| Copy selected to PC / Copy whole disc to PC | Copies files off the disc. Never changes the disc. |
| Check disc | Checks the disc's map, its checksums and every directory. Never changes the disc. |
| Back up disc | Saves the whole RISC OS disc as an image file. |
| Add files / Add folder | Copies PC files into the selected directory (the top level if nothing is selected). A line under the buttons says where new things will go; click the empty space below the list, or press Esc, to choose the top level again. |
| New directory | Makes a directory in the selected directory. |
| Delete | Deletes the selected files and directories (directories with everything in them). |
| Add zip | Unpacks a zip archive into the selected directory, keeping RISC OS file types (see Zip archives). |
| Add floppy image | Copies the contents of a floppy image (.adf, .adl) into a new directory, or straight into the selected one. |
| Boot disc setup | Copies a !Boot (UniBoot) folder from the PC to `$.!Boot`, sets the disc name and whether !Boot runs at start-up, and copies any extra folders you pick. |
| Format a disc | Erases a drive or image file and makes a blank RISC OS disc on it. Offers boot disc setup afterwards. **Cannot be undone.** |
| Undo all changes | Puts the disc back exactly as it was before this session's first change (not a format). |

Before unplugging the drive, close ArcDrive.

## How files are named on the PC

The usual convention for RISC OS files on other systems (Arculator's HostFS
uses it too). It is applied when copying off the disc and understood when
copying onto it:

- `name,xxx`: a file of RISC OS type xxx (`,fff` text, `,ffb` BASIC, `,feb` Obey...).
- `name,llllllll-eeeeeeee`: an untyped file with load and execution addresses.
- `.` in a PC name is `/` on RISC OS (`notes.txt` becomes `notes/txt`).
- Characters Windows doesn't allow are written `%XX`.
- A PC file with no `,xxx` ending gets type Data (FFD), or a type from its
  extension for a few common ones (txt, zip, jpg, png, gif, pdf, csv, html).
- Dates carry over both ways.

## Limits when adding files

- **Names are at most 10 characters** (this disc format's limit). When
  something you add has a name that is too long, or has characters RISC OS
  does not allow, ArcDrive offers to shorten the names automatically (see
  Long names below) or to let you type a name for each thing you picked; when
  typing, end a name with a comma and a type (`SparkFS,ff8`) to set the RISC OS
  file type at the same time.
- **77 entries per directory.**
- **Small files are packed together**, as RISC OS does it: a file of up to
  61,440 bytes goes into spare room in the space its directory, or another
  small file in the same directory, already has. Larger files get space of
  their own (at least 32 KB on this disc). The packing matters for speed on
  the Archimedes, not only for room: a disc where every small file has its
  own space is valid but slow to open files on.
- Not allowed in names: space `$ & % @ \ ^ : . # * " |`.

## How it keeps the disc safe

- New file data is written into free space first, then the map (both copies),
  then the directory. A failure half way cannot damage existing files.
- Every map and directory sector is saved to an undo file (in the `undo`
  folder) before it is first overwritten. "Undo all changes" writes them back.
  Undo files from earlier sessions can be applied with
  `python -c "import adfs,adfswrite; adfswrite.undo(adfs.Source(r'DRIVE OR IMAGE'), r'FILE.undo')"`,
  but only if RISC OS has not written to the disc since.
- Every write is read back and compared, and the map and directory are read
  again from the disc and checked after each change.
- It refuses to write if the disc's two map copies differ or anything fails a
  checksum, and it refuses the Windows system drive.

## Command line (reading)

    python adfs.py info    SOURCE
    python adfs.py check   SOURCE
    python adfs.py ls      SOURCE [path]        e.g. programs.App2
    python adfs.py extract SOURCE DEST [path]

## Floppy images

"Open image file..." also opens floppy images, to browse them or copy files to
the PC, and "Add floppy image..." copies one onto the open hard disc. Floppy
images are never changed.

| Format | Typical file | Notes |
|---|---|---|
| E, F (800K, 1.6M) | .adf | The usual Archimedes formats. |
| D (800K) | .adf | Arthur and early RISC OS. |
| L (640K) | .adl, .adf | Sides stored track by track (.adl) or one after the other; ArcDrive tries both. |
| S, M (160K, 320K) | .adf, .adl | BBC Master and Electron ADFS. |

Not supported: E+ and F+ (long file names), DFS, and protected or non-ADFS discs.

## Zip archives

RISC OS software is usually distributed as zip archives made on RISC OS
(SparkFS, SparkPlug, Info-ZIP). Those keep each file's type inside the
archive. Unzipping one on Windows throws the types away, and the programs then
do not run. "Add zip..." reads the archive itself, so the types survive, and
"Boot disc setup..." can take its !Boot straight from a downloaded UniBoot zip.

A zip without RISC OS types (one made on a PC) can still be unpacked, after a
warning: files get their type from a `,xxx` ending or their extension, or
else Data.

## Formatting and boot discs

"Format a disc..." asks for the target (a drive or an image file), the size,
and a name, then makes you type FORMAT. It uses the same method as the Watford
IDEForm and Acorn HForm programs: 512-byte sectors, 63 sectors and 16 heads
(or the geometry of the RISC OS disc already there), an allocation unit of
512, 1024 or 2048 bytes by size, and at most 512 MB, the limit of RISC OS 3.1.
Normally there is one RISC OS disc per drive; the Watford interface has no
partitions of its own.

### A second disc on a card bigger than 512 MB

If the interface's ROM has been changed to present the rest of a large card as
another drive (`:5`), ArcDrive can make and use that second disc. It starts
exactly 512 MB (1,048,576 sectors) into the card. In "Open drive..." and when
formatting a drive, tick "Second part of the card"; for an image file bigger
than 512 MB, ArcDrive asks which part you mean. On the command line, add `::2`
to the path:

```
python adfs.py info \\.\PhysicalDrive2::2
python adfs.py check card.img::2
```

The two discs do not overlap: the first is at most 1040 cylinders, which ends
just before the 512 MB mark. Do not format the second disc on the Archimedes
with IDEForm, which would treat it as the whole card.

For the Watford Electronics IDE interface with IDEFS 2.10 there is a way to
make such a ROM in `watford/two_partitions.py`. It holds only the changes (160
bytes of new code and three changed instructions), not Watford's ROM: you dump
your own ROM (a 27C256, 32 KB) and it writes the changed image for you to burn.

```
python watford/two_partitions.py my_rom_dump.bin
python watford/two_partitions.py my_rom_dump.bin --64k     (for a 27C512 in the same socket)
```

It refuses any dump that is not exactly the ROM it was written for. With the
new ROM fitted, set the card's real shape for drive 4 in IDEForm's drive
set-up (a 1 GB card here is 2030 cylinders, 16 heads, 63 sectors), or `:5`
gives "Bad drive"; `*IDEDrives` should then show two drives. The first disc is
not changed. Tested on one A3000 (RISC OS 3.10) with a 1 GB CompactFlash card:
both drives read and write, and `*CheckMap` reports both maps good. Keep the
original ROM chip. No ROM image is part of this project, and the image the
script writes contains Watford's code, so it is for your own machine only.

For a boot disc, keep a copy of a working !Boot on the PC first: open the old
disc, select `!Boot` (or a UniBoot folder), and "Copy selected to PC...". Then
"Boot disc setup..." copies it to the new disc. If the Archimedes does not
already start from its IDE disc, set that once on the machine:
`*Configure FileSystem IDEFS` and `*Configure Boot`.

## What it supports

Hard discs: FileCore "new map" discs with 10-character names (E format), which
is what RISC OS 3 hard discs use, read and write. Floppy images as above, read
only. Not yet: long-filename (E+/F+) discs and old-map hard discs.

## Long names

RISC OS on these discs allows 10 characters in a name. Cutting PC names to 10
characters would make different files collide (`chapter one draft.txt` and
`chapter one final.txt` would both be `chapter/on`), so ArcDrive does not cut
them. A name that will not do becomes its first letter, an underscore and a
number: `b_1`, `b_2` and so on, numbered separately in each directory and
never reusing a name already there. The file type is kept (from the `,xxx`
ending or the extension). Names that already fit are left as they are.

The original names are not lost: a text file called `LongNames` is written in
the directory you added the files to, with one line for each shortened name:
its path below that directory, a tab, and the original PC name. Adding the
same files again reads that list first, so each keeps the short name it had.
This applies to "Add files", "Add folder" and "Add zip" (for the names inside
the archive).

## Archives and floppy images inside a folder

When the files or folders you add include zip archives or floppy images
(`.adf`, `.adl`, `.img`, `.dsk` that hold a disc ArcDrive can read), ArcDrive
says how many it found and offers to unpack each into a directory of its own,
named after the file (`Games.zip` becomes a directory `Games`, in the place
the zip had in the folder). RISC OS file types inside a zip are kept. Answer
No to copy them as ordinary files instead.

## Status

Tested on a copy of the IDE4 disc (A3000, Watford IDE interface) and on the
real card:

- **On the real machine:** a file and a directory added by ArcDrive straight
  onto the card opened on the A3000, and `*CheckMap` reported the map good.
- `test_write.py`: every map zone decodes and re-encodes to the same bytes;
  the directory checksum rule matches all 180 directories; files from 0 bytes
  to 20 MB added, read back, replaced and deleted, after which the map was
  byte-identical to the original; all 878 files copied back onto the disc and
  compared; disc filled to "Disc full" and still consistent; undo restores the
  original map and root directory.
- **Format:** a disc formatted by ArcDrive at the IDE4 disc's size has a boot
  block byte-identical to the one Watford's IDEForm wrote, the same map
  parameters, and a map that differs from the emptied real disc only in the
  check bytes that change with use.
- `test_floppy.py`: E and F images written and read back; L (including a file
  on side 1 of an .adl) and D images read from hand-made directory entries; a
  floppy image copied onto the hard disc and compared.
- `test_gui.py`: the window's logic (format, boot setup, floppy copy, add,
  delete, copy out, check, undo) run with stand-in dialogs.
  It also builds a typed zip of the disc's own !Boot and checks that boot
  setup from the zip gives the same files, types and contents as from a folder.
- `test_names.py`: names that collide when cut become `b_1` and `b_2`; types
  are kept; the `LongNames` list is complete; adding the same folder twice
  gives the same names; a zip and a floppy image inside a folder are unpacked
  into their own directories.
- `test_parts.py`: the second disc on a large card (formatting, adding and
  reading files, the first disc left untouched).
- **A disc formatted by ArcDrive, on the real machine:** the second part of a
  1 GB card, formatted and filled by ArcDrive, was read on the A3000 as drive
  `:5`; files opened and `*CheckMap` reported the map good.

Not yet tested:

- **A first disc (drive `:4`) formatted by ArcDrive, on the real Archimedes.**
  Only a second part has been tried there. Format an image or a spare card
  first, and run `*CheckMap` on the machine, before formatting a card you
  care about.
- **Automatic short names and unpacking, on the real machine** and with real
  downloaded archives.
- **Real floppy images with files on them.** The floppy tests use blank
  images filled in by ArcDrive itself or by hand, so real S/M/L/D images are
  the least proven.
- **A real RISC OS zip.** The typed zip in the tests is made by the test
  itself, following the published layout of the RISC OS extra field.
- The new dialogs on screen in Windows (their logic is tested, their looks
  are not).

## Licence

MIT, see [LICENSE](LICENSE). Built with Claude.
