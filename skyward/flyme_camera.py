"""Bundle original-signed Flyme XjCamera + ArcSoft identity shims + platform_app SELinux + hiddenapi whitelist."""
from pathlib import Path
import base64, hashlib, re, shutil, subprocess as sp, zipfile

ARCSOFT_LIBS = (
    'libArcFilter.so',
    'libamipengine.so',
    'libarcsoft_aiscene.so',
    'libarcsoft_aiscenedetection.so',
    'libarcsoft_back_panorama.so',
    'libarcsoft_bokeh.so',
    'libarcsoft_filter.so',
    'libarcsoft_panorama.so',
    'libarcsoft_pic_trace.so',
    'libarcsoft_pictrace.so',
    'libarcsoft_scbokeh_image.so',
    'libarcsoft_scbokeh_video.so',
)

EXTRA_FLYME_CAMERA_LIBS = (
    'libjni_offlinepostproc.so',
    'vendor.qti.hardware.camera.postproc-V1-ndk.so',
    'vendor.qti.hardware.camera.offlinecamera-V1-ndk.so',
    'vendor.qti.hardware.camera.offlinecamera-V2-ndk.so',
    'android.hardware.camera.device-V2-ndk.so',
    'android.hardware.camera.metadata-V2-ndk.so',
    'android.hardware.camera.common-V1-ndk.so',
)


def _dbg(img: Path, command: str, write: bool = False) -> bytes:
    return sp.run(['debugfs', *(['-w'] if write else []), '-R', command, img],
                  check=True, capture_output=True).stdout


def _expand_ext4(img: Path, extra_bytes: int) -> None:
    if extra_bytes <= 0:
        return
    with img.open('r+b') as f:
        f.truncate(img.stat().st_size + extra_bytes)
    sp.run(['resize2fs', img], check=True, capture_output=True)


def _replace_file_preserve_meta(work: Path, img: Path, path: str, data: bytes,
                                mode: str, uid: int = 0, gid: int = 0,
                                default_label: bytes = b'u:object_r:system_file:s0\0') -> None:
    tmp_data = work / ('file_' + hashlib.sha256(path.encode()).hexdigest()[:12])
    tmp_lbl = work / ('lbl_' + hashlib.sha256(path.encode()).hexdigest()[:12])
    tmp_data.write_bytes(data)
    existed = bool(_dbg(img, 'stat ' + path).strip())
    if existed:
        _dbg(img, f'ea_get -f {tmp_lbl} {path} security.selinux')
        if not tmp_lbl.exists() or tmp_lbl.stat().st_size == 0:
            tmp_lbl.write_bytes(default_label)
        _dbg(img, 'rm ' + path, True)
    else:
        tmp_lbl.write_bytes(default_label)
    _dbg(img, f'write {tmp_data} {path}', True)
    for field in (f'mode {mode}', f'uid {uid}', f'gid {gid}'):
        _dbg(img, f'sif {path} {field}', True)
    _dbg(img, f'ea_set -f {tmp_lbl} {path} security.selinux', True)
    assert hashlib.sha256(_dbg(img, 'cat ' + path)).digest() == hashlib.sha256(data).digest(), path


