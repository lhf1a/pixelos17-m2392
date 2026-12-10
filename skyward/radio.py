"""m2392: allow the measured RTM_NEWLINK on netmgrd's own route netlink socket."""
from pathlib import Path
import re, subprocess as sp
def netmgr_link(img):
 path='/etc/selinux/vendor_sepolicy.cil'
 def dbg(cmd,modify=False):
  return sp.run(['debugfs',*(['-w'] if modify else []),'-R',cmd,img],check=True,capture_output=True).stdout
 old=dbg('cat '+path)
 assert b'(allow vendor_netmgrd self (netlink_route_socket (nlmsg_write)))' in old
 rules=b'\n(allow vendor_netmgrd self (netlink_route_socket (nlmsg)))\n(allowx vendor_netmgrd self (nlmsg netlink_route_socket (0x10)))\n'
 assert rules not in old
 append_vendor_text(img,path,rules)

def append_vendor_text(img,path,rules):
 import tempfile
 def dbg(cmd,modify=False):
  return sp.run(["debugfs",*(["-w"] if modify else []),"-R",cmd,img],check=True,capture_output=True).stdout
 old=dbg("cat "+path)
 assert old and rules not in old
 label=dbg("ea_list "+path)
 bs=int(re.search(rb'Block size:\s+(\d+)',dbg('stats'))[1])
 off=len(old)%bs
 if off and off+len(rules)<=bs:
  block=int(dbg('bmap '+path+' '+str(len(old)//bs)).strip());assert block>0
  with Path(img).open('r+b') as f:
   f.seek(block*bs);assert f.read(off)==old[-off:]
   f.write(rules)
  dbg(f'sif {path} size {len(old)+len(rules)}',True)
 else:
  st=dbg('stat '+path).decode('utf-8','ignore')
  mode='010'+re.search(r'Mode:\s+(\d+)',st)[1][-4:]
  uid=re.search(r'User:\s+(\d+)',st)[1]
  gid=re.search(r'Group:\s+(\d+)',st)[1]
  with tempfile.TemporaryDirectory() as td:
   tdp=Path(td)
   lbl=tdp/'lbl';dat=tdp/'dat'
   dbg(f'ea_get -f {lbl} {path} security.selinux')
   dat.write_bytes(old+rules)
   dbg('rm '+path,True)
   dbg(f'write {dat} {path}',True)
   for field in (f'mode {mode}',f'uid {uid}',f'gid {gid}'):
    dbg(f'sif {path} {field}',True)
   dbg(f'ea_set -f {lbl} {path} security.selinux',True)
 assert dbg('cat '+path)==old+rules
 assert dbg('ea_list '+path)==label

def netmgr_address(img):
 # Match HyperOS 4 Android 17 + Linux 6.18 netlink_xperm compat rules for dual-SIM
 # DDS switches, rmnet link/addr/route teardown, IMS IPsec (XFRM), and tetheroffload/QMS.
 rules=(
  b"\n(allowx vendor_netmgrd self (nlmsg netlink_route_socket ((range 0x10 0x7a))))\n"
  b"(allow vendor_netmgrd self (netlink_xfrm_socket (nlmsg)))\n"
  b"(allow hal_tetheroffload self (netlink_route_socket (nlmsg)))\n"
  b"(allowx hal_tetheroffload self (nlmsg netlink_route_socket (0x12 0x16 0x1a 0x1e 0x22 0x26 0x2a 0x2e 0x32 0x3a 0x3e 0x42 0x4a 0x4e 0x52 0x56 0x5a 0x5c 0x5e 0x60 0x66 0x6a 0x72 0x76 0x7a)))\n"
  b"(allow vendor_shsusrd self (netlink_route_socket (nlmsg)))\n"
  b"(allowx vendor_shsusrd self (nlmsg netlink_route_socket ((range 0x10 0x7a))))\n"
  b"(allow vendor_fstman self (netlink_route_socket (nlmsg)))\n"
  b"(allowx vendor_fstman self (nlmsg netlink_route_socket ((range 0x10 0x7a))))\n"
  b"(allow vendor_qms self (netlink_route_socket (nlmsg)))\n"
  b"(allowx vendor_qms self (nlmsg netlink_route_socket (0x12 0x16 0x1a 0x1e 0x22 0x26 0x2a 0x2e 0x32 0x3a 0x3e 0x42 0x4a 0x4e 0x52 0x56 0x5a 0x5c 0x5e 0x60 0x66 0x6a 0x72 0x76 0x7a)))\n"
 )
 append_vendor_text(img,'/etc/selinux/vendor_sepolicy.cil',rules)

def product_file(img, src, dest):
 """Install a file into product.img (creating parent dir and replacing if present) with 0644 + system_file xattr."""
 import tempfile
 def dbg(s,write=False):
  return sp.run(['debugfs',*(['-w'] if write else []),'-R',s,img],check=True,capture_output=True).stdout
 parent=dest.rsplit('/',1)[0]
 with tempfile.NamedTemporaryFile() as f:
  f.write(b'u:object_r:system_file:s0\0');f.flush()
  if b'Type: directory' not in dbg('stat '+parent):
   dbg('mkdir '+parent,True);dbg(f'sif {parent} mode 040755',True)
   dbg(f'ea_set -f {f.name} {parent} security.selinux',True)
  if dbg('stat '+dest):
   dbg('rm '+dest,True)
  dbg(f'write {src} {dest}',True);dbg(f'sif {dest} mode 0100644',True)
  dbg(f'ea_set -f {f.name} {dest} security.selinux',True)
 assert dbg('cat '+dest)==src.read_bytes() and b'system_file' in dbg('ea_list '+dest)

def product_overlay(img, apk, dest):
 """Install a signed static RRO APK under product /overlay with system_file SELinux xattr."""
 product_file(img, apk, dest)

def product_apk_dir(img, src_dir, dest_dir):
 """Expand ext4 product.img if needed and install all APKs from src_dir into dest_dir."""
 import tempfile
 def dbg(s,write=False):
  return sp.run(['debugfs',*(['-w'] if write else []),'-R',s,img],check=True,capture_output=True).stdout
 apks=sorted(p for p in src_dir.iterdir() if p.is_file() and p.suffix=='.apk')
 assert apks, f'No APKs found in {src_dir}'
 total=sum(p.stat().st_size for p in apks)
 pad=((total + (16<<20)) + 4095) & ~4095
 with img.open('r+b') as f:
  f.truncate(img.stat().st_size + pad)
 sp.run(['resize2fs', str(img)], check=True, capture_output=True)
 with tempfile.NamedTemporaryFile() as f:
  f.write(b'u:object_r:system_file:s0\0');f.flush()
  if b'Type: directory' not in dbg('stat '+dest_dir):
   dbg('mkdir '+dest_dir,True);dbg(f'sif {dest_dir} mode 040755',True)
   dbg(f'ea_set -f {f.name} {dest_dir} security.selinux',True)
  for apk in apks:
   dest=f'{dest_dir}/{apk.name}'
   if dbg('stat '+dest):
    dbg('rm '+dest,True)
   dbg(f'write {apk} {dest}',True);dbg(f'sif {dest} mode 0100644',True)
   dbg(f'ea_set -f {f.name} {dest} security.selinux',True)
   assert dbg('cat '+dest)==apk.read_bytes() and b'system_file' in dbg('ea_list '+dest)
 print(f'installed {len(apks)} APKs into product {dest_dir} ({total>>20} MiB)', flush=True)

def default_network(img):
 """Enable NR/LTE/3G/2G by default on both SIM slots (e.g., China Broadnet 46015 NR/LTE)."""
 append_vendor_text(img, '/build.prop', b'\nro.telephony.default_network=33,33\n')

QCRIL_SMS_SQL = (
 "-- Release incoming SMS on slot 1 instead of queuing it during boot power optimization.\n"
 "UPDATE qcril_properties_table SET value='0' WHERE property='persist.vendor.radio.poweron_opt';\n"
 "UPDATE qcril_properties_table SET def_val='13.0', value=NULL WHERE property='qcrildb_version';\n"
)

def qcril_sms_fix(work, img):
 """Match HyperOS 4 commit abf6015: disable QCRIL poweron_opt SMS buffering in seed + 13.0 upgrade SQL."""
 import hashlib, sqlite3
 work = Path(work)
 work.mkdir(parents=True, exist_ok=True)
 def dbg(cmd, modify=False):
  return sp.run(['debugfs', *(['-w'] if modify else []), '-R', cmd, img], check=True, capture_output=True).stdout

 db_path = '/etc/qcril_database/qcrilNr.db'
 sql_path = '/etc/qcril_database/upgrade/config/13.0_config.sql'
 local_db = work / 'qcrilNr.db'
 local_sql = work / '13.0_config.sql'
 local_db.write_bytes(dbg('cat ' + db_path))
 local_sql.write_text(QCRIL_SMS_SQL, encoding='utf-8')

 with sqlite3.connect(local_db.resolve().as_uri() + '?mode=rw', uri=True) as db:
  ver = db.execute("SELECT def_val FROM qcril_properties_table WHERE property='qcrildb_version'").fetchone()
  assert ver == ('12.0',), f'Unexpected Flyme QCRIL DB version: {ver}'
  db.executescript(QCRIL_SMS_SQL)
  setting = db.execute("SELECT value FROM qcril_properties_table WHERE property='persist.vendor.radio.poweron_opt'").fetchone()
  assert setting == ('0',), f'QCRIL poweron_opt not updated: {setting}'

 lbl = work / 'lbl_qcril'
 dbg(f'ea_get -f {lbl} {db_path} security.selinux')
 if not lbl.exists() or lbl.stat().st_size == 0:
  lbl.write_bytes(b'u:object_r:vendor_configs_file:s0\0')
 for vpath, src in ((db_path, local_db), (sql_path, local_sql)):
  if dbg('stat ' + vpath).strip():
   dbg('rm ' + vpath, True)
  dbg(f'write {src} {vpath}', True)
  dbg(f'sif {vpath} mode 0100644', True)
  dbg(f'sif {vpath} uid 0', True)
  dbg(f'sif {vpath} gid 0', True)
  dbg(f'ea_set -f {lbl} {vpath} security.selinux', True)
  assert hashlib.sha256(dbg('cat ' + vpath)).digest() == hashlib.sha256(src.read_bytes()).digest(), vpath
 print('QCRIL SMS fix (poweron_opt=0, 12.0->13.0 migration) verified', flush=True)

def uwb_and_wifi_cfg_sepolicy(img):
 """Enable NXP SR100T UWB HAL (matches Flyme 12.5.1 policy) and allow kernel firmware_load for WCNSS_qcom_cfg.ini."""
 fc_rules = (
  b"\n/dev/srxxx u:object_r:uwb_device:s0\n"
  b"/data/vendor/uwb(/.*)? u:object_r:uwb_vendor_data_file:s0\n"
  b"/mnt/vendor/persist/uwb(/.*)? u:object_r:vendor_persist_uwb_file:s0\n"
 )
 append_vendor_text(img, '/etc/selinux/vendor_file_contexts', fc_rules)
 cil_rules = (
  b"\n(type uwb_device)\n"
  b"(roletype object_r uwb_device)\n"
  b"(typeattributeset dev_type (uwb_device))\n"
  b"(type uwb_vendor_data_file)\n"
  b"(roletype object_r uwb_vendor_data_file)\n"
  b"(typeattributeset file_type (uwb_vendor_data_file))\n"
  b"(typeattributeset data_file_type (uwb_vendor_data_file))\n"
  b"(type vendor_persist_uwb_file)\n"
  b"(roletype object_r vendor_persist_uwb_file)\n"
  b"(typeattributeset file_type (vendor_persist_uwb_file))\n"
  b"(genfscon proc \"/mz_info/model_name\" (u object_r proc_cmdline ((s0) (s0))))\n"
  b"(genfscon proc \"/mz_info/hw_version\" (u object_r proc_cmdline ((s0) (s0))))\n"
  b"(allow hal_uwb_default uwb_device (chr_file (ioctl read write getattr lock append map open watch watch_reads)))\n"
  b"(allow hal_uwb_default uwb_vendor_data_file (dir (ioctl read write create getattr setattr lock rename open watch watch_reads add_name remove_name reparent search rmdir)))\n"
  b"(allow hal_uwb_default uwb_vendor_data_file (file (ioctl read write create getattr setattr lock append map unlink rename open watch watch_reads)))\n"
  b"(allow hal_uwb_default mnt_vendor_file_202504 (dir (ioctl read getattr lock open watch watch_reads search)))\n"
  b"(allow hal_uwb_default vendor_persist_uwb_file (dir (ioctl read getattr lock open watch watch_reads search)))\n"
  b"(allow hal_uwb_default vendor_persist_uwb_file (file (ioctl read getattr lock map open watch watch_reads)))\n"
  b"(allow hal_uwb_default proc_cmdline_202504 (file (ioctl read getattr lock map open watch watch_reads)))\n"
  b"(allow hal_uwb_default vendor_firmware_file (dir (read getattr open search)))\n"
  b"(allow hal_uwb_default vendor_firmware_file (file (read getattr map open)))\n"
  b"(allow hal_uwb_default vendor_configs_file (dir (read getattr open search)))\n"
  b"(allow hal_uwb_default vendor_configs_file (file (read getattr map open)))\n"
  b"(allow hal_uwb_default property_socket_202504 (sock_file (write)))\n"
  b"(allow hal_uwb_default init_202504 (unix_stream_socket (connectto)))\n"
  b"(allow hal_uwb_default vendor_default_prop (property_service (set)))\n"
  b"(allow hal_uwb_default vendor_default_prop (file (read getattr map open)))\n"
  b"(allow kernel_202504 vendor_configs_file (system (firmware_load)))\n"
 )
 append_vendor_text(img, '/etc/selinux/vendor_sepolicy.cil', cil_rules)
 append_vendor_text(img, '/etc/ueventd.rc', b"\n/dev/srxxx 0660 uwb uwb\n")

def mmtel_overlay(img, apk):
 """Product RRO for the installed, signed Qualcomm MMTEL service; no carrier policy changes."""
 product_overlay(img, apk, '/overlay/m2392-mmtel.apk')


def merge_flyme_apns_xml(pixel_xml_bytes: bytes, flyme_xml_bytes: bytes) -> bytes:
 """Align China (mcc=460) APNs with Flyme 12.5.1 (IPV4V6 + IMS + IA for CMCC/CU/CT)
 while keeping PixelOS's full China Broadnet (460-15) cbnet/ims/mms entries."""
 import xml.etree.ElementTree as ET
 pix_root = ET.fromstring(pixel_xml_bytes)
 fly_root = ET.fromstring(flyme_xml_bytes)
 # Keep existing 460-15 entries from PixelOS (default,ia,supl,xcap + ims + mms) since Flyme lacks mms/ia on 460-15.
 keep_46015 = [el for el in list(pix_root) if el.tag == 'apn' and el.attrib.get('mcc') == '460' and el.attrib.get('mnc') == '15']
 for el in list(pix_root):
  if el.tag == 'apn' and el.attrib.get('mcc') == '460':
   pix_root.remove(el)
 added = 0
 for el in fly_root:
  if el.tag == 'apn' and el.attrib.get('mcc') == '460' and el.attrib.get('mnc') != '15':
   pix_root.append(el)
   added += 1
 for el in keep_46015:
  pix_root.append(el)
  added += 1
 assert added > 30, f'Unexpected merged mcc=460 APN count: {added}'
 return b'<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(pix_root, encoding='utf-8') + b'\n'


def flyme_network_align(work, vendor_img, sysext_img, product_img, flyme_apns_path):
 """Align m2392 mobile network properties and China (460) APNs with stock Flyme 12.5.1."""
 from adapt import read, rewrite_file, rewrite_prop_text
 work = Path(work)
 work.mkdir(parents=True, exist_ok=True)

 # 1. vendor/build.prop: disable uncalibrated EvoX dynamic_sar=1 and add Flyme radio props
 vbp_path = '/build.prop'
 vbp_txt = read(vendor_img, 'cat ' + vbp_path).decode('utf-8')
 vbp_bytes = rewrite_prop_text(vbp_txt, {'persist.vendor.radio.dynamic_sar': '0'})
 extra_vbp = []
 for kv in (
  'persist.vendor.radio.rat_on=combine',
  'persist.vendor.radio.add_power_save=1',
  'persist.vendor.ims.dropset_feature=1',
 ):
  k = kv.split('=', 1)[0]
  if not re.search(rf'^{re.escape(k)}=', vbp_bytes.decode('utf-8'), re.M):
   extra_vbp.append(kv)
 if extra_vbp:
  vbp_bytes += ('\n# Flyme 12.5.1 aligned mobile network properties\n' + '\n'.join(extra_vbp) + '\n').encode('utf-8')
 rewrite_file(vendor_img, vbp_path, vbp_bytes)

 # 2. system_ext/etc/build.prop: align sim_slots count with Flyme (persist.oplus.qspa.modem dropped in identity)
 sbp_path = '/etc/build.prop'
 sbp_txt = read(sysext_img, 'cat ' + sbp_path).decode('utf-8')
 if not re.search(r'^ro\.telephony\.sim_slots\.count=', sbp_txt, re.M):
  sbp_txt = sbp_txt.rstrip('\n') + '\nro.telephony.sim_slots.count=2\n'
  rewrite_file(sysext_img, sbp_path, sbp_txt.encode('utf-8'))

 # 3. product/etc/apns-conf.xml: align mcc=460 APNs with Flyme 12.5.1
 apn_path = '/etc/apns-conf.xml'
 merged = merge_flyme_apns_xml(read(product_img, 'cat ' + apn_path), Path(flyme_apns_path).read_bytes())
 merged_file = work / 'apns-conf.xml'
 merged_file.write_bytes(merged)
 product_file(product_img, merged_file, apn_path)
 print('Flyme mobile network props + mcc=460 APNs aligned', flush=True)
