"""Supply the ARM32 platform ELF interpreter and libraries for m2392's OMX HAL.
Do not advertise a 32-bit Android app ABI or replace the vendor service."""
from pathlib import Path
import hashlib, re, struct, subprocess as sp
def provision(work, dest, vendor, superimg):
 work.mkdir()
 # Extract the ext4 system_a fixture from the existing, same-device EvoX super.
 evo=work/'evox-system.img'
 with superimg.open('rb') as f:
  f.seek(12288);h=f.read(256);tables=f.read(struct.unpack_from('<I',h,44)[0])
  assert h[:4]==b'0PLA' and hashlib.sha256(tables).digest()==h[48:80]
  off,cnt,stride=struct.unpack_from('<III',h,80);ext,_,esz=struct.unpack_from('<III',h,92)
  entries=[struct.unpack_from('<36s4I',tables,off+i*stride) for i in range(cnt)]
  n,_,j,k,_=next(e for e in entries if e[0].rstrip(b'\0')==b'system_a')
  sectors,ty,lba,dev=struct.unpack_from('<QIQI',tables,ext+j*esz)
  assert (k,ty,dev)==(1,0,0);f.seek(lba*512);left=sectors*512
  with evo.open('wb') as o:
   while left:
    b=f.read(min(8<<20,left));assert b;o.write(b);left-=len(b)
 def dbg(img,query,write=False):
  return sp.run(['debugfs',*(['-w'] if write else []),'-R',query,img],check=True,capture_output=True).stdout
 def extract(img,path,out):
  out.unlink(missing_ok=True);dbg(img,f'dump {path} {out}')
  return out.exists() and out.read_bytes()[:5]==b'\x7fELF\x01'
 def needed(path):
  return re.findall(r'Shared library: \[(.*?)\]',sp.check_output(['readelf','-d',path],text=True))
 svc=work/'omx';assert extract(vendor,'/bin/hw/android.hardware.media.omx@1.0-service',svc)
 linker=work/'linker';assert extract(evo,'/system/bin/bootstrap/linker',linker)
 todo=[(n,False) for n in needed(svc)];seen=set(); files={'/system/bin/linker':linker}
 while todo:
  n,platform=todo.pop()
  if (n,platform) in seen:continue
  seen.add((n,platform))
  assert re.fullmatch(r'[A-Za-z0-9_.+@-]+',n)
  options=[] if platform else [(vendor,'/lib',False)]
  for img,base,isplat in options+[(evo,'/system/lib/bootstrap',True),(evo,'/system/lib',True)]:
   local=work/(('plat-' if isplat else 'vnd-')+n)
   if extract(img,base+'/'+n,local):
    if isplat:files['/system/lib/'+n]=local
    todo.extend((dep,isplat) for dep in needed(local));break
  else:raise ValueError('missing ELF32 dependency '+n)
 with dest.open('r+b') as fp:fp.truncate(dest.stat().st_size+(32<<20))
 sp.run(['resize2fs',dest],check=True,capture_output=True)
 for path,local in files.items():
  assert not dbg(dest,'stat '+path).strip(), 'refusing to overwrite '+path
  dbg(dest,f'write {local} {path}',True)
  label='system_linker_exec' if path.endswith('/linker') else 'system_lib_file'
  dbg(dest,f'sif {path} mode '+('0100755' if path.endswith('/linker') else '0100644'),True)
  val=work/'label';val.write_bytes(f'u:object_r:{label}:s0\0'.encode())
  dbg(dest,f'ea_set -f {val} {path} security.selinux',True)
  assert label.encode() in dbg(dest,'ea_list '+path)
  assert dbg(dest,'cat '+path)==local.read_bytes(),path
 (work/'files.txt').write_text('\n'.join(sorted(files))+'\n')
 sp.run(['e2fsck','-fn',dest],check=True,stdout=sp.DEVNULL)
 print('verified ARM32 platform files:',len(files),flush=True)
