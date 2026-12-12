#!/usr/bin/env python3
"""Build a single-system m2392 PixelOS card-flash ZIP (Skyward/OrangeFox); host-only.

PixelOS becomes the only system: real partitions are flashed directly and /data is
the full physical userdata. The k618 vendor_boot ramdisk's
/first_stage_ramdisk/fstab.qcom only lists erofs for system_ext/product/vendor/odm,
so it is repacked with the untouched EvoX /etc/fstab.qcom (dual erofs+ext4 entries
for all seven logical partitions plus physical f2fs userdata with inlinecrypt/FBE,
formattable and resize).
The donor init_boot ramdisk only gains /force_debuggable and /adb_debug.prop so
early ADB and adb root stay available (AGENTS.md requirement).
"""
from pathlib import Path
from adapt import adapt, identity, strip_esim, graphics_media, wifi_xj_service, k618_health_paths, early_adb_root, silence_recurring_errors, replace, rewrite_prop_text, MEIZU_FP
from radio import netmgr_link, netmgr_address, default_network, qcril_sms_fix, uwb_and_wifi_cfg_sepolicy, flyme_network_align, product_overlay, product_file, product_apk_dir
from haptics import haptics
from back_feedback import patch_back_feedback
from bt_audio import bluetooth_audio
from dt2w import patch_power_dt2w
from dolby import bundle_dolby
from omx32 import provision
from flyme_camera import bundle_camera
from flyme_wallet import bundle_wallet
from ksu_bundle import bundle_ksu
import hashlib, os, re, shutil, struct, subprocess as sp, sys, tempfile, threading, zipfile

P=Path(__file__).resolve().parents[1]; W=P.parent; O=P/'out'; O.mkdir(exist_ok=True)
NAME='PixelOS_aston-17.0-20261109-2000.zip'
SHA='84b3db2c2031e1c12ec2830e55006c21d9cbd1dede4851513b67088b1b19524f'
INIT_BOOT_SHA='6394c14420c1edb2f5e5a86977eb2e22891adee5102341841296422dc70187d2'
PARTS='system system_ext product vendor odm vendor_dlkm system_dlkm'.split()
# Shrink ext4 partitions cleanly; vendor needs `tune2fs -O ^resize_inode` before
# resize2fs -M so its reserved GDT blocks (inode 7, ~975 MB) are reclaimed cleanly.
EXT4_SHRINK=('system','system_ext','product','vendor')
OS_VERSION='17.0.0'; OS_PATCH_LEVEL='2026-11'
INIT_BOOT_PARTITION_SIZE=8388608
VENDOR_BOOT_PARTITION_SIZE=100663296
ZIP_NAME=os.environ.get('M2392_ZIP_NAME','PixelOS17-m2392-k618.33-Single-20261210.zip')
BUILD_LABEL='Linux 6.18.33 + PixelOS 17 (single system, full-device data)'
LPMAKE=W/'ref/build_local_hyperos/tools/binary/lpmake'
FLASHTOOLS_ZIP=W/'ref/build_local_hyperos/tools/flashscript/flashtools.zip'

def run(*a,**kw): return sp.run(list(map(str,a)),check=True,**kw)
def digest(f):
 with f.open('rb') as fp:return hashlib.file_digest(fp,'sha256').hexdigest()
def require(ok,why):
 if not ok:raise ValueError(why)
def dbg(image,request):
 return run('debugfs','-R',request,image,capture_output=True).stdout
def kind(f):
 with f.open('rb') as fp:
  fp.seek(1024);b=fp.read(60)
 if b[:4]==bytes.fromhex('e2e1f5e0'):return 'erofs'
 if b[56:58]==bytes.fromhex('53ef'):return 'ext4'
 raise ValueError(str(f)+' unsupported filesystem')

def device_conf():
 conf={}
 for line in (W/'hyperos4_port/devices/meizu20Inf/device.conf').read_text().splitlines():
  line=line.strip()
  if line and not line.startswith('#') and '=' in line:
   k,v=line.split('=',1);conf[k.strip()]=v.strip()
 return int(conf['super_size']),conf['super_group_name'],int(conf['super_group_size'])