def _patch_vendor_camera_provider(work: Path, vendor_img: Path, cam_prop_so: Path) -> None:
    # 1. Install /vendor/lib64/libmeizu_cam_prop.so
    lib_dst = '/lib64/libmeizu_cam_prop.so'
    _replace_file_preserve_meta(
        work, vendor_img, lib_dst, cam_prop_so.read_bytes(),
        mode='0100644', uid=0, gid=0, default_label=b'u:object_r:vendor_file:s0\0',
    )

    # 2. patchelf --add-needed libmeizu_cam_prop.so on /vendor/bin/hw/vendor.qti.camera.provider-service_64
    prov_path = '/bin/hw/vendor.qti.camera.provider-service_64'
    orig_bin = _dbg(vendor_img, 'cat ' + prov_path)
    assert orig_bin, f'missing {prov_path} in vendor.img'
    prov_local = work / 'vendor.qti.camera.provider-service_64'
    prov_local.write_bytes(orig_bin)
    needed = sp.check_output(['readelf', '-d', str(prov_local)], text=True)
    if '[libmeizu_cam_prop.so]' not in needed:
        sp.run(['patchelf', '--page-size', '4096', '--add-needed', 'libmeizu_cam_prop.so', str(prov_local)], check=True)
    assert '[libmeizu_cam_prop.so]' in sp.check_output(['readelf', '-d', str(prov_local)], text=True)
    _replace_file_preserve_meta(
        work, vendor_img, prov_path, prov_local.read_bytes(),
        mode='0100755', uid=0, gid=2000,
        default_label=b'u:object_r:hal_camera_default_exec:s0\0',
    )

    # 3. Fix NULL-pointer dereference in /vendor/lib64/vd6281_camx.so STALS_Init():
    #    When /dev/vd6281 is absent, mainRoutine() passes pClient=NULL (x1=0) and
    #    STALS_Init() dereferences [x1] at 0xaa0c, crashing vendor.qti.camera.provider.
    #    Replace the free NOP at 0xa990 (right after `cbz x2, 0xa9bc`) with `cbz x1, 0xa9bc`
    #    so STALS_Init() returns STALS_ERROR_INVALID_PARAMS (1) cleanly.
    vd_path = '/lib64/vd6281_camx.so'
    vd_data = bytearray(_dbg(vendor_img, 'cat ' + vd_path))
    assert len(vd_data) > 0xa994, f'Unexpected {vd_path} size: {len(vd_data)}'
    assert bytes(vd_data[0xa98c:0xa990]) == b'\x82\x01\x00\xb4', f'Unexpected insn at 0xa98c in {vd_path}'
    if bytes(vd_data[0xa990:0xa994]) != b'\x61\x01\x00\xb4':
        assert bytes(vd_data[0xa990:0xa994]) == b'\x1f\x20\x03\xd5', f'Unexpected insn at 0xa990 in {vd_path}'
        vd_data[0xa990:0xa994] = b'\x61\x01\x00\xb4'
        _replace_file_preserve_meta(
            work, vendor_img, vd_path, bytes(vd_data),
            mode='0100644', uid=0, gid=0, default_label=b'u:object_r:vendor_file:s0\0',
        )
        print('patched /vendor/lib64/vd6281_camx.so STALS_Init NULL pClient guard', flush=True)

    # 4. Register OfflinePostProc AIDL service + widecamera props + platform_app client rule
    from radio import append_vendor_text
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_service_contexts',
        b'\nvendor.qti.hardware.camera.postproc.IPostProcService/camerapostprocservice u:object_r:hal_camera_service:s0\n',
    )
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_property_contexts',
        b'\npersist.vendor.widecamera. u:object_r:vendor_camera_prop:s0\n',
    )
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_file_contexts',
        b'\n/dev/vd6281(_spi)? u:object_r:video_device:s0\n',
    )
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_sepolicy.cil',
        (
            b'\n(allow platform_app_202504 hal_camera_service_202504 (service_manager (find)))\n'
            b'(allow platform_app_202504 hal_camera_default (binder (call transfer)))\n'
            b'(allow hal_camera_default platform_app_202504 (binder (call transfer)))\n'
        ),
    )


def _patch_system_ext_camera_seapp(work: Path, sysext_img: Path, apk: Path) -> None:
    pem_out = sp.check_output(['keytool', '-printcert', '-jarfile', str(apk), '-rfc'], text=True)
    blocks = re.findall(r'-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----', pem_out, re.S)
    assert blocks, f'No signing certificate found in {apk}'
    cert_hex = base64.b64decode(''.join(blocks[0].split())).hex()

    mac_path = '/etc/selinux/system_ext_mac_permissions.xml'
    seapp_path = '/etc/selinux/system_ext_seapp_contexts'
    mac_txt = _dbg(sysext_img, 'cat ' + mac_path).decode('utf-8')
    seapp_txt = _dbg(sysext_img, 'cat ' + seapp_path).decode('utf-8')

    entry = f'<signer signature="{cert_hex}"><package name="com.flyme.bxcamera"><seinfo value="meizu_camera"/></package></signer>'
    if entry not in mac_txt:
        assert '</policy>' in mac_txt, f'Unexpected format in {mac_path}'
        mac_txt = mac_txt.replace('</policy>', entry + '</policy>', 1)

    seapp_line = 'user=_app seinfo=meizu_camera name=com.flyme.bxcamera domain=platform_app type=app_data_file levelFrom=user'
    if seapp_line not in seapp_txt:
        if not seapp_txt.endswith('\n'):
            seapp_txt += '\n'
        seapp_txt += seapp_line + '\n'

    _expand_ext4(sysext_img, 4 << 20)
    _replace_file_preserve_meta(work, sysext_img, mac_path, mac_txt.encode('utf-8'), mode='0100644')
    _replace_file_preserve_meta(work, sysext_img, seapp_path, seapp_txt.encode('utf-8'), mode='0100644')

    # Replace stock OplusCamera so Flyme XjCamera is the single system camera
    for stale in (
        '/priv-app/OplusCamera/OplusCamera.apk',
        '/priv-app/OplusCamera',
        '/etc/init/init.oplus.camera.system_ext.rc',
        '/etc/default-permissions/oplus_camera_default_grant_permissions_list.xml',
    ):
        st = _dbg(sysext_img, 'stat ' + stale).strip()
        if not st:
            continue
        cmd = 'rmdir ' + stale if b'Type: directory' in st else 'rm ' + stale
        _dbg(sysext_img, cmd, True)

    sp.run(['e2fsck', '-fn', sysext_img], check=True, stdout=sp.DEVNULL)
    print(f'camera SELinux seinfo=meizu_camera -> platform_app verified & OplusCamera removed (cert={cert_hex[:16]}...)', flush=True)


