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

MEIZU_FP = 'meizu/meizu_20Inf_CN/meizu20Inf:15/AQ3A.250129.001/205:user/release-keys'

def rewrite_file(image, path, new_bytes):
 """Rewrite a file in an ext4 image preserving mode, uid, gid, and security.selinux."""
 import re, tempfile
 def dbg(cmd, write=False):
  return subprocess.check_output(['debugfs', *(['-w'] if write else []), '-R', cmd, str(image)], stderr=subprocess.DEVNULL)
 st = dbg('stat ' + path).decode('utf-8', 'ignore')
 mode = '010' + re.search(r'Mode:\s+(\d+)', st)[1][-4:]
 uid = re.search(r'User:\s+(\d+)', st)[1]
 gid = re.search(r'Group:\s+(\d+)', st)[1]
 with tempfile.TemporaryDirectory() as td:
  tdp = Path(td)
  lbl = tdp / 'lbl'; dat = tdp / 'dat'
  dbg(f'ea_get -f {lbl} {path} security.selinux')
  dat.write_bytes(new_bytes)
  dbg('rm ' + path, True)
  dbg(f'write {dat} {path}', True)
  for field in (f'mode {mode}', f'uid {uid}', f'gid {gid}'):
   dbg(f'sif {path} {field}', True)
  if lbl.exists() and lbl.stat().st_size > 0:
   dbg(f'ea_set -f {lbl} {path} security.selinux', True)
 if read(image, 'cat ' + path) != new_bytes:
  raise ValueError('readback: ' + path)

def remove_tree(image, path):
 """Recursively remove a file or directory from an ext4 image if it exists."""
 def dbg(cmd, write=False):
  return subprocess.run(['debugfs', *(['-w'] if write else []), '-R', cmd, str(image)], capture_output=True)
 st = dbg('stat ' + path).stdout.decode('utf-8', 'ignore')
 if 'Type:' not in st:
  return
 if 'Type: directory' in st:
  ls_out = dbg('ls -p ' + path).stdout.decode('utf-8', 'ignore')
  for line in ls_out.splitlines():
   parts = line.split('/')
   if len(parts) >= 6:
    name = parts[5]
    if name and name not in ('.', '..'):
     remove_tree(image, path.rstrip('/') + '/' + name)
  dbg('rmdir ' + path, True)
 else:
  dbg('rm ' + path, True)

def rewrite_prop_text(text, updates, drop_keys=()):
 lines = []
 seen = set()
 for line in text.splitlines():
  if '=' in line and not line.lstrip().startswith('#'):
   k = line.split('=', 1)[0]
   if k in drop_keys:
    continue
   if k in updates:
    lines.append(f'{k}={updates[k]}')
    seen.add(k)
    continue
  lines.append(line)
 return ('\n'.join(lines) + '\n').encode('utf-8')

