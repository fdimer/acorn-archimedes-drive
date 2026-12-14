import shutil, random, sys, adfs, adfswrite
B='/tmp/dim/DiscImageManager/Blank Images/Acorn ADFS/'
def ok(c,m):
    print(('PASS ' if c else 'FAIL ')+m)
    if not c: sys.exit(1)
rnd=random.Random(2)
# E and F floppies: write with the writer (test only), read back in a fresh open
for f in ('ADFS_E.adf','ADFS_F.adf'):
    shutil.copy(B+f,'/tmp/t/'+f)
    d=adfs.open_disc('/tmp/t/'+f); w=adfswrite.Writer(d,'/tmp/t/uf.bin',_allow_floppy=True)
    sub=w.make_dir(d.root,'Games'); blobs={}
    for i,n in enumerate((10,3000,70000,300000)):
        blobs['g%d'%i]=rnd.randbytes(n); w.add_file(sub,'g%d'%i,blobs['g%d'%i],*adfswrite.typed(0xFFB))
    w.add_file(d.root,'ReadMe',b'hello',*adfswrite.typed(0xFFF))
    d2=adfs.open_disc('/tmp/t/'+f)
    ok(d2.check()==[] and all(d2.read_file(e)==blobs[e.name] for e in d2.lookup('Games')[0]), f+': files written and read back, disc checks clean')
# L floppy (old map, interleaved .adl): hand-made entries, one file on side 1
shutil.copy(B+'ADFS_L.adl','/tmp/t/L.adl'); img=bytearray(open('/tmp/t/L.adl','rb').read())
def phys(sector):   # ADFS L logical sector -> offset in an interleaved image
    track,sec=divmod(sector,16); side,track=divmod(track,80); return (track*2+side)*4096+sec*256
def entry(name,load,exe,length,sector,flags=''):
    nb=bytearray(name.encode().ljust(10,b'\r'))
    for i,c in enumerate('RWLD'):
        if c in flags: nb[i]|=0x80
    return bytes(nb)+load.to_bytes(4,'little')+exe.to_bytes(4,'little')+length.to_bytes(4,'little')+sector.to_bytes(3,'little')+b'\0'
data1=rnd.randbytes(5000); data2=rnd.randbytes(9000)
img[0x205:0x205+52]=entry('HELLO',0xFFFFFB00,0,5000,7,'RW')+entry('SIDE1',0x1900,0x8023,9000,1300,'R')
for k in range(0,5000,256): img[phys(7+k//256):phys(7+k//256)+256]=data1[k:k+256].ljust(256,b'\0')
for k in range(0,9000,256): img[phys(1300+k//256):phys(1300+k//256)+256]=data2[k:k+256].ljust(256,b'\0')
open('/tmp/t/L.adl','wb').write(img)
d=adfs.open_disc('/tmp/t/L.adl'); es=d.root_dir()
ok([e.name for e in es]==['HELLO','SIDE1'] and d.read_file(es[0])==data1 and d.read_file(es[1])==data2, 'L floppy (.adl): entries, attributes and a file on side 1 read correctly')
ok(es[0].attr_text=='WR' and es[1].host_name()=='SIDE1,00001900-00008023', 'L floppy: access bits and load/exec naming')
# D floppy: hand-made new-format directory entry
shutil.copy(B+'ADFS_D.adf','/tmp/t/D.adf'); img=bytearray(open('/tmp/t/D.adf','rb').read())
e=b'Prog\r'.ljust(10,b'\0')+(0xFFFFFB00).to_bytes(4,'little')+bytes(4)+(5000).to_bytes(4,'little')+(0x40).to_bytes(3,'little')+b'\x03'
img[0x405:0x405+26]=e; img[0x4000:0x4000+5000]=data1; img[0x400+2047]=adfs.dir_check(img[0x400:0xC00])
open('/tmp/t/D.adf','wb').write(img)
d=adfs.open_disc('/tmp/t/D.adf'); es=d.root_dir()
ok(len(es)==1 and es[0].name=='Prog' and d.read_file(es[0])==data1 and es[0].filetype==0xFFB, 'D floppy: entry and file read correctly')
# copy a floppy onto the hard disc image
shutil.copy('/tmp/t/orig.img','/tmp/t/work.img')
hd=adfs.open_disc('/tmp/t/work.img'); w=adfswrite.Writer(hd,'/tmp/t/u5.bin')
fl=adfs.open_disc('/tmp/t/ADFS_F.adf'); t=w.make_dir(hd.root,'Floppy1'); errs=[]
n=adfswrite.import_entries(w,t,fl,fl.root_dir(),errors=errs)
got={e.path[len('Floppy1.'):]:hd.read_file(e) for e in hd.walk(hd.lookup('Floppy1')[0]) if not e.is_dir}
want={e.path:fl.read_file(e) for e in fl.walk() if not e.is_dir}
ok(errs==[] and n[0]==5 and got==want and hd.check()==[], 'floppy image copied onto the hard disc: 5 files identical, disc clean')