def check_vendor_data_fstab(img):
 """The untouched EvoX fstab must keep the full-device physical userdata recipe."""
 text=dbg(img,'cat /etc/fstab.qcom').decode()
 rows=[l.split() for l in text.splitlines() if len(l.split())==5]
 data=next((r for r in rows if r[1]=='/data'),None)
 require(data is not None and data[0].endswith('/by-name/userdata') and data[2]=='f2fs','unexpected /data source')
 require(all(x in data[3]+','+data[4] for x in ('inlinecrypt','wrappedkey_v0','formattable','resize')),'missing /data crypto/resize flags')
 logical={r[0] for r in rows if 'logical' in r[4] and 'first_stage_mount' in r[4]}
 require(set(PARTS)<=logical,'vendor fstab lacks first-stage logical partitions')

def ext4_fs_size(img):
 hdr=run('dumpe2fs','-h',img,capture_output=True,text=True).stdout
 bc=int(re.search(r'Block count:\s+(\d+)',hdr).group(1))
 bs=int(re.search(r'Block size:\s+(\d+)',hdr).group(1))
 return bc*bs

def shrink_ext4(img):
 """Minimize an ext4 image in place; lpmake partition size equals the file size."""
 before=img.stat().st_size
 hdr=run('dumpe2fs','-h',img,capture_output=True,text=True).stdout
 if 'resize_inode' in hdr:
  run('tune2fs','-O','^resize_inode',img,stdout=sp.DEVNULL)
 sp.run(['e2fsck','-fy',str(img)],stdout=sp.DEVNULL,check=False)
 run('resize2fs','-M',img,stdout=sp.DEVNULL)
 new=ext4_fs_size(img)
 require(new<=before,'shrink grew the image')
 with img.open('r+b') as f:f.truncate(new)
 run('e2fsck','-fn',img,stdout=sp.DEVNULL)
 print(f'shrunk {img.name}: {before} -> {new}',flush=True)

def build_init_boot(tmp,donor_init,out_img):
 require(digest(donor_init)==INIT_BOOT_SHA,'init_boot mismatch')
 run(sys.executable,W/'tools/bin/unpack_bootimg.py','--boot_img',donor_init,'--out',tmp/'ram')
 ram=tmp/'ram/ramdisk'
 with ram.open('rb') as f:sig=f.read(2)
 comp='gzip' if sig==b'\x1f\x8b' else 'lz4'
 stage=tmp/'ib_fs';stage.mkdir()
 with (tmp/'ib.cpio').open('wb') as out:run(comp,'-dc',ram,stdout=out)
 with (tmp/'ib.cpio').open('rb') as src:
  run('cpio','-idmu','--no-absolute-filenames','--nonmatching','dev/*','first_stage_ramdisk/dev/*',cwd=stage,stdin=src)
 require((stage/'init').is_file() and os.access(stage/'init',os.X_OK),'missing first stage init')
 fd=os.open(stage/'force_debuggable',os.O_CREAT|os.O_WRONLY,0o644);os.close(fd)
 shutil.copyfile(W/'hyperos4_port/fixes/adb_debug.prop',stage/'adb_debug.prop')
 os.chmod(stage/'adb_debug.prop',0o644)
 rbp=stage/'system/etc/ramdisk/build.prop'
 if rbp.is_file():
  rbp.write_bytes(rewrite_prop_text(rbp.read_text(encoding='utf-8'),{
   'ro.product.bootimage.brand':'meizu',
   'ro.product.bootimage.device':'meizu20Inf',
   'ro.product.bootimage.manufacturer':'meizu',
   'ro.product.bootimage.model':'MEIZU 20 Inf',
   'ro.product.bootimage.name':'meizu_20Inf_CN',
   'ro.bootimage.build.fingerprint':MEIZU_FP,
  }))
  os.chmod(rbp,0o644)
 names=sorted(str(p.relative_to(stage)) for p in stage.rglob('*'))
 require({'init','force_debuggable','adb_debug.prop'}<=set(names),'ramdisk layout broken')
 (tmp/'names.txt').write_text('\n'.join(names)+'\n')
 with (tmp/'ib_new.cpio').open('wb') as out,(tmp/'names.txt').open('rb') as lst:
  run('cpio','-H','newc','-R','0:0','-o','--quiet',cwd=stage,stdin=lst,stdout=out)
 with (tmp/'ib_new.cpio').open('rb') as src,(tmp/'ramdisk_new').open('wb') as dst:
  run(comp,*(['-l','-9'] if comp=='lz4' else ['-9']),stdin=src,stdout=dst)
 run(sys.executable,W/'tools/bin/mkbootimg.py','--header_version','4','--ramdisk',tmp/'ramdisk_new','--os_version',OS_VERSION,'--os_patch_level',OS_PATCH_LEVEL,'--output',out_img)
 sz=out_img.stat().st_size
 require(sz<=INIT_BOOT_PARTITION_SIZE,f'init_boot {sz} exceeds partition size')
 with out_img.open('ab') as f:f.write(b'\x00'*(INIT_BOOT_PARTITION_SIZE-sz))
 print(f'init_boot packed: ramdisk {comp}, image padded to {INIT_BOOT_PARTITION_SIZE}',flush=True)

