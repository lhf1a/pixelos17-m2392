"""Bundle pure-software ARM64 Dolby Atmos DAP + DMS@2.0 stack from PixelOS aston donor vendor.img.

co.aospa.dolby (DolbyManager) in the donor /system_ext expects the software DAP AudioEffect
UUID 9d4921da-8225-4f29-aefa-39537a04bcaa (libswdap.so) backed by vendor.dolby.hardware.dms@2.0-service.
m2392's vendor_sepolicy.cil, vendor_file_contexts, and vendor_hwservice_contexts already include
the complete hal_dms_default / hal_dms_hwservice SELinux policy.
"""
from pathlib import Path
import subprocess as sp
import tempfile

DMS_VINTF_XML = b'''<manifest version="1.0" type="device">
    <hal format="hidl">
        <name>vendor.dolby.hardware.dms</name>
        <transport>hwbinder</transport>
        <version>2.0</version>
        <interface>
            <name>IDms</name>
            <instance>default</instance>
        </interface>
        <fqname>@2.0::IDms/default</fqname>
    </hal>
</manifest>
'''

DOLBY_LIBS_XML = '''        <!--DOLBY DAP-->
        <library name="dap" path="libswdap.so"/>
        <library name="dvl" path="libdlbvol.so"/>
        <library name="gamedap" path="libswgamedap.so"/>
        <!--DOLBY END-->
'''

DOLBY_EFFECTS_XML = '''        <!--DOLBY DAP-->
        <effect name="dap" library="dap" uuid="9d4921da-8225-4f29-aefa-39537a04bcaa"/>
        <effect name="dlb_music_listener" library="dvl" uuid="40f66c8b-5aa5-4345-8919-53ec431aaa98"/>
        <effect name="dlb_ring_listener" library="dvl" uuid="21d14087-558a-4f21-94a9-5002dce64bce"/>
        <effect name="dlb_alarm_listener" library="dvl" uuid="6aff229c-30c6-4cc8-9957-dbfe5c1bd7f6"/>
        <effect name="dlb_system_listener" library="dvl" uuid="874db4d8-051d-4b7b-bd95-a3bebc837e9e"/>
        <effect name="dlb_notification_listener" library="dvl" uuid="1f0091e3-6ad8-40fe-9b09-5948f9a26e7e"/>
        <effect name="dlb_voice_call_listener" library="dvl" uuid="58d13383-b41d-05df-d94e-bb23db293260"/>
        <effect name="gamedap" library="gamedap" uuid="3783c334-d3a0-4d13-874f-0032e5fb80e2"/>
        <!--DOLBY END-->
'''