def identity(images):
 # Default Android product identity is resolved across partitions: take it from m2392
 # AND scrub OnePlus 12R (aston / CPH2585 / OP5D35L1) donor fingerprints/props so
 # Google Play and apps recognize this device as MEIZU 20 Inf rather than OnePlus 12R.
 path='/etc/build.prop';old=read(images['product'],'cat '+path)
 line=next(l for l in old.splitlines() if l.startswith(b'# Secondary system: no physical OTA partitions.'))
 replace(images['product'],path,[(line,b'ro.product.property_source_order=odm,vendor,product,system_ext,system')])
 common_fp = {
  'ro.build.fingerprint': MEIZU_FP,
  'ro.build.flavor': 'meizu_20Inf_CN-user',
  'ro.custom.device': 'm2392',
 }
 per_part = {
  ('system', '/system/build.prop'): ({
   **common_fp,
   'ro.product.system.brand': 'meizu',
   'ro.product.system.device': 'meizu20Inf',
   'ro.product.system.manufacturer': 'meizu',
   'ro.product.system.model': 'MEIZU 20 Inf',
   'ro.product.system.name': 'meizu_20Inf_CN',
   'ro.system.build.fingerprint': MEIZU_FP,
  }, ()),
  ('system_ext', '/etc/build.prop'): ({
   'ro.product.system_ext.brand': 'meizu',
   'ro.product.system_ext.device': 'meizu20Inf',
   'ro.product.system_ext.manufacturer': 'meizu',
   'ro.product.system_ext.model': 'MEIZU 20 Inf',
   'ro.product.system_ext.name': 'meizu_20Inf_CN',
   'ro.system_ext.build.fingerprint': MEIZU_FP,
  }, ('sys.oplus.ifaa.model', 'persist.sys.horae.enable', 'persist.oplus.qspa.modem')),
  ('product', '/etc/build.prop'): ({
   **common_fp,
   'ro.product.product.brand': 'meizu',
   'ro.product.product.device': 'meizu20Inf',
   'ro.product.product.manufacturer': 'meizu',
   'ro.product.product.model': 'MEIZU 20 Inf',
   'ro.product.product.name': 'meizu_20Inf_CN',
   'ro.product.build.fingerprint': MEIZU_FP,
   'ro.com.google.clientidbase': 'android-meizu',
   'ro.com.android.dataroaming': 'false',
   'ro.custom.version': 'PixelOS_m2392-17.0-20261109-1958',
  }, ('ro.setupwizard.esim_cid_ignore',)),
 }
 for (part, ppath), (updates, drops) in per_part.items():
  txt = read(images[part], 'cat ' + ppath).decode('utf-8')
  rewrite_file(images[part], ppath, rewrite_prop_text(txt, updates, drops))

def strip_esim(images):
 """Remove OnePlus 12R (aston) eSIM/eUICC donor remnants; m2392 has dual physical SIMs only."""
 for p in (
  '/priv-app/OplusEsimSwitcher',
  '/etc/permissions/OplusEsimSwitcher.xml',
 ):
  remove_tree(images['system_ext'], p)
 for p in (
  '/etc/permissions/android.hardware.telephony.euicc.xml',
  '/etc/permissions/EuiccPolicy.xml',
  '/etc/permissions/privapp-permissions-euiccgoogle.xml',
  '/etc/sysconfig/hidden-api-whitelist-org.lineageos.euicc.xml',
  '/overlay/OplusEsimSwitcher__custom_aston__auto_generated_rro_product.apk',
  '/overlay/EuiccPolicyOplus.apk',
  '/priv-app/EuiccPolicy',
  '/priv-app/EuiccGoogle',
 ):
  remove_tree(images['product'], p)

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

def early_adb_root(images):
 # Keep early unauthenticated ADB and adb root available even when SUSFS spoofs
 # verifiedbootstate=green (which suppresses init_boot /adb_debug.prop loading).
 from radio import append_vendor_text
 replace(images['system'],'/system/build.prop',[
  (b'ro.secure=1\n',b'ro.secure=0\n'),
  (b'ro.debuggable=0\n',b'ro.debuggable=1\n'),
  (b'ro.force.debuggable=0\n',b'ro.force.debuggable=1\n'),
 ])
 replace(images['system_ext'],'/etc/build.prop',[
  (b'ro.adb.secure=1\n',b'ro.adb.secure=0\n'),
 ])
 append_vendor_text(images['vendor'],'/build.prop',(
  b'\npersist.service.adb.enable=1\n'
  b'persist.service.debuggable=1\n'
  b'persist.sys.usb.config=mtp,adb\n'
  b'persist.vendor.usb.config=mtp,adb\n'
 ))

def _disable_init_service(image, rc_path, svc_name):
 """Disable an init service in an ext4 image and comment out explicit `start <svc>` triggers."""
 text = read(image, 'cat ' + rc_path).decode('utf-8')
 out = []
 in_svc = False
 already = False
 found = False
 for line in text.splitlines(True):
  stripped = line.strip()
  if stripped.startswith(f'service {svc_name} '):
   in_svc = True
   found = True
   already = False
   out.append(line)
   continue
  if in_svc:
   if stripped == 'disabled':
    already = True
   elif stripped.startswith('onrestart '):
    indent = line[:len(line) - len(line.lstrip())]
    out.append(f'{indent}# disabled: {stripped}\n')
    continue
   elif stripped == '' or (not line.startswith((' ', '\t')) and not stripped.startswith('#')):
    if not already:
     out.append('    disabled\n')
    in_svc = False
  if stripped == f'start {svc_name}':
   indent = line[:len(line) - len(line.lstrip())]
   out.append(f'{indent}# disabled: {stripped}\n')
   continue
  out.append(line)
 if in_svc and not already:
  out.append('    disabled\n')
 if not found:
  raise ValueError(f'Service {svc_name} not found in {rc_path}')
 rewrite_file(image, rc_path, ''.join(out).encode('utf-8'))

