"""Edits to private ext4 images only. Match bytes and retain inode metadata."""
from pathlib import Path
import subprocess
def read(image,cmd):
 return subprocess.check_output(['debugfs','-R',cmd,image],stderr=subprocess.DEVNULL)
def replace(image,path,edits):
 old=read(image,'cat '+path)
 if not old:raise ValueError(path)
 data=old
 for a,b in edits:
  if data.count(a)!=1 or len(b)>len(a):raise ValueError((path,a))
  data=data.replace(a,b+b' '*(len(a)-len(b)))
 stats=read(image,'stats').decode()
 bs=int(next(l.split(':')[1] for l in stats.splitlines() if l.startswith('Block size:')))
 with image.open('r+b') as f:
  for i in range(0,len(old),bs):
   original=old[i:i+bs];new=data[i:i+bs]
   if original==new:continue
   block=int(read(image,f'bmap {path} {i//bs}').strip())
   if block<=0:raise ValueError('unmapped data block')
   f.seek(block*bs)
   if f.read(len(original))!=original:raise ValueError('wrong data block')
   f.seek(block*bs);f.write(new)
 if read(image,'cat '+path)!=data:raise ValueError('readback: '+path)
def adapt(images):
 rules=[('system','/system/etc/selinux/plat_sepolicy.cil',[('vendor_init','enable_16k_pages_prop'),('init_dev_config','telephony_config_prop')]),('system_ext','/etc/selinux/system_ext_sepolicy.cil',[('vendor_aid_config_app','vendor_persist_camera_prop')]),('vendor','/etc/selinux/plat_pub_versioned.cil',[('vendor_init_202504','vendor_persist_camera_prop_202504')])]
 for n,path,pairs in rules:
  replace(images[n],path,[(f'(allow {a} {b} (property_service (set)))'.encode(),b'; removed conflicting donor property writer') for a,b in pairs])
 path='/system/etc/init/update_engine.rc'
 replace(images['system'],path,[(read(images['system'],'cat '+path),b'# No physical OTA backend in this secondary system.\n')])
 prop='/etc/build.prop';orig=read(images['product'],'cat '+prop)
 rows=[row for row in orig.splitlines() if row.startswith(b'ro.product.ab_ota_partitions=')]
 if len(rows)!=1:raise ValueError('unexpected OTA partition list')
 replace(images['product'],prop,[(rows[0],b'# Secondary system: no physical OTA partitions.')])

def identity(images):
 # Default Android product identity is resolved across partitions: take it from the device.
 path='/etc/build.prop';old=read(images['product'],'cat '+path)
 line=next(l for l in old.splitlines() if l.startswith(b'# Secondary system: no physical OTA partitions.'))
 replace(images['product'],path,[(line,b'ro.product.property_source_order=odm,vendor,product,system_ext,system')])
 for n,path in [('product','/etc/build.prop'),('system','/system/build.prop')]:
  old=read(images[n],'cat '+path);new=old.replace(b'ro.custom.device=aston\n',b'ro.custom.device=m2392\n')
  if old==new:raise ValueError('missing PixelOS device key')
  replace(images[n],path,[(old,new)])

def graphics_media(images):
 replace(images['system_ext'],'/etc/build.prop',[(b'media.settings.xml=/vendor/etc/media_profiles_vendor.xml',b'media.settings.xml=/vendor/etc/media_profiles_kalama.xml')])
 import tempfile
 label=b'u:object_r:same_process_hal_file:s0\x00'
 paths=[]
 for raw in (Path(__file__).parent/'sphal-libs.txt').read_text(encoding='utf-8-sig').splitlines():
  name=raw.strip()
  if not name or name.startswith('#'):continue
  paths.append('/'+name.lstrip('/') if name.startswith(('lib/','lib64/','/lib/','/lib64/')) else '/lib64/'+name)
 with tempfile.NamedTemporaryFile() as val, tempfile.NamedTemporaryFile('w') as cmds:
  val.write(label);val.flush()
  for path in paths:cmds.write(f'ea_set -f {val.name} {path} security.selinux\n')
  cmds.flush()
  subprocess.run(['debugfs','-w','-f',cmds.name,images['vendor']],check=True,capture_output=True)
 for path in paths:
  if b'same_process_hal_file' not in read(images['vendor'],'ea_list '+path):raise ValueError(path)

def wifi_xj_service(images):
 # The m2392 Flyme supplicant refuses to start unless both AIDL endpoints register.
 path='/etc/selinux/vendor_service_contexts'
 old=read(images['vendor'],'cat '+path)
 service=b'vendor.xj.hardware.wifi.supplicant.ISupplicantXj/default'
 context=b'u:object_r:hal_wifi_supplicant_service:s0'
 assert not any(r.split()[:1]==[service] for r in old.splitlines())
 # Reclaim alignment spaces only: all pre-existing mappings must remain identical.
 rows=[r.split() for r in old.splitlines() if r.strip()]
 assert all(len(r)==2 for r in rows)
 new=b'\n'.join(b' '.join(r) for r in rows+[[service,context]])+b'\n'
 replace(images['vendor'],path,[(old,new)])
 actual=[r.split() for r in read(images['vendor'],'cat '+path).splitlines() if r.strip()]
 assert actual==rows+[[service,context]]

def k618_health_paths(images):
 path='/etc/selinux/vendor_sepolicy.cil'
 old=b'/soc:qcom,pmic_glink:qcom,battery_charger/power_supply/'
 new=b'/pmic_glink.power-supply.0/power_supply/'
 data=read(images['vendor'],'cat '+path)
 rows=[r for r in data.splitlines() if r.startswith(b'(genfscon sysfs ') and old in r]
 assert {b'battery',b'usb',b'wireless'}.issubset({r.split(old)[1].split(b'"')[0] for r in rows})
 replace(images['vendor'],path,[(r,r.replace(old,new)) for r in rows])
