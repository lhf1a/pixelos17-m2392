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
 def dbg(cmd,modify=False):
  return sp.run(["debugfs",*(["-w"] if modify else []),"-R",cmd,img],check=True,capture_output=True).stdout
 old=dbg("cat "+path)
 assert old and rules not in old
 label=dbg("ea_list "+path)
 bs=int(re.search(rb'Block size:\s+(\d+)',dbg('stats'))[1])
 off=len(old)%bs
 assert off and off+len(rules)<=bs,'not enough room in last inode data block'
 block=int(dbg('bmap '+path+' '+str(len(old)//bs)).strip());assert block>0
 with Path(img).open('r+b') as f:
  f.seek(block*bs);assert f.read(off)==old[-off:]
  f.write(rules)
 dbg(f'sif {path} size {len(old)+len(rules)}',True)
 assert dbg('cat '+path)==old+rules
 assert dbg('ea_list '+path)==label

def netmgr_address(img):
 # dev7 establishes rmnet links, then audits deny RTM_NEWADDR and
 # RTM_NEWADDRLABEL; ipacm separately needs GETLINK and GETADDR.
 rules=(
  b"\n(allowx vendor_netmgrd self (nlmsg netlink_route_socket (0x14 0x48)))\n"
  b"(allow hal_tetheroffload_default self (netlink_route_socket (nlmsg)))\n"
  b"(allowx hal_tetheroffload_default self (nlmsg netlink_route_socket (0x12 0x16)))\n"
 )
 append_vendor_text(img,'/etc/selinux/vendor_sepolicy.cil',rules)

def product_overlay(img, apk, dest):
 """Install a signed static RRO APK under product /overlay with system_file SELinux xattr."""
 import tempfile
 def dbg(s,write=False):
  return sp.run(['debugfs',*(['-w'] if write else []),'-R',s,img],check=True,capture_output=True).stdout
 assert b'Type: directory' in dbg('stat /overlay') and not dbg('stat '+dest)
 dbg(f'write {apk} {dest}',True);dbg(f'sif {dest} mode 0100644',True)
 with tempfile.NamedTemporaryFile() as f:
  f.write(b'u:object_r:system_file:s0\0');f.flush()
  dbg(f'ea_set -f {f.name} {dest} security.selinux',True)
 assert dbg('cat '+dest)==apk.read_bytes() and b'system_file' in dbg('ea_list '+dest)

def mmtel_overlay(img, apk):
 """Product RRO for the installed, signed Qualcomm MMTEL service; no carrier policy changes."""
 product_overlay(img, apk, '/overlay/m2392-mmtel.apk')
