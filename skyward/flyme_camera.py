"""Bundle the original-signed Flyme camera and its OEM JNI in its own system app directory."""
from pathlib import Path
import subprocess as sp, zipfile, hashlib
def bundle_camera(work,img,flyme):
 work.mkdir()
 apk=flyme/'app/XjCamera/XjCamera.apk'
 dest='/system/app/XjCamera'
 files={dest+'/XjCamera.apk':apk}
 with zipfile.ZipFile(apk) as z:
  for entry in z.namelist():
   if entry.startswith('lib/arm64-v8a/') and entry.endswith('.so'):
    name=Path(entry).name;assert entry=='lib/arm64-v8a/'+name
    f=work/name;f.write_bytes(z.read(entry));files[dest+'/lib/arm64/'+name]=f
 for n in ('libjni_offlinepostproc.so','vendor.qti.hardware.camera.postproc-V1-ndk.so','vendor.qti.hardware.camera.offlinecamera-V1-ndk.so','vendor.qti.hardware.camera.offlinecamera-V2-ndk.so','android.hardware.camera.device-V2-ndk.so','android.hardware.camera.metadata-V2-ndk.so','android.hardware.camera.common-V1-ndk.so'):
  files[dest+'/lib/arm64/'+n]=flyme/'lib64'/n
 def dbg(command,write=False):
  return sp.run(['debugfs',*(['-w'] if write else []),'-R',command,img],check=True,capture_output=True).stdout
 assert not dbg('stat '+dest).strip()
 with img.open('r+b') as f:f.truncate(img.stat().st_size+sum(x.stat().st_size for x in files.values())+(16<<20))
 sp.run(['resize2fs',img],check=True,capture_output=True)
 label=work/'label';label.write_bytes(b'u:object_r:system_file:s0\0')
 def attrs(path,mode):
  dbg('sif '+path+' mode '+mode,True);dbg(f'ea_set -f {label} {path} security.selinux',True)
  assert b'system_file' in dbg('ea_list '+path)
 for path in (dest,dest+'/lib',dest+'/lib/arm64'):
  dbg('mkdir '+path,True);attrs(path,'040755')
 for path,src in files.items():
  dbg(f'write {src} {path}',True);attrs(path,'0100644');assert hashlib.sha256(dbg('cat '+path)).digest()==hashlib.sha256(src.read_bytes()).digest()
 sp.run(['e2fsck','-fn',img],check=True,stdout=sp.DEVNULL)
 print('camera app files verified:',len(files),flush=True)