def build_vendor_boot(tmp,stock_vboot,vendor_img,out_img):
 """Repack k618 vendor_boot with EvoX's dual erofs+ext4 /first_stage_ramdisk/fstab.qcom."""
 fstab=dbg(vendor_img,'cat /etc/fstab.qcom')
 require(b'system_ext' in fstab and b'ext4' in fstab and b'erofs' in fstab,'unexpected EvoX fstab')
 unp=tmp/'vb_unp'
 info=run(sys.executable,W/'tools/bin/unpack_bootimg.py','--boot_img',stock_vboot,'--out',unp,capture_output=True,text=True).stdout
 m_cmd=re.search(r'^vendor command line args:\s*(.*)$',info,re.M)
 require(m_cmd is not None,'missing vendor_boot cmdline')
 cmdline=m_cmd.group(1).strip()
 rd=unp/'vendor_ramdisk00'
 with rd.open('rb') as f:sig=f.read(2)
 comp='gzip' if sig==b'\x1f\x8b' else 'lz4'
 stage=tmp/'vb_fs';stage.mkdir()
 with (tmp/'vb.cpio').open('wb') as out:run(comp,'-dc',rd,stdout=out)
 with (tmp/'vb.cpio').open('rb') as src:
  run('cpio','-idmu','--no-absolute-filenames','--quiet',cwd=stage,stdin=src)
 dst_fstab=stage/'first_stage_ramdisk/fstab.qcom'
 require(dst_fstab.is_file(),'missing first_stage_ramdisk/fstab.qcom in vendor_boot')
 dst_fstab.write_bytes(fstab);os.chmod(dst_fstab,0o644)
 names=sorted(str(p.relative_to(stage)) for p in stage.rglob('*'))
 (tmp/'vb_names.txt').write_text('\n'.join(names)+'\n')
 with (tmp/'vb_new.cpio').open('wb') as out,(tmp/'vb_names.txt').open('rb') as lst:
  run('cpio','-H','newc','-R','0:0','-o','--quiet',cwd=stage,stdin=lst,stdout=out)
 with (tmp/'vb_new.cpio').open('rb') as src,(tmp/'vb_rd_new').open('wb') as dst:
  run(comp,*(['-l','-9'] if comp=='lz4' else ['-9']),stdin=src,stdout=dst)
 run(
  sys.executable,W/'tools/bin/mkbootimg.py',
  '--header_version','4','--pagesize','4096',
  '--base','0x00000000','--kernel_offset','0x00008000',
  '--ramdisk_offset','0x01000000','--tags_offset','0x00000100',
  '--dtb_offset','0x01f00000','--dtb',unp/'dtb',
  '--vendor_cmdline',cmdline,'--vendor_bootconfig',unp/'bootconfig',
  '--ramdisk_type','platform','--ramdisk_name','',
  '--vendor_ramdisk_fragment',tmp/'vb_rd_new',
  '--vendor_boot',out_img,
 )
 sz=out_img.stat().st_size
 require(sz<=VENDOR_BOOT_PARTITION_SIZE,f'vendor_boot {sz} exceeds partition size')
 ver=tmp/'vb_ver'
 run(sys.executable,W/'tools/bin/unpack_bootimg.py','--boot_img',out_img,'--out',ver,stdout=sp.DEVNULL)
 with (tmp/'vb_ver.cpio').open('wb') as out:run(comp,'-dc',ver/'vendor_ramdisk00',stdout=out)
 ver_fs=tmp/'vb_ver_fs';ver_fs.mkdir()
 with (tmp/'vb_ver.cpio').open('rb') as src:
  run('cpio','-idmu','--no-absolute-filenames','--quiet','first_stage_ramdisk/fstab.qcom',cwd=ver_fs,stdin=src)
 require((ver_fs/'first_stage_ramdisk/fstab.qcom').read_bytes()==fstab,'vendor_boot fstab readback mismatch')
 print(f'vendor_boot packed: ramdisk {comp}, fstab synced to EvoX dual erofs+ext4, size={sz}',flush=True)