def _patch_elf_bytes(image, path, offset, expected_window, win_off, old_insn, new_insn):
 """Patch an exact 4-byte instruction in an ELF file after verifying surrounding context."""
 data = bytearray(read(image, 'cat ' + path))
 if data[win_off:win_off + len(expected_window)] != expected_window:
  raise ValueError(f'{path}: context mismatch at 0x{win_off:x}')
 if data[offset:offset + len(old_insn)] != old_insn:
  raise ValueError(f'{path}: instruction mismatch at 0x{offset:x}')
 data[offset:offset + len(new_insn)] = new_insn
 rewrite_file(image, path, bytes(data))

def silence_recurring_errors(images):
 """Fix recurring dmesg/logcat errors on m2392 + Linux 6.18 + PixelOS 17:
 1. Disable vendor.qrtr-ns (Linux 6.18 runs in-kernel qrtr_ns_init) and Flyme-only
    ctagServ / star_core_serv (missing SELinux domains -> 5s restart loops).
 2. Remove unused libvui_dmgr_client.so (no qsap_voiceui daemon -> 2s E/vui_dmgr_client spam).
 3. Remove OnePlus 12R (aston) donor horae daemon (missing /proc/shell-temp -> 5s E/horae spam).
 4. Downgrade benign probe/disconnect E-logs in libQSEEComAPI.so (is_dma_buf_fd) and
    libminksocket_vendor.so (QRTR_TYPE_DEL_CLIENT) from ANDROID_LOG_ERROR to ANDROID_LOG_DEBUG.
 5. Add Linux 6.18 sysfs_wakeup genfscon rules, fix com.qti.pasrservice SELinux domain mapping
    for its Meizu vendor certificate, and dontaudit benign probes to absent Flyme services.
 """
 import tempfile, zipfile
 from radio import append_vendor_text

 # 1. Stop 5s init restart loops
 _disable_init_service(images['vendor'], '/etc/init/hw/init.qcom.rc', 'vendor.qrtr-ns')
 _disable_init_service(images['vendor'], '/etc/init/ctag_serv.rc', 'ctagServ')
 _disable_init_service(images['vendor'], '/etc/init/star_core_serv.rc', 'star_core_serv')

 # 2. Remove unused vui_dmgr_client so libar-pal.so skips its 2s reconnect loop
 for p in ('/lib/libvui_dmgr_client.so', '/lib64/libvui_dmgr_client.so'):
  remove_tree(images['vendor'], p)

 # 3. Remove OnePlus 12R donor horae thermal daemon (reads OPLUS-only /proc/shell-temp)
 for p in ('/bin/horae', '/etc/init/horae.rc', '/etc/horae'):
  remove_tree(images['system_ext'], p)

 # 4. Downgrade noisy benign ERROR logs to DEBUG in vendor QSEE/minksocket blobs
 # libQSEEComAPI.so: is_dma_buf_fd() at 0xa818: mov w0, #6 -> mov w0, #3
 _patch_elf_bytes(
  images['vendor'], '/lib64/libQSEEComAPI.so',
  offset=0xa818,
  expected_window=bytes.fromhex('42cc1491 c0008052 e303132a'),
  win_off=0xa814,
  old_insn=bytes.fromhex('c0008052'),
  new_insn=bytes.fromhex('60008052'),
 )
 # libminksocket_vendor.so: QRTR_TYPE_DEL_CLIENT at 0x5e70: mov w0, #6 -> mov w0, #3
 _patch_elf_bytes(
  images['vendor'], '/lib64/libminksocket_vendor.so',
  offset=0x5e70,
  expected_window=bytes.fromhex('e3ffffb0 c0008052 e10318aa 42d80791'),
  win_off=0x5e6c,
  old_insn=bytes.fromhex('c0008052'),
  new_insn=bytes.fromhex('60008052'),
 )

 # 5a. Mainline Linux 6.18 sysfs_wakeup genfscon rules + benign Flyme probe dontaudits
 cil_path = '/etc/selinux/vendor_sepolicy.cil'
 existing_cil = read(images['vendor'], 'cat ' + cil_path)
 extra_cil = [
  b'(genfscon sysfs "/devices/platform/soc/soc:qcom,pmic_glink/pmic_glink.power-supply.0/wakeup" (u object_r sysfs_wakeup ((s0) (s0))))',
  b'(genfscon sysfs "/devices/platform/soc/soc:qcom,pmic_glink/pmic_glink.ucsi.0/power_supply/ucsi-source-psy-pmic_glink.ucsi.01/wakeup" (u object_r sysfs_wakeup ((s0) (s0))))',
  b'(genfscon sysfs "/devices/platform/soc/ac0000.qcom,qupv3_1_geni_se/a90000.i2c/i2c-3/3-005d/wakeup" (u object_r sysfs_wakeup ((s0) (s0))))',
  b'(genfscon sysfs "/devices/platform/soc/c42d000.qcom,spmi/spmi-0/0-00/c42d000.qcom,spmi:qcom,pmk8550@0:rtc@6100/rtc/rtc0/alarmtimer.1.auto/wakeup" (u object_r sysfs_wakeup ((s0) (s0))))',
  b'(genfscon sysfs "/devices/platform/soc/soc:goodix_fp/wakeup" (u object_r sysfs_wakeup ((s0) (s0))))',
  b'(dontaudit priv_app_202504 default_android_service_202504 (service_manager (find)))',
  b'(dontaudit untrusted_app_32_202504 default_android_hwservice_202504 (hwservice_manager (find)))',
  b'(dontaudit untrusted_app_32_202504 vendor_pasr_prop (file (read)))',
 ]
 to_add = [r for r in extra_cil if r not in existing_cil]
 if to_add:
  append_vendor_text(images['vendor'], cil_path, b'\n' + b'\n'.join(to_add) + b'\n')

 # 5b. Map Meizu-signed /vendor/app/pasrservice to vendor_powerservice_app via scoped seinfo
 apk_bytes = read(images['vendor'], 'cat /app/pasrservice/pasrservice.apk')
 if apk_bytes:
  with tempfile.NamedTemporaryFile(suffix='.apk') as tf:
   tf.write(apk_bytes)
   tf.flush()
   with zipfile.ZipFile(tf.name) as z:
    rsa = next(n for n in z.namelist() if n.startswith('META-INF/') and n.endswith(('.RSA', '.DSA', '.EC')))
    p7 = z.read(rsa)
  cert_pem = subprocess.check_output(['openssl', 'pkcs7', '-inform', 'DER', '-print_certs'], input=p7)
  cert_der = subprocess.check_output(['openssl', 'x509', '-outform', 'DER'], input=cert_pem)
  hex_sig = cert_der.hex()
  mac_path = '/etc/selinux/vendor_mac_permissions.xml'
  mac_txt = read(images['vendor'], 'cat ' + mac_path).decode('utf-8')
  if 'meizu_vendor_pasr' not in mac_txt:
   entry = f'<signer signature="{hex_sig}"><package name="com.qti.pasrservice"><seinfo value="meizu_vendor_pasr"/></package></signer>'
   if '</policy>' not in mac_txt:
    raise ValueError('unexpected vendor_mac_permissions.xml')
   mac_txt = mac_txt.replace('</policy>', entry + '</policy>', 1)
   rewrite_file(images['vendor'], mac_path, mac_txt.encode('utf-8'))
  seapp_path = '/etc/selinux/vendor_seapp_contexts'
  seapp_rule = b'\nuser=_app seinfo=meizu_vendor_pasr name=.pasr domain=vendor_powerservice_app type=app_data_file levelFrom=all\n'
  if seapp_rule.strip() not in read(images['vendor'], 'cat ' + seapp_path):
   append_vendor_text(images['vendor'], seapp_path, seapp_rule)
