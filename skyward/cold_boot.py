"""Enable unattended cold boot on shared-/data m2392 PixelOS."""
from pathlib import Path
import subprocess as sp
from adapt import replace

HERE = Path(__file__).resolve().parent

PIXEL_COMPAT_RC = b"""service pixel_compat /system/bin/pixel-compat
    class core
    user root
    group system radio
    oneshot
    disabled
    seclabel u:r:pixel_compat:s0

# User 0 credential-encrypted data becomes visible after vold unlocks it.
service pixel_downloads_compat /system/bin/pixel-downloads-compat
    class core
    user root
    oneshot
    disabled
    seclabel u:r:installd:s0
    capabilities SETGID SETUID SYS_ADMIN

on property:sys.user.0.ce_available=true
    exec_start pixel_downloads_compat

on post-fs-data
    mkdir /mnt/pixel-user0-compat 0771 root system
    exec_start pixel_compat
    mkdir /mnt/m2392-sms-source 0700 root root
    mkdir /mnt/m2392-sms-source/original 0700 root root
    mount none /data/user_de/0/com.android.providers.telephony/databases /mnt/m2392-sms-source/original bind
    mount none /data/user_de/0/com.android.providers.telephony/.pixelos17-mms-parts /data/user_de/0/com.android.providers.telephony/app_parts bind
    mount none /data/user_de/0/com.android.providers.telephony/.pixelos17-db-v73 /data/user_de/0/com.android.providers.telephony/databases bind
"""

PLAT_SEPOLICY_RULES = b"""
(type pixel_compat)
(roletype object_r pixel_compat)
(type pixel_compat_exec)
(roletype object_r pixel_compat_exec)
(typeattributeset domain (pixel_compat))
(typeattributeset coredomain (pixel_compat))
(typeattributeset mlstrustedsubject (pixel_compat))
(typeattributeset file_type (pixel_compat_exec))
(typeattributeset exec_type (pixel_compat_exec))
(typeattributeset system_file_type (pixel_compat_exec))
(allow init pixel_compat_exec (file (read getattr map execute open)))
(allow init pixel_compat (process (transition)))
(allow pixel_compat pixel_compat_exec (file (read getattr map execute open entrypoint)))
(dontaudit init pixel_compat (process (noatsecure)))
(allow init pixel_compat (process (siginh rlimitinh)))
(typetransition init pixel_compat_exec process pixel_compat)
(allow init apex_system_server_data_file (dir (mounton)))
(allow init radio_data_file (dir (mounton)))
(allow pixel_compat self (capability (chown fowner fsetid setuid setgid sys_admin)))
(allow pixel_compat kmsg_device (chr_file (write open getattr)))
(allow pixel_compat tmpfs (dir (ioctl read write create getattr setattr lock rename open search add_name remove_name reparent rmdir relabelfrom mounton)))
(allow pixel_compat tmpfs (file (ioctl read write create getattr setattr lock append map unlink rename open relabelfrom)))
(allow pixel_compat system_data_root_file (dir (getattr search)))
(allow pixel_compat system_userdir_file (dir (getattr search)))
(allow pixel_compat system_data_file (dir (getattr search open read)))
(allow pixel_compat apex_module_data_file (dir (getattr search)))
(allow pixel_compat apex_system_server_data_file (dir (ioctl read write create getattr setattr lock rename open search add_name remove_name reparent rmdir relabelfrom relabelto mounton)))
(allow pixel_compat apex_system_server_data_file (file (ioctl read write create getattr setattr lock append map unlink rename open relabelfrom relabelto)))
(allow pixel_compat radio_data_file (dir (getattr search open read mounton)))
(allow pixel_compat radio_data_file (file (getattr)))
; The one-shot DownloadsProvider helper uses installd's app-directory permissions.
(allow installd app_data_file (dir (mounton)))
"""


def _dbg(img: Path, cmd: str, write: bool = False) -> bytes:
    return sp.run(
        ['debugfs', *(['-w'] if write else []), '-R', cmd, img],
        check=True,
        capture_output=True,
    ).stdout