def build_vbmeta(paths):
 """Empty AVB headers: no descriptors, so no partition verification happens."""
 hdr=struct.pack('>4sIIQQI11QII48s80s',b'AVB0',1,0,0,0,0,*([0]*11),3,0,b'avbtool 1.3.0'.ljust(48,b'\x00'),b'\x00'*80)
 require(len(hdr)==256,'bad AVB header size')
 blob=hdr+b'\x00'*(4096-len(hdr))
 for p in paths:p.write_bytes(blob)

def build_super(tmp,images,sizes):
 super_size,group,group_size=device_conf()
 total=sum(sizes.values())
 require(total<group_size,f'dynamic partitions overflow group: {total} >= {group_size}')
 raw=tmp/'super_raw.img'
 args=['--device',f'super:{super_size}','--virtual-ab','--metadata-size','65536','--super-name','super','--block-size','4096','--metadata-slots','3','--group',f'{group}_a:{group_size}','--group',f'{group}_b:{group_size}']
 for n in PARTS:args+=['--partition',f'{n}_a:readonly:{sizes[n]}:{group}_a','--image',f'{n}_a={images[n]}']
 for n in PARTS:args+=['--partition',f'{n}_b:readonly:0:{group}_b']
 run(LPMAKE,*args,'-F','--output',raw)
 require(raw.stat().st_size==super_size,f'super size {raw.stat().st_size} != {super_size}')
 print(f'super_raw.img: {super_size} B, partitions total {total} / group {group_size}',flush=True)
 return raw,super_size

