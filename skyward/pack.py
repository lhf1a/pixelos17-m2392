#!/usr/bin/env python3
"""Build a host-only Skyward m2392 development ZIP; no device or root access."""
from pathlib import Path
from radio import netmgr_link, netmgr_address, product_overlay
from haptics import haptics
from back_feedback import patch_back_feedback
from omx32 import provision
from flyme_camera import bundle_camera
from cold_boot import cold_boot
from adapt import adapt, identity, graphics_media, wifi_xj_service, k618_health_paths, silence_recurring_errors
import hashlib, os, shutil, struct, subprocess as sp, tempfile, zipfile, sys
P=Path(__file__).resolve().parents[1]; W=P.parent; O=P/'out'; O.mkdir(exist_ok=True)
NAME='PixelOS_aston-17.0-20261109-2000.zip'
SHA='84b3db2c2031e1c12ec2830e55006c21d9cbd1dede4851513b67088b1b19524f'
PARTS='system system_ext product vendor odm vendor_dlkm system_dlkm'.split()
PRIVATE_PIXEL_DATA = os.environ.get('M2392_PRIVATE_PIXEL_DATA', '0')
if PRIVATE_PIXEL_DATA not in ('0', '1'):
 raise ValueError('M2392_PRIVATE_PIXEL_DATA must be 0 or 1')
PRIVATE_PIXEL_DATA = PRIVATE_PIXEL_DATA == '1'
def run(*a,**kw): return sp.run(list(map(str,a)),check=True,**kw)
def digest(f):
 with f.open('rb') as fp:return hashlib.file_digest(fp,'sha256').hexdigest()
def require(ok,why):
 if not ok:raise ValueError(why)
def kind(f):
 with f.open('rb') as fp:
  fp.seek(1024);b=fp.read(60)
 if b[:4]==bytes.fromhex('e2e1f5e0'):return 'erofs'
 if b[56:58]==bytes.fromhex('53ef'):return 'ext4'
 raise ValueError(str(f)+' unsupported filesystem')
def dbg(image,request):
 r=run('debugfs','-R',request,image,capture_output=True);return r.stdout
def patch_vendor(img,images,stage):
 path='/etc/fstab.qcom'; old=dbg(img,'cat '+path); require(len(old)>4096,'missing vendor fstab')
 stock=(W/'flyme12.5.1/fs/vendor/etc/fstab.qcom').read_text().splitlines()
 def data(lines):return next(l.split() for l in lines if len(l.split())==5 and l.split()[1]=='/data')
 require(data(stock)==data(old.decode().splitlines()),'shared userdata crypto/mount settings differ from Flyme')
 lines=[]; seen=set()
 for l in old.decode().splitlines():
  if not l.strip() or l.lstrip().startswith('#'):continue
  a=l.split();require(len(a)==5,'unexpected fstab row')
  if a[0] in PARTS:
   n=a[0]
   if n in seen:continue
   seen.add(n);a=[f'/dev/block/loop{8+PARTS.index(n)}','/'+n,kind(images[n]),'ro','wait,first_stage_mount']
  elif a[2]=='emmc' and a[1] in ['/boot','/init_boot','/vendor_boot','/dtbo','/recovery']:continue
  elif a[1] in ['/data','/metadata']:
   flags=[x for x in a[4].split(',') if x not in ('formattable','resize')]
   if a[1]=='/data' and PRIVATE_PIXEL_DATA:
    key='keydirectory=/metadata/vold/metadata_encryption'
    require(a[0].endswith('/by-name/userdata') and flags.count(key)==1,'unexpected PixelOS userdata source')
    a[0]='/dev/block/mapper/userdata_gsi'
    flags[flags.index(key)]=key+'/dsu/pixelos'
   a[4]=','.join(flags)
  lines.append(' '.join(a))
 require(seen==set(PARTS),'incomplete mount set')
 new=('\n'.join(lines)+'\n').encode();require(len(new)<=len(old),'fstab too big')
 # Update the data blocks of this private ext4 copy; preserve inode, label, permissions.
 padded=new+b' '*(len(old)-len(new));stats=dbg(img,'stats').decode()
 bs=int(next(l.split(':')[1] for l in stats.splitlines() if l.startswith('Block size:')))
 with img.open('r+b') as f:
  for i in range(0,len(old),bs):
   block=int(dbg(img,f'bmap {path} {i//bs}').strip());require(block>0,'unmapped fstab')
   f.seek(block*bs);require(f.read(min(bs,len(old)-i))==old[i:i+bs],'offset mismatch')
   f.seek(block*bs);f.write(padded[i:i+bs])
 require(dbg(img,'cat '+path)==padded,'vendor readback mismatch')
 for dest in [stage/'fstab.qcom',stage/'first_stage_ramdisk/fstab.qcom']:
  dest.parent.mkdir(exist_ok=True);dest.write_bytes(new)