# (relative path in donor vendor.img, mode, uid, gid, selinux label)
DONOR_DOLBY_FILES = (
    ('bin/hw/vendor.dolby.hardware.dms@2.0-service', '0100755', 0, 2000, b'u:object_r:hal_dms_default_exec:s0\0'),
    ('etc/init/vendor.dolby.hardware.dms@2.0-service.rc', '0100644', 0, 0, b'u:object_r:vendor_configs_file:s0\0'),
    ('etc/dolby/dax-default.xml', '0100644', 0, 0, b'u:object_r:vendor_configs_file:s0\0'),
    ('lib64/libdapparamstorage.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/libdlbdsservice.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/libdlbpreg.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/libstagefright_foundation-v33.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/vendor.dolby.hardware.dms@2.0.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/vendor.dolby.hardware.dms@2.0-impl.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/soundfx/libswdap.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/soundfx/libdlbvol.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
    ('lib64/soundfx/libswgamedap.so', '0100644', 0, 0, b'u:object_r:vendor_file:s0\0'),
)


def _dbg(img: Path, cmd: str, write: bool = False) -> bytes:
    return sp.run(
        ['debugfs', *(['-w'] if write else []), '-R', cmd, str(img)],
        check=True,
        capture_output=True,
    ).stdout


def _expand_ext4(img: Path, extra_bytes: int) -> None:
    hdr = sp.run(['dumpe2fs', '-h', str(img)], check=True, capture_output=True, text=True).stdout
    if 'resize_inode' in hdr:
        sp.run(['tune2fs', '-O', '^resize_inode', str(img)], check=True, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    pad = (extra_bytes + 4095) & ~4095
    with img.open('r+b') as f:
        f.truncate(img.stat().st_size + pad)
    sp.run(['e2fsck', '-fy', str(img)], stdout=sp.DEVNULL, stderr=sp.DEVNULL, check=False)
    sp.run(['resize2fs', str(img)], check=True, capture_output=True)
    sp.run(['e2fsck', '-fy', str(img)], stdout=sp.DEVNULL, stderr=sp.DEVNULL, check=False)


def _ensure_dir(img: Path, vdir: str, label: bytes, work: Path) -> None:
    if b'Type: directory' in _dbg(img, 'stat ' + vdir):
        return
    parent = vdir.rsplit('/', 1)[0]
    if parent:
        _ensure_dir(img, parent, label, work)
    lbl = work / 'dir.lbl'
    lbl.write_bytes(label)
    _dbg(img, 'mkdir ' + vdir, True)
    _dbg(img, f'sif {vdir} mode 040755', True)
    _dbg(img, f'sif {vdir} uid 0', True)
    _dbg(img, f'sif {vdir} gid 2000', True)
    _dbg(img, f'ea_set -f {lbl} {vdir} security.selinux', True)


def _write_vendor_file(work: Path, img: Path, vpath: str, src: Path,
                       mode: str, uid: int, gid: int, label: bytes) -> None:
    parent = vpath.rsplit('/', 1)[0]
    if parent:
        dir_lbl = b'u:object_r:vendor_configs_file:s0\0' if parent.startswith('/etc/') else b'u:object_r:vendor_file:s0\0'
        _ensure_dir(img, parent, dir_lbl, work)
    if b'Inode:' in _dbg(img, 'stat ' + vpath):
        _dbg(img, 'rm ' + vpath, True)
    lbl = work / 'file.lbl'
    lbl.write_bytes(label)
    _dbg(img, f'write {src} {vpath}', True)
    _dbg(img, f'sif {vpath} mode {mode}', True)
    _dbg(img, f'sif {vpath} uid {uid}', True)
    _dbg(img, f'sif {vpath} gid {gid}', True)
    _dbg(img, f'ea_set -f {lbl} {vpath} security.selinux', True)
    if _dbg(img, 'cat ' + vpath) != src.read_bytes():
        raise ValueError(f'readback mismatch for {vpath}')


def patch_audio_effects_xml(xml_text: str) -> str:
    if '9d4921da-8225-4f29-aefa-39537a04bcaa' in xml_text:
        return xml_text
    if '    </libraries>\n' not in xml_text or '    </effects>\n' not in xml_text:
        raise ValueError('unexpected audio_effects.xml layout')
    xml_text = xml_text.replace('    </libraries>\n', DOLBY_LIBS_XML + '    </libraries>\n', 1)
    xml_text = xml_text.replace('    </effects>\n', DOLBY_EFFECTS_XML + '    </effects>\n', 1)
    return xml_text


def patch_dms_init_rc(rc_text: str) -> str:
    """Ensure existing /data/vendor/dolby/dax_sqlite3.db stays readable/writable by media across dirty flashes."""
    if 'chown media media /data/vendor/dolby/dax_sqlite3.db' in rc_text:
        return rc_text
    anchor = '    mkdir /data/vendor/dolby 0770 media media'
    if anchor not in rc_text:
        raise ValueError('unexpected vendor.dolby.hardware.dms@2.0-service.rc layout')
    fix = (
        anchor
        + '\n    chown media media /data/vendor/dolby/dax_sqlite3.db'
        + '\n    chmod 0660 /data/vendor/dolby/dax_sqlite3.db'
    )
    return rc_text.replace(anchor, fix, 1)


def bundle_dolby(work: Path, vendor_img: Path, donor_vendor_img: Path) -> None:
    """Extract software Dolby Atmos stack from donor vendor.img (EROFS) and install into m2392 vendor.img."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    ex_dir = work / 'donor_vendor_ex'
    ex_dir.mkdir(exist_ok=True)

    # Extract only the needed Dolby files from donor EROFS vendor.img using fsck.erofs --extract
    sp.run(['fsck.erofs', f'--extract={ex_dir}', str(donor_vendor_img)], check=True, capture_output=True)

    total_bytes = 0
    for rel, *_ in DONOR_DOLBY_FILES:
        src = ex_dir / rel
        if not src.is_file():
            raise FileNotFoundError(f'Missing donor Dolby file: {src}')
        total_bytes += src.stat().st_size

    _expand_ext4(vendor_img, total_bytes + (8 << 20))

    for rel, mode, uid, gid, label in DONOR_DOLBY_FILES:
        src = ex_dir / rel
        if rel == 'etc/init/vendor.dolby.hardware.dms@2.0-service.rc':
            patched_rc = work / 'vendor.dolby.hardware.dms@2.0-service.rc'
            patched_rc.write_text(patch_dms_init_rc(src.read_text(encoding='utf-8')), encoding='utf-8')
            src = patched_rc
        _write_vendor_file(work, vendor_img, '/' + rel, src, mode, uid, gid, label)

    vintf_src = work / 'vendor.dolby.hardware.dms@2.0-service.xml'
    vintf_src.write_bytes(DMS_VINTF_XML)
    _write_vendor_file(
        work,
        vendor_img,
        '/etc/vintf/manifest/vendor.dolby.hardware.dms@2.0-service.xml',
        vintf_src,
        '0100644',
        0,
        0,
        b'u:object_r:vendor_configs_file:s0\0',
    )

    ae_path = '/etc/audio/sku_kalama/audio_effects.xml'
    ae_old = _dbg(vendor_img, 'cat ' + ae_path).decode('utf-8')
    ae_new = patch_audio_effects_xml(ae_old).encode('utf-8')
    ae_src = work / 'audio_effects.xml'
    ae_src.write_bytes(ae_new)
    _write_vendor_file(
        work,
        vendor_img,
        ae_path,
        ae_src,
        '0100644',
        0,
        0,
        b'u:object_r:vendor_configs_file:s0\0',
    )

    sp.run(['e2fsck', '-fn', str(vendor_img)], check=True, stdout=sp.DEVNULL)
    print(f'Dolby Atmos SW DAP + DMS@2.0 bundled ({len(DONOR_DOLBY_FILES)} files, {total_bytes >> 10} KiB)', flush=True)