UPDATE_BINARY_TEMPLATE=r'''#!/sbin/sh
# Skyward / OrangeFox flashable script for Meizu 20 INFINITY (m2392)
# Linux 6.18.33 + PixelOS 17 single system (full-device data)

OUTFD="/proc/self/fd/$2"
ZIPFILE="$3"
WORKDIR="/tmp/m2392_pixelos_flash"
SUPER_CHUNKS="@CHUNKS@"

ui_print() {
  echo "ui_print $1" > "$OUTFD"
  echo "ui_print" > "$OUTFD"
}

abort() {
  ui_print "! ERROR: $1"
  rm -rf "$WORKDIR"
  exit 1
}

ui_print "============================================="
ui_print "  Meizu 20 INFINITY (m2392)"
ui_print "  @LABEL@"
ui_print "============================================="

if [ -d /dev/block/bootdevice/by-name ]; then
  BYNAME="/dev/block/bootdevice/by-name"
elif [ -d /dev/block/by-name ]; then
  BYNAME="/dev/block/by-name"
else
  abort "Cannot find /dev/block/bootdevice/by-name or /dev/block/by-name"
fi
ui_print "- Block device path: $BYNAME"

DEV_PROP="$(getprop ro.product.device 2>/dev/null || true)"
ui_print "- Recovery ro.product.device: ${DEV_PROP:-unknown}"

for p in vbmeta_a vbmeta_system_a boot_a dtbo_a vendor_boot_a init_boot_a super; do
  [ -e "$BYNAME/$p" ] || abort "Missing target partition node: $BYNAME/$p"
done

if command -v blockdev >/dev/null 2>&1; then
  PHYS_SUPER_SZ="$(blockdev --getsize64 "$BYNAME/super" 2>/dev/null || echo 0)"
  ui_print "- Physical super size: ${PHYS_SUPER_SZ} B (image: @SUPER_SIZE@ B / @SUPER_GIB@ GiB)"
  if [ "$PHYS_SUPER_SZ" -gt 0 ] && [ "$PHYS_SUPER_SZ" -lt "@SUPER_SIZE@" ]; then
    abort "Physical super (${PHYS_SUPER_SZ} B) is smaller than image (@SUPER_SIZE@ B)"
  fi
fi

rm -rf "$WORKDIR"
mkdir -p "$WORKDIR"
unzip -o -j "$ZIPFILE" "bin/android/zstd" -d "$WORKDIR" >/dev/null || abort "Failed to extract zstd binary"
chmod 0755 "$WORKDIR/zstd"

flash_img() {
  part="$1"
  entry="$2"
  ui_print "- Flashing $part ..."
  unzip -p "$ZIPFILE" "$entry" > "$BYNAME/$part" || abort "Failed flashing $part"
}

for mp in /mnt/system /mnt/system_ext /mnt/product /system_root /system /system_ext /product /vendor /odm /vendor_dlkm /system_dlkm; do
  umount -f "$mp" 2>/dev/null || true
done

flash_img vbmeta_a images/vbmeta.img
flash_img vbmeta_system_a images/vbmeta_system.img
flash_img boot_a images/boot.img
flash_img dtbo_a images/dtbo.img
flash_img vendor_boot_a images/vendor_boot.img
flash_img init_boot_a images/init_boot.img

ui_print "- Streaming super.zst chunks -> super (@SUPER_GIB@ GiB, please wait) ..."
(
  for chunk in $SUPER_CHUNKS; do
    unzip -p "$ZIPFILE" "$chunk" || exit 1
  done
) | "$WORKDIR/zstd" -c -d > "$BYNAME/super" || abort "Failed streaming super image"

sync

if command -v bootctl >/dev/null 2>&1; then
  if bootctl set-active-boot-slot 0 2>/dev/null || bootctl set-active-boot-slot a 2>/dev/null; then
    ui_print "- Active boot slot set to Slot A."
  else
    ui_print "! Warning: bootctl failed; please select Slot A manually in the Recovery reboot menu."
  fi
else
  ui_print "! Note: bootctl not found; please confirm Slot A is active in the Recovery reboot menu."
fi

rm -rf "$WORKDIR"

ui_print "============================================="
ui_print "  Flash complete! (Skyward/OrangeFox intact)"
ui_print "  This package does NOT wipe data."
ui_print "  Wipe/format Data manually in Recovery"
ui_print "  before rebooting to the new system."
ui_print "============================================="
exit 0
'''

def verify_super_stream(ztmp,zstd_arm64,expected_sha,expected_sz,chunks):
 zproc=sp.Popen(['qemu-aarch64',str(zstd_arm64),'-c','-d'],stdin=sp.PIPE,stdout=sp.PIPE)
 h=hashlib.sha256();total=0
 def feed():
  try:
   for c in chunks:
    u=sp.Popen(['unzip','-p',str(ztmp),c],stdout=sp.PIPE)
    while True:
     buf=u.stdout.read(4<<20)
     if not buf:break
     zproc.stdin.write(buf)
    u.wait()
    require(u.returncode==0,f'unzip failed for {c}')
   zproc.stdin.close()
  except BaseException as e:
   try:zproc.stdin.close()
   except BaseException:pass
   raise
 t=threading.Thread(target=feed);t.start()
 while True:
  buf=zproc.stdout.read(4<<20)
  if not buf:break
  total+=len(buf);h.update(buf)
 t.join();zproc.wait()
 require(zproc.returncode==0,f'qemu zstd exit {zproc.returncode}')
 require(total==expected_sz,f'size mismatch: {total} != {expected_sz}')
 require(h.hexdigest()==expected_sha,f'SHA256 mismatch: {h.hexdigest()} != {expected_sha}')
 print(f'super stream verified: {len(chunks)} chunks -> {total} B sha256={h.hexdigest()}',flush=True)