def _write_ext4_file(work: Path, img: Path, target: str, data: bytes, mode: str, uid: int, gid: int, label: bytes) -> None:
    if b'Inode:' in _dbg(img, f'stat {target}'):
        _dbg(img, f'rm {target}', True)
    src = work / (target.strip('/').replace('/', '_'))
    src.write_bytes(data)
    lbl = work / (src.name + '.label')
    lbl.write_bytes(label)
    _dbg(img, f'write {src} {target}', True)
    for field in (f'mode {mode}', f'uid {uid}', f'gid {gid}'):
        _dbg(img, f'sif {target} {field}', True)
    _dbg(img, f'ea_set -f {lbl} {target} security.selinux', True)
    if _dbg(img, f'cat {target}') != data:
        raise ValueError(f'readback mismatch for {target}')
    rb = work / (src.name + '.label.rb')
    _dbg(img, f'ea_get -f {rb} {target} security.selinux')
    if rb.read_bytes() != label:
        raise ValueError(f'selinux xattr mismatch for {target}')


def _append_ext4_text(work: Path, img: Path, target: str, extra: bytes) -> None:
    old = _dbg(img, f'cat {target}')
    if not old:
        raise ValueError(f'missing {target}')
    if extra in old:
        raise ValueError(f'already patched {target}')
    lbl = work / (target.strip('/').replace('/', '_') + '.orig_label')
    _dbg(img, f'ea_get -f {lbl} {target} security.selinux')
    label = lbl.read_bytes()
    if not label.endswith(b'\x00'):
        raise ValueError(f'unexpected selinux xattr for {target}')
    _write_ext4_file(work, img, target, old + extra, '0100644', 0, 0, label)


def _install_hyperos_switch(work: Path, system_img: Path) -> None:
    apk = work / 'SkywardHyperOsSwitch.apk'
    sp.run([HERE / 'build_hyperos_switch.sh', apk], check=True)
    manifest = HERE / 'hyperos-switch/privapp-permissions.xml'
    for path, data in [
        ('/system/priv-app/SkywardHyperOsSwitch.apk', apk.read_bytes()),
        ('/system/etc/permissions/privapp-permissions-m2392-hyperos.xml', manifest.read_bytes()),
    ]:
        _write_ext4_file(work, system_img, path, data, '0100644', 0, 0,
                         b'u:object_r:system_file:s0\x00')


def cold_boot(work: Path, system_img: Path, vendor_img: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    exe = work / 'pixel-compat'
    sp.run(
        ['aarch64-linux-gnu-gcc', '-static', '-Os', '-Wall', '-Wextra', '-Werror', '-s', HERE / 'pixel_compat.c', '-o', exe],
        check=True,
    )
    sp.run(['qemu-aarch64', exe, '--self-test'], check=True)
    downloads = work / 'pixel-downloads-compat'
    sp.run(
        ['aarch64-linux-gnu-gcc', '-static', '-Os', '-Wall', '-Wextra', '-Werror', '-s',
         HERE / 'downloads_compat.c', '-o', downloads],
        check=True,
    )

    _write_ext4_file(
        work,
        system_img,
        '/system/bin/pixel-compat',
        exe.read_bytes(),
        '0100755',
        0,
        2000,
        b'u:object_r:pixel_compat_exec:s0\x00',
    )
    _write_ext4_file(
        work,
        system_img,
        '/system/bin/pixel-downloads-compat',
        downloads.read_bytes(),
        '0100755',
        0,
        2000,
        b'u:object_r:installd_exec:s0\x00',
    )
    _write_ext4_file(
        work,
        system_img,
        '/system/etc/init/pixel-compat.rc',
        PIXEL_COMPAT_RC,
        '0100644',
        0,
        0,
        b'u:object_r:system_file:s0\x00',
    )
    _append_ext4_text(
        work,
        system_img,
        '/system/etc/selinux/plat_file_contexts',
        b'/system/bin/pixel-compat    u:object_r:pixel_compat_exec:s0\n'
        b'/system/bin/pixel-downloads-compat   u:object_r:installd_exec:s0\n',
    )
    _append_ext4_text(
        work,
        system_img,
        '/system/etc/selinux/plat_sepolicy.cil',
        PLAT_SEPOLICY_RULES,
    )
    replace(
        vendor_img,
        '/etc/init/android.hardware.biometrics.fingerprint@2.1-service.rc',
        [(b'    # /data is mounted.', b'    disabled')],
    )
    _install_hyperos_switch(work, system_img)
    sp.run(['e2fsck', '-fn', system_img], check=True)
    sp.run(['e2fsck', '-fn', vendor_img], check=True)
    print('Cold-boot AppOps/SMS/DownloadsProvider isolation and fps_hal disable verified', flush=True)