def bundle_camera(work: Path, system_img: Path, flyme: Path,
                  vendor_img: Path | None = None,
                  sysext_img: Path | None = None,
                  cam_prop_so: Path | None = None) -> None:
    work.mkdir(parents=True, exist_ok=True)
    apk = flyme / 'app/XjCamera/XjCamera.apk'
    dest = '/system/app/XjCamera'
    files = {dest + '/XjCamera.apk': apk}

    arc_dir = work / 'arc_libs'
    arc_dir.mkdir()
    with zipfile.ZipFile(apk) as z:
        for entry in z.namelist():
            if entry.startswith('lib/arm64-v8a/') and entry.endswith('.so'):
                name = Path(entry).name
                assert entry == 'lib/arm64-v8a/' + name
                f = arc_dir / name
                f.write_bytes(z.read(entry))
                files[dest + '/lib/arm64/' + name] = f

    for n in EXTRA_FLYME_CAMERA_LIBS:
        files[dest + '/lib/arm64/' + n] = flyme / 'lib64' / n

    if cam_prop_so is not None:
        assert cam_prop_so.is_file(), f'Missing {cam_prop_so}'
        shim_copy = arc_dir / 'libmeizu_cam_prop.so'
        shutil.copyfile(cam_prop_so, shim_copy)
        files[dest + '/lib/arm64/libmeizu_cam_prop.so'] = shim_copy
        patched_arc = 0
        for arc_name in ARCSOFT_LIBS:
            arc_file = arc_dir / arc_name
            if not arc_file.is_file():
                continue
            needed = sp.check_output(['readelf', '-d', str(arc_file)], text=True)
            if '[libmeizu_cam_prop.so]' not in needed:
                sp.run(['patchelf', '--page-size', '4096', '--add-needed', 'libmeizu_cam_prop.so', str(arc_file)], check=True)
                patched_arc += 1
        print(f'camera ArcSoft libs linked with libmeizu_cam_prop.so: {patched_arc}', flush=True)

    assert not _dbg(system_img, 'stat ' + dest).strip()
    _expand_ext4(system_img, sum(x.stat().st_size for x in files.values()) + (16 << 20))
    label = work / 'label'
    label.write_bytes(b'u:object_r:system_file:s0\0')

    def attrs(path: str, mode: str) -> None:
        _dbg(system_img, 'sif ' + path + ' mode ' + mode, True)
        _dbg(system_img, f'ea_set -f {label} {path} security.selinux', True)
        assert b'system_file' in _dbg(system_img, 'ea_list ' + path)

    for path in (dest, dest + '/lib', dest + '/lib/arm64'):
        _dbg(system_img, 'mkdir ' + path, True)
        attrs(path, '040755')
    for path, src in files.items():
        _dbg(system_img, f'write {src} {path}', True)
        attrs(path, '0100644')
        assert hashlib.sha256(_dbg(system_img, 'cat ' + path)).digest() == hashlib.sha256(src.read_bytes()).digest()

    # Exempt com.flyme.bxcamera (and Flyme Wallet packages) from hidden-API blacklist
    wl_path = '/system/etc/sysconfig/hiddenapi-package-whitelist.xml'
    wl_txt = _dbg(system_img, 'cat ' + wl_path).decode('utf-8')
    wl_pkgs = (
        'com.flyme.bxcamera',
        'com.meizu.mznfcpay',
        'com.unionpay.tsmservice',
        'com.flyme.smartcard',
        'com.meizu.account',
        'com.meizu.account.pay',
    )
    additions = []
    for pkg in wl_pkgs:
        if f'package="{pkg}"' not in wl_txt:
            additions.append(f'  <hidden-api-whitelisted-app package="{pkg}" />\n')
    if additions:
        assert '</config>' in wl_txt, f'Unexpected format in {wl_path}'
        wl_txt = wl_txt.replace('</config>', ''.join(additions) + '</config>', 1)
        _replace_file_preserve_meta(work, system_img, wl_path, wl_txt.encode('utf-8'), mode='0100644')

    sp.run(['e2fsck', '-fn', system_img], check=True, stdout=sp.DEVNULL)

    if vendor_img is not None and cam_prop_so is not None:
        _patch_vendor_camera_provider(work, vendor_img, cam_prop_so)
        sp.run(['e2fsck', '-fn', vendor_img], check=True, stdout=sp.DEVNULL)
        print('vendor camera provider linked with libmeizu_cam_prop.so', flush=True)

    if sysext_img is not None:
        _patch_system_ext_camera_seapp(work, sysext_img, apk)

    print('camera app files & shims verified:', len(files), flush=True)