def build():
 os.chdir(P)
 run('sha256sum','--quiet','-c','inputs.sha256')
 print('pinned inputs verified',flush=True)
 donor=P/'inputs/donor'/NAME;require(digest(donor)==SHA,'wrong donor SHA-256')
 print('donor SHA-256 verified',flush=True)
 tmp=Path(tempfile.mkdtemp(prefix='pixel17-single-',dir=O));print('build directory:',tmp,flush=True)
 ok=False
 try:
  images=tmp/'root/images';images.mkdir(parents=True)
  with zipfile.ZipFile(donor) as z:
   meta=z.read('META-INF/com/android/metadata');require(b'post-sdk-level=37' in meta and b'OP5D35L1' in meta,'unexpected OTA')
   with z.open('payload.bin') as src,(tmp/'payload.bin').open('wb') as dst:shutil.copyfileobj(src,dst,8<<20)
  run(W/'tools/bin/payload-dumper-go','-q','-c','4','-p','system,system_ext,product,init_boot,vendor','-o',tmp/'donor',tmp/'payload.bin')
  (tmp/'payload.bin').unlink()
  for n in ('system','system_ext','product'):shutil.move(tmp/'donor'/(n+'.img'),images/(n+'.img'))
  donor_vendor=tmp/'donor/vendor.img'
  shutil.copyfile(P/'inputs/evox/vendor_a.img',images/'vendor.img')
  shutil.copyfile(P/'inputs/evox/odm_a.img',images/'odm.img')
  for n in ('vendor_dlkm','system_dlkm'):shutil.copyfile(P/'inputs/kernel'/(n+'.img'),images/(n+'.img'))
  donor_init=tmp/'donor/init_boot.img'
  srcs={n:images/(n+'.img') for n in PARTS}
  check_vendor_data_fstab(srcs['vendor'])
  print('vendor fstab is the stock full-device recipe',flush=True)
  adapt(srcs);identity(srcs);strip_esim(srcs);graphics_media(srcs);wifi_xj_service(srcs);k618_health_paths(srcs);early_adb_root(srcs);silence_recurring_errors(srcs)
  bluetooth_audio(srcs)
  netmgr_link(srcs['vendor']);netmgr_address(srcs['vendor']);default_network(srcs['vendor'])
  qcril_sms_fix(tmp/'qcril-sms',srcs['vendor']);uwb_and_wifi_cfg_sepolicy(srcs['vendor'])
  flyme_network_align(tmp/'flyme-net',srcs['vendor'],srcs['system_ext'],srcs['product'],W/'flyme12.5.1/fs/product/etc/apns-conf.xml')
  patch_power_dt2w(tmp/'dt2w',srcs['vendor'],W)
  bundle_dolby(tmp/'dolby',srcs['vendor'],donor_vendor)
  # Keep vendor.fps_hal enabled so Goodix GW9628 HIDL 2.1 + IXjsdFingerprint start at boot.
  for rro_kind,ov_name in (('ims-rro','m2392-mmtel.apk'),('ims-audio-rro','m2392-ims-audio.apk'),('aod-rro','m2392-aod.apk'),('carrier-rro','CarrierConfigResCommon.apk'),('systemui-rro','m2392-systemui.apk')):
   apk=tmp/ov_name
   run(P/'skyward/build_rro.sh',rro_kind,apk)
   product_overlay(srcs['product'],apk,'/overlay/'+ov_name)
  # Install stock Flyme 12.5.1 NT37290_BOE DisplayDeviceConfig (2..580.4 nits normal, 1273 nits HBM)
  # with AOSP-compatible ambientLightHorizonLong (10000ms) > auto-brightness debounce.
  product_file(
   srcs['product'],
   P/'skyward/displayconfig/display_id_4630946425541686403.xml',
   '/etc/displayconfig/display_id_4630946425541686403.xml',
  )
  # Bundle official Google Cross-Device Services (com.google.ambient.streaming) for App Cast & Task Handoff
  product_apk_dir(srcs['product'], P/'inputs/ambient_streaming', '/priv-app/AmbientStreaming')
  haptics(tmp/'haptics',srcs['vendor'],W)
  patch_back_feedback(srcs['vendor'])
  provision(tmp/'omx32',srcs['system'],P/'inputs/evox/vendor_a.img',W/'evox/super.img')
  bundle_camera(
   tmp/'flyme-camera',srcs['system'],W/'flyme12.5.1/fs/system/system',
   vendor_img=srcs['vendor'],sysext_img=srcs['system_ext'],
   cam_prop_so=W/'hyperos4_port/devices/meizu20Inf/camera_prop_shim/libmeizu_cam_prop.so',
  )
  bundle_wallet(tmp/'flyme-wallet',srcs,W)
  bundle_ksu(tmp/'ksu-bundle',srcs,P/'inputs/ksu')
  for n in PARTS:
   if kind(srcs[n])=='erofs':run('fsck.erofs',srcs[n])
   else:run('e2fsck','-fn',srcs[n],stdout=sp.DEVNULL)
  print('all partition images pass filesystem checks',flush=True)
  sizes={n:srcs[n].stat().st_size for n in PARTS}
  for n in EXT4_SHRINK:
   shrink_ext4(srcs[n]);sizes[n]=srcs[n].stat().st_size
  super_size,group,group_size=device_conf()
  if sum(sizes.values())>=group_size:
   shrink_ext4(srcs['odm']);sizes['odm']=srcs['odm'].stat().st_size
  print('partition sizes:',{n:sizes[n] for n in PARTS},flush=True)
  build_init_boot(tmp,donor_init,tmp/'init_boot.img')
  build_vendor_boot(tmp,P/'inputs/kernel/vendor_boot.img',srcs['vendor'],tmp/'vendor_boot.img')
  build_vbmeta([tmp/'vbmeta.img',tmp/'vbmeta_system.img'])
  raw,super_size=build_super(tmp,srcs,sizes)
  raw_sha=digest(raw)
  stage=tmp/'stage'
  for sub in (stage/'META-INF/com/google/android',stage/'bin/android',stage/'images',stage/'super'):sub.mkdir(parents=True,exist_ok=True)
  zproc=sp.Popen(['zstd','-3','-T0','-c',str(raw)],stdout=sp.PIPE)
  run('split','-b','1500M','-d','-a','2','-',str(stage/'super/super.zst.'),stdin=zproc.stdout)
  zproc.wait();require(zproc.returncode==0,f'zstd exit {zproc.returncode}')
  raw.unlink()
  chunks=sorted(p.name for p in (stage/'super').iterdir())
  require(chunks and all(c.startswith('super.zst.') for c in chunks),'missing super chunks')
  chunk_entries=[f'super/{c}' for c in chunks]
  print('super chunks:',chunk_entries,flush=True)
  run('unzip','-o','-j',FLASHTOOLS_ZIP,'bin/android/zstd','-d',stage/'bin/android')
  os.chmod(stage/'bin/android/zstd',0o755)
  for src,name in ((P/'inputs/kernel/boot.img','boot.img'),(P/'inputs/kernel/dtbo.img','dtbo.img'),(tmp/'vendor_boot.img','vendor_boot.img'),(tmp/'init_boot.img','init_boot.img'),(tmp/'vbmeta.img','vbmeta.img'),(tmp/'vbmeta_system.img','vbmeta_system.img')):
   shutil.copyfile(src,stage/'images'/name)
  (stage/'META-INF/com/google/android/updater-script').write_text('# Dummy file; update-binary is a POSIX shell script.\n')
  script=(UPDATE_BINARY_TEMPLATE.replace('@CHUNKS@',' '.join(chunk_entries)).replace('@LABEL@',BUILD_LABEL).replace('@SUPER_SIZE@',str(super_size)).replace('@SUPER_GIB@',str(super_size//1073741824)))
  ub=stage/'META-INF/com/google/android/update-binary';ub.write_text(script);os.chmod(ub,0o755)
  run('sh','-n',ub)
  target=O/ZIP_NAME;ztmp=tmp/'package.zip'
  run('zip','-0','-r',ztmp,'META-INF','bin','images','super',cwd=stage)
  run('zip','-T',ztmp)
  with zipfile.ZipFile(ztmp) as z:
   names=z.namelist()
   require('META-INF/com/google/android/update-binary' in names and 'bin/android/zstd' in names,'zip layout broken')
   require(all(ce in names for ce in chunk_entries),'chunk list mismatch')
   ub_txt=z.read('META-INF/com/google/android/update-binary').decode()
   require(f'SUPER_CHUNKS="{" ".join(chunk_entries)}"' in ub_txt,'update-binary SUPER_CHUNKS mismatch')
  verify_super_stream(ztmp,stage/'bin/android/zstd',raw_sha,super_size,chunk_entries)
  ztmp.replace(target)
  side=Path(str(target)+'.sha256');side.write_text(digest(target)+'  '+target.name+'\n')
  print('DONE:',target,side.read_text(),flush=True)
  ok=True
 finally:
  if ok:shutil.rmtree(tmp)
  else:print('build failed; kept build directory:',tmp,flush=True)

if __name__=='__main__':build()