def build():
 os.chdir(P); run('sha256sum','--quiet','-c','inputs.sha256')
 donor=P/'inputs/donor'/NAME;require(digest(donor)==SHA,'wrong donor SHA-256')
 tmp=Path(tempfile.mkdtemp(prefix='pixel17-',dir=O));print('build directory:',tmp,flush=True)
 root=tmp/'root';images=root/'images';stage=root/'blueprint'
 for sub in (images,stage,root/'dev',root/'sys',root/'proc',root/'stage'):sub.mkdir(parents=True,exist_ok=True)
 with zipfile.ZipFile(donor) as z:
  meta=z.read('META-INF/com/android/metadata');require(b'post-sdk-level=37' in meta and b'OP5D35L1' in meta,'unexpected OTA')
  with z.open('payload.bin') as src,(tmp/'payload.bin').open('wb') as dst:shutil.copyfileobj(src,dst,8<<20)
 run(W/'tools/bin/payload-dumper-go','-q','-c',4,'-p','system,system_ext,product,init_boot','-o',tmp/'donor',tmp/'payload.bin');(tmp/'payload.bin').unlink()
 for n in PARTS:
  dst=images/(n+'.img')
  if n in PARTS[:3]:(tmp/'donor'/dst.name).rename(dst)
  elif n=='vendor':shutil.copyfile(P/'inputs/evox/vendor_a.img',dst)
  else:os.link(P/('inputs/evox/odm_a.img' if n=='odm' else 'inputs/kernel/'+dst.name),dst)
 donor_init=tmp/'donor/init_boot.img';require(digest(donor_init)=='6394c14420c1edb2f5e5a86977eb2e22891adee5102341841296422dc70187d2','init_boot mismatch')
 run(sys.executable,W/'tools/bin/unpack_bootimg.py','--boot_img',donor_init,'--out',tmp/'ram')
 ram=tmp/'ram/ramdisk'; raw=tmp/'stage.cpio'
 with raw.open('wb') as out:
  with ram.open('rb') as src:sig=src.read(4)
  run('gzip' if sig[:2]==b'\x1f\x8b' else 'lz4','-dc',ram,stdout=out)
 with raw.open('rb') as src: run('cpio','-idmu','--no-absolute-filenames','--nonmatching','dev/*','first_stage_ramdisk/dev/*',cwd=stage,stdin=src)
 finish(tmp,root,images,stage)
def finish(tmp,root,images,stage):
 require((stage/'init').is_file() and os.access(stage/'init',os.X_OK),'missing Android first stage init')
 (stage/'force_debuggable').touch();shutil.copyfile(W/'hyperos4_port/fixes/adb_debug.prop',stage/'adb_debug.prop')
 srcs={n:images/(n+'.img') for n in PARTS};patch_vendor(srcs['vendor'],srcs,stage);adapt(srcs);identity(srcs);graphics_media(srcs);wifi_xj_service(srcs);k618_health_paths(srcs);silence_recurring_errors(srcs)
 netmgr_link(srcs['vendor']);netmgr_address(srcs['vendor'])
 cold_boot(tmp/'cold_boot',srcs['system'],srcs['vendor'])
 for rro_kind, ov_name in [('ims-rro', 'm2392-mmtel.apk'), ('ims-audio-rro', 'm2392-ims-audio.apk')]:
  apk=tmp/ov_name
  run(P/'skyward/build_rro.sh',rro_kind,apk);product_overlay(srcs['product'],apk,'/overlay/'+ov_name)
 haptics(tmp/'haptics',srcs['vendor'],W)
 patch_back_feedback(srcs['vendor'])
 provision(tmp/"omx32",srcs["system"],P/"inputs/evox/vendor_a.img",W/"evox/super.img")
 bundle_camera(tmp/'flyme-camera',srcs['system'],W/'flyme12.5.1/fs/system/system')
 run('aarch64-linux-gnu-gcc','-static','-Os','-Wall','-Wextra','-Werror','-s',P/'skyward/entry.c','-o',root/'pixel-init')
 layout=run('qemu-aarch64',root/'pixel-init','--layout',capture_output=True,text=True).stdout.splitlines()
 require(layout==[f'{n} loop{i+8}' for i,n in enumerate(PARTS)],'launcher/fstab mismatch')
 package(tmp,root)
def package(tmp,root):
 disk=tmp/'rootfs.img';run('mkfs.erofs','--quiet','--all-root','-zlz4',disk,root)
 run('fsck.erofs',disk)
 manifest=tmp/'system.toml';manifest.write_text('id = "pixelos17-m2392"\nname = "PixelOS 17 m2392 DEV"\nversion = "aston-20261109-k618.33-dev10"\nfilesystem = "erofs"\ninit = "/pixel-init"\n')
 if PRIVATE_PIXEL_DATA:
  manifest.write_text(manifest.read_text().replace('k618.33-dev10"', 'k618.33-dev10p"'))
 label='private-data' if PRIVATE_PIXEL_DATA else 'shared-data'
 target=O/f'PixelOS17-m2392-k618.33-Skyward-{label}-dev10.zip'
 ztmp=tmp/'package.zip'
 with zipfile.ZipFile(ztmp,'w',allowZip64=True) as z:
  for f in [manifest,P/'inputs/kernel/boot.img',disk]:z.write(f,f.name)
 with zipfile.ZipFile(ztmp) as z:
  require(z.testzip() is None,'ZIP CRC');require(z.read('boot.img')==(P/'inputs/kernel/boot.img').read_bytes(),'boot changed')
 ztmp.replace(target);side=Path(str(target)+'.sha256');side.write_text(digest(target)+'  '+target.name+'\n');print(target,side.read_text(),flush=True)
if __name__=='__main__':build()
