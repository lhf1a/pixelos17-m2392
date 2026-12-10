"""Port Flyme 12.5.1 Wallet & NFC/eSE stack (MeizuPay, UPTsmService, SmartCard, MzAccount, MzPay) to PixelOS 17."""
from pathlib import Path
import hashlib, os, re, shutil, struct, subprocess as sp, sys, zipfile

HERE = Path(__file__).resolve().parent
ANDROID_JAR = Path(os.environ.get(
    'ANDROID_PLATFORM_JAR',
    '/home/kanoyami/nte-ue-gradle/sdk/platforms/android-35/android.jar',
))
BUILD_TOOLS = Path(os.environ.get(
    'ANDROID_BUILD_TOOLS',
    '/home/kanoyami/nte-ue-gradle/sdk/build-tools/35.0.1',
))
D8_BIN = str(BUILD_TOOLS / 'd8')
ZIPALIGN_BIN = str(BUILD_TOOLS / 'zipalign')

FLYME_SE_CLASSES = (
    'com/android/se/Visitor.smali',
    'com/android/se/VistorList.smali',
    'com/android/se/MzEseAccess.smali',
    'com/android/se/visitors/Meizu.smali',
    'com/android/se/visitors/Dcep.smali',
    'com/android/se/visitors/Tms.smali',
)

WALLET_APPS = (
    ('MzApp/MeizuPay/MeizuPay.apk', '/system/priv-app/MeizuPay'),
    ('app/MzAccount/MzAccount.apk', '/system/app/MzAccount'),
    ('app/MzPay/MzPay.apk', '/system/app/MzPay'),
    ('app/SmartCard/SmartCard.apk', '/system/app/SmartCard'),
    ('app/UPTsmService/UPTsmService.apk', '/system/app/UPTsmService'),
)

WALLET_LIBS64 = (
    'libuptsmaddon.so',
    'libuptsmservice.so',
    'libupstatesec.so',
    'libxdjacrypto.so',
    'libsnowballNxpNfc.so',
    'libcom_meizu_mznfcpay_security.so',
    'libeidjni.so',
)

NXP_NFC_NQ_XML = b'''<?xml version="1.0" encoding="utf-8"?>
<permissions>
    <library name="com.nxp.nfc.nq"
        file="/system/framework/com.nxp.nfc.nq.jar" />
</permissions>
'''

IFAA_VINTF_XML = b'''<manifest version="1.0" type="device">
    <hal format="hidl">
        <name>vendor.meizu.hardware.ifaa</name>
        <transport>hwbinder</transport>
        <version>1.0</version>
        <interface>
            <name>IIFAADaemon</name>
            <instance>default</instance>
        </interface>
    </hal>
</manifest>
'''

GOODIX_TS_KL = b'''# Meizu 20 INFINITY (m2392) Goodix touch panel keylayout
# Maps Goodix low-power FOD gesture scanCode 0x272 (626) so PhoneWindowManager
# intercepts AOD fingerprint press/release directly without waking first.
key 116   POWER
key 143   WAKEUP
key 626   F12
'''


def _dex_defined_classes(dex_bytes: bytes) -> set[bytes]:
    str_cnt, str_off, typ_cnt, typ_off = struct.unpack_from('<IIII', dex_bytes, 56)
    cls_cnt, cls_off = struct.unpack_from('<II', dex_bytes, 96)
    defined: set[bytes] = set()
    for i in range(cls_cnt):
        cls_idx = struct.unpack_from('<I', dex_bytes, cls_off + i * 32)[0]
        if cls_idx >= typ_cnt:
            continue
        desc_idx = struct.unpack_from('<I', dex_bytes, typ_off + cls_idx * 4)[0]
        if desc_idx >= str_cnt:
            continue
        s_off = struct.unpack_from('<I', dex_bytes, str_off + desc_idx * 4)[0]
        # Skip ULEB128 utf16_size prefix
        p = s_off
        while dex_bytes[p] & 0x80:
            p += 1
        p += 1
        end = dex_bytes.find(b'\x00', p)
        if end != -1:
            defined.add(dex_bytes[p:end])
    return defined


def _dbg(img: Path, command: str, write: bool = False) -> bytes:
    return sp.run(['debugfs', *(['-w'] if write else []), '-R', command, img],
                  check=True, capture_output=True).stdout


def _expand_ext4(img: Path, extra_bytes: int) -> None:
    if extra_bytes <= 0:
        return
    with img.open('r+b') as f:
        f.truncate(img.stat().st_size + extra_bytes)
    sp.run(['resize2fs', img], check=True, capture_output=True)


def _mkdir_p(img: Path, path: str, label_file: Path) -> None:
    parts = [p for p in path.split('/') if p]
    cur = ''
    for p in parts:
        cur += '/' + p
        if not _dbg(img, 'stat ' + cur).strip():
            _dbg(img, 'mkdir ' + cur, True)
            _dbg(img, f'sif {cur} mode 040755', True)
            _dbg(img, f'ea_set -f {label_file} {cur} security.selinux', True)


def _write_file(work: Path, img: Path, path: str, data: bytes,
                label_file: Path, mode: str = '0100644', preserve_label: bool = False) -> None:
    tmp_data = work / ('w_' + hashlib.sha256(path.encode()).hexdigest()[:12])
    tmp_data.write_bytes(data)
    use_lbl = label_file
    if _dbg(img, 'stat ' + path).strip():
        if preserve_label:
            saved_lbl = work / ('l_' + hashlib.sha256(path.encode()).hexdigest()[:12])
            _dbg(img, f'ea_get -f {saved_lbl} {path} security.selinux')
            if saved_lbl.exists() and saved_lbl.stat().st_size > 0:
                use_lbl = saved_lbl
        _dbg(img, 'rm ' + path, True)
    _dbg(img, f'write {tmp_data} {path}', True)
    _dbg(img, f'sif {path} mode {mode}', True)
    _dbg(img, f'ea_set -f {use_lbl} {path} security.selinux', True)
    assert hashlib.sha256(_dbg(img, 'cat ' + path)).digest() == hashlib.sha256(data).digest(), path


def _rm_if_exists(img: Path, path: str) -> bool:
    st = _dbg(img, 'stat ' + path)
    if not st.strip():
        return False
    if b'Type: directory' in st:
        _dbg(img, 'rmdir ' + path, True)
    else:
        _dbg(img, 'rm ' + path, True)
    return True


def compile_java_to_dex(java_srcs: list[Path], work_dir: Path) -> Path:
    cls_dir = work_dir / 'classes'
    dex_dir = work_dir / 'dex'
    cls_dir.mkdir(parents=True, exist_ok=True)
    dex_dir.mkdir(parents=True, exist_ok=True)
    sp.run(['javac', '--release', '17', '-cp', str(ANDROID_JAR), '-d', str(cls_dir),
            *[str(s) for s in java_srcs]], check=True)
    class_files = sorted(str(p) for p in cls_dir.rglob('*.class'))
    assert class_files, f'No .class files produced from {java_srcs}'
    sp.run([D8_BIN, '--min-api', '33', '--lib', str(ANDROID_JAR), '--output', str(dex_dir),
            *class_files], check=True)
    dex_path = dex_dir / 'classes.dex'
    assert dex_path.is_file()
    return dex_path


def build_brand_compat_jar(wallet_src_dir: Path, work: Path, out_jar: Path) -> None:
    srcs = [
        wallet_src_dir / name for name in (
            'MeizuAppComponentFactory.java',
            'BuildExt.java',
            'ContextExt.java',
            'FlymeFeature.java',
            'IDeviceStateService.java',
            'DeviceStateManager.java',
            'MzTelephonyManager.java',
        )
    ]
    dex_path = compile_java_to_dex(srcs, work / 'brand_compat')
    raw_jar = work / 'brand_raw.jar'
    with zipfile.ZipFile(raw_jar, 'w') as zout:
        zi = zipfile.ZipInfo('classes.dex', date_time=(2009, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_STORED
        zout.writestr(zi, dex_path.read_bytes())
    sp.run([ZIPALIGN_BIN, '-f', '-p', '4', str(raw_jar), str(out_jar)], check=True)


def build_patched_nxp_nq_jar(flyme_nq_jar: Path, work: Path, out_jar: Path, dex_api_fn) -> None:
    nq_work = work / 'nxp_nq'
    nq_work.mkdir(parents=True, exist_ok=True)
    bridge_dex = compile_java_to_dex([HERE / 'PixelNxpNfcAdapterBridge.java'], nq_work / 'bridge')

    orig_dex = nq_work / 'orig_classes.dex'
    with zipfile.ZipFile(flyme_nq_jar, 'r') as zin:
        orig_dex.write_bytes(zin.read('classes.dex'))
    api = dex_api_fn(str(orig_dex))
    smali_dir = nq_work / 'smali'
    sp.run(['baksmali', 'd', '-a', str(api), str(orig_dex), '-o', str(smali_dir)], check=True)

    adapter_smali = smali_dir / 'com/nxp/nfc/NxpNfcAdapter.smali'
    text = adapter_smali.read_text(encoding='utf-8')
    pat = re.compile(
        r'\.method public static getNxpNfcAdapterInterface\(\)Lcom/nxp/nfc/INxpNfcAdapter;\n.*?\.end method',
        re.S,
    )
    replacement = (
        '.method public static getNxpNfcAdapterInterface()Lcom/nxp/nfc/INxpNfcAdapter;\n'
        '    .registers 2\n'
        '\n'
        '    sget-object v0, Lcom/nxp/nfc/NxpNfcAdapter;->sService:Landroid/nfc/INfcAdapter;\n'
        '\n'
        '    if-eqz v0, :cond_11\n'
        '\n'
        '    invoke-static {v0}, Lcom/nxp/nfc/PixelNxpNfcAdapterBridge;->getOrCreate(Ljava/lang/Object;)Landroid/os/IBinder;\n'
        '\n'
        '    move-result-object v0\n'
        '\n'
        '    invoke-static {v0}, Lcom/nxp/nfc/INxpNfcAdapter$Stub;->asInterface(Landroid/os/IBinder;)Lcom/nxp/nfc/INxpNfcAdapter;\n'
        '\n'
        '    move-result-object v0\n'
        '\n'
        '    return-object v0\n'
        '\n'
        '    :cond_11\n'
        '    new-instance v0, Ljava/lang/UnsupportedOperationException;\n'
        '\n'
        '    const-string v1, "You need a reference from NfcAdapter to use the NXP NFC APIs"\n'
        '\n'
        '    invoke-direct {v0, v1}, Ljava/lang/UnsupportedOperationException;-><init>(Ljava/lang/String;)V\n'
        '\n'
        '    throw v0\n'
        '.end method'
    )
    new_text, count = pat.subn(lambda _m: replacement, text)
    assert count == 1, f'Expected 1 getNxpNfcAdapterInterface in NxpNfcAdapter.smali, found {count}'
    adapter_smali.write_text(new_text, encoding='utf-8')

    patched_dex = nq_work / 'patched_classes.dex'
    sp.run(['smali', 'a', '-a', str(api), str(smali_dir), '-o', str(patched_dex)], check=True)

    raw_jar = nq_work / 'raw.jar'
    with zipfile.ZipFile(flyme_nq_jar, 'r') as zin, zipfile.ZipFile(raw_jar, 'w') as zout:
        for item in zin.infolist():
            if item.filename in ('classes.dex', 'classes2.dex'):
                continue
            zi = zipfile.ZipInfo(item.filename, date_time=(2009, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zout.writestr(zi, zin.read(item.filename))
        for name, path in (('classes.dex', patched_dex), ('classes2.dex', bridge_dex)):
            zi = zipfile.ZipInfo(name, date_time=(2009, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zout.writestr(zi, path.read_bytes())
    sp.run([ZIPALIGN_BIN, '-f', '-p', '4', str(raw_jar), str(out_jar)], check=True)


def patch_pixel17_services_jar(services_jar: Path, wallet_src_dir: Path, work: Path,
                               out_jar: Path, dex_api_fn) -> None:
    svc_work = work / 'services_patch'
    svc_work.mkdir(parents=True, exist_ok=True)
    helper_dex = compile_java_to_dex(
        [
            wallet_src_dir / 'MeizuCompatHelper.java',
            wallet_src_dir / 'MeizuDeviceStateService.java',
            HERE / 'MeizuUdfpsHelper.java',
        ],
        svc_work / 'helper',
    )

    with zipfile.ZipFile(services_jar, 'r') as zin:
        dex_names = sorted(n for n in zin.namelist() if re.fullmatch(r'classes\d*\.dex', n))
        pm_dex = ss_dex = bc_dex = udfps_dex = cb_dex = dmd_dex = pwm_dex = fac_dex = None
        for n in dex_names:
            d = zin.read(n)
            defined = _dex_defined_classes(d)
            if b'Lcom/android/server/pm/ScanPackageUtils;' in defined:
                assert b'Lcom/android/server/pm/InstallPackageHelper;' in defined
                pm_dex = n
            if b'Lcom/android/server/SystemServer;' in defined:
                ss_dex = n
            if b'Lcom/android/server/am/BroadcastController;' in defined:
                bc_dex = n
            if b'Lcom/android/server/biometrics/sensors/fingerprint/UdfpsHelper;' in defined:
                udfps_dex = n
            if b'Lcom/android/server/biometrics/sensors/fingerprint/hidl/HidlToAidlCallbackConverter;' in defined:
                cb_dex = n
            if b'Lcom/android/server/display/mode/DisplayModeDirector$BrightnessObserver;' in defined:
                dmd_dex = n
            if b'Lcom/android/server/policy/PhoneWindowManager;' in defined:
                pwm_dex = n
            if b'Lcom/android/server/biometrics/sensors/fingerprint/aidl/FingerprintAuthenticationClient;' in defined:
                fac_dex = n
        assert pm_dex and ss_dex and bc_dex and udfps_dex and cb_dex and dmd_dex and pwm_dex and fac_dex, (
            pm_dex, ss_dex, bc_dex, udfps_dex, cb_dex, dmd_dex, pwm_dex, fac_dex
        )
        targets = sorted({pm_dex, ss_dex, bc_dex, udfps_dex, cb_dex, dmd_dex, pwm_dex, fac_dex})
        orig_dex = {}
        for dn in targets:
            p = svc_work / f'orig_{dn}'
            p.write_bytes(zin.read(dn))
            orig_dex[dn] = p

    next_idx = max(1 if n == 'classes.dex' else int(n[7:-4]) for n in dex_names) + 1
    extra_dex_name = f'classes{next_idx}.dex'
    replacements = {extra_dex_name: helper_dex}

    for dn in targets:
        api = dex_api_fn(str(orig_dex[dn]))
        smali_dir = svc_work / f'smali_{dn}'
        sp.run(['baksmali', 'd', '-a', str(api), str(orig_dex[dn]), '-o', str(smali_dir)], check=True)

        if dn == pm_dex:
            # 1. ScanPackageUtils.collectCertificatesLI + applyPolicy
            spu = smali_dir / 'com/android/server/pm/ScanPackageUtils.smali'
            txt = spu.read_text(encoding='utf-8')
            pat_cert = re.compile(
                r'([ \t]*)(invoke-static \{([vp]\d+), ([vp]\d+), ([vp]\d+)\}, '
                r'Lcom/android/internal/pm/pkg/parsing/ParsingPackageUtils;->getSigningDetails\('
                r'Landroid/content/pm/parsing/result/ParseInput;'
                r'Lcom/android/internal/pm/parsing/pkg/ParsedPackage;Z\)'
                r'Landroid/content/pm/parsing/result/ParseResult;\n)'
            )
            txt, cnt = pat_cert.subn(
                lambda m: (
                    f'{m.group(1)}invoke-static {{{m.group(4)}, {m.group(5)}}}, '
                    f'Lcom/meizu/server/MeizuCompatHelper;->maybeSkipVerify(Ljava/lang/Object;Z)Z\n\n'
                    f'{m.group(1)}move-result {m.group(5)}\n\n'
                    f'{m.group(1)}{m.group(2)}'
                ),
                txt,
            )
            assert cnt == 1, f'Expected 1 getSigningDetails in ScanPackageUtils.smali, found {cnt}'

            pol_anchor = (
                '    invoke-static {p0, v0, p3}, '
                'Lcom/android/server/pm/parsing/library/PackageBackwardCompatibility;->modifySharedLibraries('
                'Lcom/android/internal/pm/parsing/pkg/ParsedPackage;ZZ)V\n'
            )
            assert txt.count(pol_anchor) == 1, f'Expected 1 applyPolicy anchor in ScanPackageUtils.smali'
            txt = txt.replace(
                pol_anchor,
                pol_anchor + '\n    invoke-static {p0}, Lcom/meizu/server/MeizuCompatHelper;->applyPackageCompat(Ljava/lang/Object;)V\n',
                1,
            )
            spu.write_text(txt, encoding='utf-8')

            # 2. InstallPackageHelper (2 getSigningDetails sites)
            iph = smali_dir / 'com/android/server/pm/InstallPackageHelper.smali'
            txt = iph.read_text(encoding='utf-8')
            txt, cnt = pat_cert.subn(
                lambda m: (
                    f'{m.group(1)}invoke-static {{{m.group(4)}, {m.group(5)}}}, '
                    f'Lcom/meizu/server/MeizuCompatHelper;->maybeSkipVerify(Ljava/lang/Object;Z)Z\n\n'
                    f'{m.group(1)}move-result {m.group(5)}\n\n'
                    f'{m.group(1)}{m.group(2)}'
                ),
                txt,
            )
            assert cnt == 2, f'Expected 2 getSigningDetails in InstallPackageHelper.smali, found {cnt}'
            iph.write_text(txt, encoding='utf-8')

        if dn == ss_dex:
            ss = smali_dir / 'com/android/server/SystemServer.smali'
            txt = ss.read_text(encoding='utf-8')
            pat_ss = re.compile(
                r'([ \t]*const-string v0, "StartSecurityStateManagerService"\n.*?'
                r'new-instance ([vp]\d+), Lcom/android/server/SecurityStateManagerService;\n\n'
                r'[ \t]*invoke-direct \{\2, ([vp]\d+)\}, Lcom/android/server/SecurityStateManagerService;-><init>\(Landroid/content/Context;\)V\n.*?'
                r'invoke-virtual \{v2\}, L(?:android/util/TimingsTraceLog|com/android/server/utils/TimingsTraceAndSlog);->traceEnd\(\)V\n)',
                re.S,
            )
            matches = list(pat_ss.finditer(txt))
            assert len(matches) == 1, f'Expected 1 StartSecurityStateManagerService block, found {len(matches)}'
            ctx_reg = matches[0].group(3)
            inject = (
                f'\n    invoke-static {{{ctx_reg}}}, Lcom/meizu/server/MeizuCompatHelper;->registerDeviceStateService(Landroid/content/Context;)V\n\n'
                f'    invoke-static {{{ctx_reg}}}, Lcom/meizu/server/MeizuUdfpsHelper;->init(Landroid/content/Context;)V\n'
            )
            txt = txt[:matches[0].end()] + inject + txt[matches[0].end():]
            ss.write_text(txt, encoding='utf-8')

        if dn == bc_dex:
            bc = smali_dir / 'com/android/server/am/BroadcastController.smali'
            txt = bc.read_text(encoding='utf-8')
            pat_bc = re.compile(
                r'([ \t]*const-wide/32 ([vp]\d+), 0x99ae1c7\n\n'
                r'(?:[ \t]*\.line \d+\n)?'
                r'[ \t]*invoke-static \{\2, ([vp]\d+), ([vp]\d+)\}, Landroid/app/compat/CompatChanges;->isChangeEnabled\(JI\)Z\n\n'
                r'[ \t]*move-result ([vp]\d+)\n)'
            )
            matches = list(pat_bc.finditer(txt))
            assert len(matches) == 1, f'Expected 1 0x99ae1c7 anchor in BroadcastController.smali, found {len(matches)}'
            m = matches[0]
            res_reg = m.group(5)
            # Confirm v3 is the callerPackage string used in the SecurityException right below
            after_chunk = txt[m.end():m.end() + 1400]
            assert 'invoke-static {v3, v0},' in after_chunk, 'Unexpected callerPackage register in BroadcastController'
            inject = (
                f'\n    invoke-static {{v3, {res_reg}}}, '
                f'Lcom/meizu/server/MeizuCompatHelper;->shouldRequireExplicitReceiverExport(Ljava/lang/String;Z)Z\n\n'
                f'    move-result {res_reg}\n'
            )
            txt = txt[:m.end()] + inject + txt[m.end():]
            bc.write_text(txt, encoding='utf-8')

        if dn == udfps_dex:
            uh = smali_dir / 'com/android/server/biometrics/sensors/fingerprint/UdfpsHelper.smali'
            txt = uh.read_text(encoding='utf-8')
            down_anchor = (
                '    const-string/jumbo p0, "onFingerDown | failed to cast the HIDL to V2_3"\n\n'
                '    invoke-static {v0, p0}, Landroid/util/Slog;->v(Ljava/lang/String;Ljava/lang/String;)I\n\n'
                '    return-void\n'
            )
            down_repl = (
                '    invoke-static {}, Lcom/meizu/server/MeizuUdfpsHelper;->onFingerDown()V\n\n'
                '    return-void\n'
            )
            assert txt.count(down_anchor) == 1, 'Expected 1 UdfpsHelper.onFingerDown anchor'
            txt = txt.replace(down_anchor, down_repl, 1)

            up_anchor = (
                '    const-string/jumbo p0, "onFingerUp | failed to cast the HIDL to V2_3"\n\n'
                '    invoke-static {v0, p0}, Landroid/util/Slog;->v(Ljava/lang/String;Ljava/lang/String;)I\n\n'
                '    return-void\n'
            )
            up_repl = (
                '    invoke-static {}, Lcom/meizu/server/MeizuUdfpsHelper;->onFingerUp()V\n\n'
                '    return-void\n'
            )
            assert txt.count(up_anchor) == 1, 'Expected 1 UdfpsHelper.onFingerUp anchor'
            txt = txt.replace(up_anchor, up_repl, 1)
            uh.write_text(txt, encoding='utf-8')

        if dn == cb_dex:
            cb = smali_dir / 'com/android/server/biometrics/sensors/fingerprint/hidl/HidlToAidlCallbackConverter.smali'
            txt = cb.read_text(encoding='utf-8')
            cb_anchor = (
                '    iget-object p0, p0, Lcom/android/server/biometrics/sensors/fingerprint/hidl/HidlToAidlCallbackConverter;->mAidlResponseHandler:Lcom/android/server/biometrics/sensors/fingerprint/aidl/AidlResponseHandler;\n\n'
                '    invoke-virtual {p0, p3, p4}, Lcom/android/server/biometrics/sensors/fingerprint/aidl/AidlResponseHandler;->onAcquired(II)V\n'
            )
            cb_repl = (
                '    iget-object p0, p0, Lcom/android/server/biometrics/sensors/fingerprint/hidl/HidlToAidlCallbackConverter;->mAidlResponseHandler:Lcom/android/server/biometrics/sensors/fingerprint/aidl/AidlResponseHandler;\n\n'
                '    invoke-static {p0, p3, p4}, Lcom/meizu/server/MeizuUdfpsHelper;->onHidlAcquired(Ljava/lang/Object;II)V\n'
            )
            assert txt.count(cb_anchor) == 1, 'Expected 1 HidlToAidlCallbackConverter.onAcquired_2_2 anchor'
            txt = txt.replace(cb_anchor, cb_repl, 1)

            # Hook onAuthenticated -> release HBM immediately on match or non-match
            pat_auth = re.compile(
                r'(\.method public onAuthenticated\(JIILjava/util/ArrayList;\)V\n'
                r'[ \t]*\.registers \d+\n\n)'
            )
            txt, cnt = pat_auth.subn(
                r'\1    invoke-static {p3}, Lcom/meizu/server/MeizuUdfpsHelper;->onHidlAuthenticated(I)V\n\n',
                txt,
            )
            assert cnt == 1, f'Expected 1 HidlToAidlCallbackConverter.onAuthenticated anchor, found {cnt}'

            # Hook onEnrollResult -> release HBM immediately after each enrollment capture
            pat_enroll = re.compile(
                r'(\.method public onEnrollResult\(JIII\)V\n'
                r'[ \t]*\.registers \d+\n\n)'
            )
            txt, cnt = pat_enroll.subn(
                r'\1    invoke-static {p5}, Lcom/meizu/server/MeizuUdfpsHelper;->onHidlEnrollResult(I)V\n\n',
                txt,
            )
            assert cnt == 1, f'Expected 1 HidlToAidlCallbackConverter.onEnrollResult anchor, found {cnt}'

            # Hook onError -> release HBM immediately on cancel/lockout/error
            pat_err = re.compile(
                r'(\.method public onError\(JII\)V\n'
                r'[ \t]*\.registers \d+\n\n)'
            )
            txt, cnt = pat_err.subn(
                r'\1    invoke-static {p3}, Lcom/meizu/server/MeizuUdfpsHelper;->onHidlError(I)V\n\n',
                txt,
            )
            assert cnt == 1, f'Expected 1 HidlToAidlCallbackConverter.onError anchor, found {cnt}'
            cb.write_text(txt, encoding='utf-8')

        if dn == dmd_dex:
            bo = smali_dir / 'com/android/server/display/mode/DisplayModeDirector$BrightnessObserver.smali'
            txt = bo.read_text(encoding='utf-8')
            pat_dmd = re.compile(
                r'([ \t]*iput p1, p0, Lcom/android/server/display/mode/DisplayModeDirector\$BrightnessObserver;->mDefaultDisplayState:I\n\n'
                r'(?:[ \t]*\.line \d+\n)?'
                r'[ \t]*invoke-virtual \{p0\}, Lcom/android/server/display/mode/DisplayModeDirector\$BrightnessObserver;->updateSensorStatus\(\)V\n)'
            )
            matches = list(pat_dmd.finditer(txt))
            assert len(matches) == 1, f'Expected 1 setDefaultDisplayState anchor in BrightnessObserver.smali, found {len(matches)}'
            inject = (
                '\n    iget-object v0, p0, Lcom/android/server/display/mode/DisplayModeDirector$BrightnessObserver;->this$0:Lcom/android/server/display/mode/DisplayModeDirector;\n\n'
                '    invoke-static {v0, p1}, Lcom/meizu/server/MeizuUdfpsHelper;->onDefaultDisplayStateChanged(Ljava/lang/Object;I)V\n'
            )
            txt = txt[:matches[0].end()] + inject + txt[matches[0].end():]
            bo.write_text(txt, encoding='utf-8')

        if dn == pwm_dex:
            pwm = smali_dir / 'com/android/server/policy/PhoneWindowManager.smali'
            txt = pwm.read_text(encoding='utf-8')
            pat_pwm = re.compile(
                r'(\.method public interceptKeyBeforeQueueing\(Landroid/view/KeyEvent;I\)I\n'
                r'[ \t]*\.registers \d+\n\n)'
            )
            txt, cnt = pat_pwm.subn(
                r'\1'
                '    invoke-static/range {p1 .. p1}, Lcom/meizu/server/MeizuUdfpsHelper;->interceptFodKey(Landroid/view/KeyEvent;)Z\n\n'
                '    move-result v0\n\n'
                '    if-eqz v0, :cond_meizu_not_fod\n\n'
                '    const/4 v0, 0x0\n\n'
                '    return v0\n\n'
                '    :cond_meizu_not_fod\n',
                txt,
            )
            assert cnt == 1, f'Expected 1 PhoneWindowManager.interceptKeyBeforeQueueing anchor, found {cnt}'
            pwm.write_text(txt, encoding='utf-8')

        if dn == fac_dex:
            fac = smali_dir / 'com/android/server/biometrics/sensors/fingerprint/aidl/FingerprintAuthenticationClient.smali'
            txt = fac.read_text(encoding='utf-8')
            pat_start = re.compile(
                r'(\.method public startHalOperation\(\)V\n'
                r'[ \t]*\.registers \d+\n\n)'
            )
            txt, cnt = pat_start.subn(
                r'\1'
                '    const/4 v0, 0x1\n\n'
                '    invoke-static {v0}, Lcom/meizu/server/MeizuUdfpsHelper;->onAuthSessionChanged(Z)V\n\n',
                txt,
            )
            assert cnt == 1, f'Expected 1 FingerprintAuthenticationClient.startHalOperation anchor, found {cnt}'

            pat_stop = re.compile(
                r'(\.method public stopHalOperation\(\)V\n'
                r'[ \t]*\.registers \d+\n\n)'
            )
            txt, cnt = pat_stop.subn(
                r'\1'
                '    const/4 v0, 0x0\n\n'
                '    invoke-static {v0}, Lcom/meizu/server/MeizuUdfpsHelper;->onAuthSessionChanged(Z)V\n\n',
                txt,
            )
            assert cnt == 1, f'Expected 1 FingerprintAuthenticationClient.stopHalOperation anchor, found {cnt}'
            fac.write_text(txt, encoding='utf-8')

        patched_dex = svc_work / f'patched_{dn}'
        sp.run(['smali', 'a', '-a', str(api), str(smali_dir), '-o', str(patched_dex)], check=True)
        replacements[dn] = patched_dex

    raw_jar = svc_work / 'services.raw.jar'
    with zipfile.ZipFile(services_jar, 'r') as zin, zipfile.ZipFile(raw_jar, 'w') as zout:
        for item in zin.infolist():
            if item.filename in replacements:
                continue
            zi = zipfile.ZipInfo(item.filename, date_time=(2009, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED if item.filename.endswith('.dex') else zipfile.ZIP_DEFLATED
            zout.writestr(zi, zin.read(item.filename))
        for dex_name, dex_file in replacements.items():
            zi = zipfile.ZipInfo(dex_name, date_time=(2009, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_STORED
            zout.writestr(zi, dex_file.read_bytes())
    sp.run([ZIPALIGN_BIN, '-f', '-p', '4', str(raw_jar), str(out_jar)], check=True)
    print(f'Patched services.jar ({", ".join(targets)}, +{extra_dex_name})', flush=True)


def patch_pixel17_secure_element(flyme_se_apk: Path, target_se_apk: Path, wallet_src_dir: Path,
                                 work: Path, out_apk: Path, dex_api_fn, repack_v3_fn) -> None:
    se_work = work / 'se_patch'
    se_work.mkdir(parents=True, exist_ok=True)
    compat_dex = compile_java_to_dex([wallet_src_dir / 'MzTerminalCompat.java'], se_work / 'compat')

    flyme_dex = se_work / 'flyme.dex'
    with zipfile.ZipFile(flyme_se_apk, 'r') as zf:
        flyme_dex.write_bytes(zf.read('classes.dex'))
    flyme_smali = se_work / 'flyme_smali'
    sp.run(['baksmali', 'd', '-a', str(dex_api_fn(str(flyme_dex))), str(flyme_dex), '-o', str(flyme_smali)], check=True)

    p17_dex = se_work / 'p17.dex'
    with zipfile.ZipFile(target_se_apk, 'r') as zp:
        p17_dex.write_bytes(zp.read('classes.dex'))
    api = dex_api_fn(str(p17_dex))
    p17_smali = se_work / 'p17_smali'
    sp.run(['baksmali', 'd', '-a', str(api), str(p17_dex), '-o', str(p17_smali)], check=True)

    for rel in FLYME_SE_CLASSES:
        src = flyme_smali / rel
        dst = p17_smali / rel
        assert src.is_file(), f'Missing Flyme SE class {src}'
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    # 1. SecureElementService.onCreate()
    ses = p17_smali / 'com/android/se/SecureElementService.smali'
    txt = ses.read_text(encoding='utf-8')
    anchor = '    invoke-direct {p0}, Lcom/android/se/SecureElementService;->createTerminals()V\n'
    assert txt.count(anchor) == 1
    txt = txt.replace(
        anchor,
        anchor + '\n    invoke-static {p0}, Lcom/android/se/MzTerminalCompat;->init(Landroid/content/Context;)V\n',
        1,
    )
    ses.write_text(txt, encoding='utf-8')

    # 2. Terminal.isPrivilegedApplication() + transmitInternal()
    term = p17_smali / 'com/android/se/Terminal.smali'
    txt = term.read_text(encoding='utf-8')

    pat_priv = re.compile(
        r'\.method private isPrivilegedApplication\(Ljava/lang/String;\)Z\n.*?\.end method',
        re.S,
    )
    priv_repl = (
        '.method private isPrivilegedApplication(Ljava/lang/String;)Z\n'
        '    .registers 5\n'
        '\n'
        '    iget-object v0, p0, Lcom/android/se/Terminal;->mContext:Landroid/content/Context;\n'
        '\n'
        '    invoke-virtual {v0}, Landroid/content/Context;->getPackageManager()Landroid/content/pm/PackageManager;\n'
        '\n'
        '    move-result-object v1\n'
        '\n'
        '    if-eqz v1, :cond_13\n'
        '\n'
        '    const-string v2, "android.permission.SECURE_ELEMENT_PRIVILEGED_OPERATION"\n'
        '\n'
        '    invoke-virtual {v1, v2, p1}, Landroid/content/pm/PackageManager;->checkPermission(Ljava/lang/String;Ljava/lang/String;)I\n'
        '\n'
        '    move-result v1\n'
        '\n'
        '    if-nez v1, :cond_13\n'
        '\n'
        '    const/4 v0, 0x1\n'
        '\n'
        '    return v0\n'
        '\n'
        '    :cond_13\n'
        '    invoke-static {v0, p1}, Lcom/android/se/MzTerminalCompat;->hasFullAccess(Landroid/content/Context;Ljava/lang/String;)Z\n'
        '\n'
        '    move-result v0\n'
        '\n'
        '    return v0\n'
        '.end method'
    )
    txt, cnt = pat_priv.subn(lambda _m: priv_repl, txt)
    assert cnt == 1, f'Expected 1 isPrivilegedApplication in Terminal.smali, found {cnt}'

    tx_anchor = (
        '    :goto_3e\n'
        '    sget-boolean v1, Lcom/android/se/Terminal;->DEBUG:Z\n'
    )
    if tx_anchor not in txt:
        # Handle optional line directive between :goto_3e and sget-boolean
        pat_tx = re.compile(r'([ \t]*:goto_3e\n(?:\s*\.line \d+\n)?\s*sget-boolean v1, Lcom/android/se/Terminal;->DEBUG:Z\n)')
        m_tx = list(pat_tx.finditer(txt))
        assert len(m_tx) == 1, f'Expected 1 transmitInternal :goto_3e anchor in Terminal.smali, found {len(m_tx)}'
        inject_tx = (
            '    :goto_3e\n'
            '    iget-object v1, p0, Lcom/android/se/Terminal;->mContext:Landroid/content/Context;\n'
            '\n'
            '    iget-object v2, p0, Lcom/android/se/Terminal;->mName:Ljava/lang/String;\n'
            '\n'
            '    invoke-static {v1, v2, p1, v0}, '
            'Lcom/android/se/MzTerminalCompat;->maybeBroadcastSetDefaultCard('
            'Landroid/content/Context;Ljava/lang/String;[B[B)V\n'
            '\n'
            '    sget-boolean v1, Lcom/android/se/Terminal;->DEBUG:Z\n'
        )
        txt = txt[:m_tx[0].start()] + inject_tx + txt[m_tx[0].end():]
    else:
        tx_repl = (
            '    :goto_3e\n'
            '    iget-object v1, p0, Lcom/android/se/Terminal;->mContext:Landroid/content/Context;\n'
            '\n'
            '    iget-object v2, p0, Lcom/android/se/Terminal;->mName:Ljava/lang/String;\n'
            '\n'
            '    invoke-static {v1, v2, p1, v0}, '
            'Lcom/android/se/MzTerminalCompat;->maybeBroadcastSetDefaultCard('
            'Landroid/content/Context;Ljava/lang/String;[B[B)V\n'
            '\n'
            '    sget-boolean v1, Lcom/android/se/Terminal;->DEBUG:Z\n'
        )
        assert txt.count(tx_anchor) == 1
        txt = txt.replace(tx_anchor, tx_repl, 1)
    term.write_text(txt, encoding='utf-8')

    patched_dex = se_work / 'patched_classes.dex'
    sp.run(['smali', 'a', '-a', str(api), str(p17_smali), '-o', str(patched_dex)], check=True)
    repack_v3_fn(
        str(target_se_apk),
        str(out_apk),
        {'classes.dex': patched_dex.read_bytes(), 'classes2.dex': compat_dex.read_bytes()},
    )
    print(f'Patched SecureElement.apk (api={api}, +6 Flyme SE classes, +classes2.dex MzTerminalCompat)', flush=True)


def _patch_vendor_libnfc_ese_route(vendor_img: Path) -> None:
    from adapt import read, replace
    repls = (
        (b'DEFAULT_AID_ROUTE=0x01', b'DEFAULT_AID_ROUTE=0xC0'),
        (b'DEFAULT_ISODEP_ROUTE=0x01', b'DEFAULT_ISODEP_ROUTE=0xC0'),
        (b'DEFAULT_MIFARE_CLT_ROUTE=0x01', b'DEFAULT_MIFARE_CLT_ROUTE=0xC0'),
        (b'DEFAULT_FELICA_CLT_ROUTE=0x01', b'DEFAULT_FELICA_CLT_ROUTE=0xC0'),
        (b'DEFAULT_OFFHOST_ROUTE=0x01', b'DEFAULT_OFFHOST_ROUTE=0xC0'),
        (b'OFFHOST_ROUTE_ESE={01}', b'OFFHOST_ROUTE_ESE={C0}'),
    )
    listing = read(vendor_img, 'ls -p /etc').decode('utf-8', errors='ignore')
    patched = 0
    for line in listing.splitlines():
        parts = line.split('/')
        if len(parts) < 6:
            continue
        fn = parts[5]
        if not (fn.startswith('libnfc-') and fn.endswith('.conf')):
            continue
        path = '/etc/' + fn
        data = read(vendor_img, 'cat ' + path)
        edits = [(old, new) for old, new in repls if old in data]
        if edits:
            # Replace all occurrences cleanly (same byte length!)
            new_data = data
            for old, new in edits:
                new_data = new_data.replace(old, new)
            replace(vendor_img, path, [(data, new_data)])
            patched += 1
    assert patched >= 2, f'Expected at least 2 libnfc SN100/SN220 configs patched, got {patched}'
    print(f'vendor libnfc-*.conf eSE route 0x01 -> 0xC0 patched in {patched} files', flush=True)


def bundle_wallet(work: Path, images: dict[str, Path], workspace: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    flyme_sys = workspace / 'flyme12.5.1/fs/system/system'
    flyme_sext = workspace / 'flyme12.5.1/fs/system_ext'
    wallet_src_dir = workspace / 'hyperos4_port/devices/meizu20Inf/flyme_nfc_wallet'
    if str(wallet_src_dir) not in sys.path:
        sys.path.insert(0, str(wallet_src_dir))
    from apk_v3_preserve import dex_api_level, repack_and_preserve_v3

    system_img = images['system']
    sysext_img = images['system_ext']
    product_img = images['product']
    vendor_img = images['vendor']

    # 1. Build brand compat jar & patched com.nxp.nfc.nq.jar
    brand_jar = work / 'meizu-brand-compat.jar'
    build_brand_compat_jar(wallet_src_dir, work, brand_jar)

    nxp_nq_jar = work / 'com.nxp.nfc.nq.jar'
    build_patched_nxp_nq_jar(flyme_sext / 'framework/com.nxp.nfc.nq.jar', work, nxp_nq_jar, dex_api_level)

    # 2. Extract and patch services.jar and SecureElement.apk from system.img
    orig_services = work / 'orig_services.jar'
    orig_services.write_bytes(_dbg(system_img, 'cat /system/framework/services.jar'))
    patched_services = work / 'patched_services.jar'
    patch_pixel17_services_jar(orig_services, wallet_src_dir, work, patched_services, dex_api_level)

    orig_se = work / 'orig_SecureElement.apk'
    orig_se.write_bytes(_dbg(system_img, 'cat /system/app/SecureElement/SecureElement.apk'))
    patched_se = work / 'patched_SecureElement.apk'
    patch_pixel17_secure_element(
        flyme_sys / 'app/SecureElement/SecureElement.apk',
        orig_se,
        wallet_src_dir,
        work,
        patched_se,
        dex_api_level,
        repack_and_preserve_v3,
    )

    # 3. Stage all new files for system.img
    stage_files: dict[str, bytes] = {}
    stage_dirs: list[str] = []

    for rel_apk, dst_dir in WALLET_APPS:
        src_apk = flyme_sys / rel_apk
        assert src_apk.is_file(), f'Missing {src_apk}'
        apk_name = src_apk.name
        stage_dirs.append(dst_dir)
        stage_files[f'{dst_dir}/{apk_name}'] = src_apk.read_bytes()
        with zipfile.ZipFile(src_apk, 'r') as z:
            so_entries = [e for e in z.namelist() if e.startswith('lib/arm64-v8a/') and e.endswith('.so')]
            if so_entries:
                stage_dirs.extend([f'{dst_dir}/lib', f'{dst_dir}/lib/arm64'])
                for e in so_entries:
                    stage_files[f'{dst_dir}/lib/arm64/{Path(e).name}'] = z.read(e)

    stage_files['/system/etc/permissions/com.meizu.mznfcpay.xml'] = (wallet_src_dir / 'com.meizu.mznfcpay.xml').read_bytes()
    stage_files['/system/etc/permissions/com.meizu.brand.compat.xml'] = (wallet_src_dir / 'com.meizu.brand.compat.xml').read_bytes()
    stage_files['/system/etc/permissions/org.simalliance.openmobileapi.xml'] = (flyme_sys / 'etc/permissions/org.simalliance.openmobileapi.xml').read_bytes()
    stage_files['/system/etc/permissions/com.nxp.nfc.nq.xml'] = NXP_NFC_NQ_XML
    stage_files['/system/framework/org.simalliance.openmobileapi.jar'] = (flyme_sys / 'framework/org.simalliance.openmobileapi.jar').read_bytes()
    stage_files['/system/framework/meizu-brand-compat.jar'] = brand_jar.read_bytes()
    stage_files['/system/framework/com.nxp.nfc.nq.jar'] = nxp_nq_jar.read_bytes()

    for lib in WALLET_LIBS64:
        src_so = flyme_sys / 'lib64' / lib
        assert src_so.is_file(), f'Missing {src_so}'
        stage_files[f'/system/lib64/{lib}'] = src_so.read_bytes()

    extra_bytes = sum(len(b) for b in stage_files.values()) + patched_services.stat().st_size + (32 << 20)
    _expand_ext4(system_img, extra_bytes)

    sys_label = work / 'sys_label'
    sys_label.write_bytes(b'u:object_r:system_file:s0\0')
    lib_label = work / 'lib_label'
    lib_label.write_bytes(b'u:object_r:system_lib_file:s0\0')

    for d in stage_dirs:
        _mkdir_p(system_img, d, sys_label)

    for path, data in stage_files.items():
        lbl = lib_label if path.startswith('/system/lib64/') else sys_label
        _write_file(work, system_img, path, data, lbl)

    # Write patched services.jar & SecureElement.apk and clean stale oat/vdex/art
    _write_file(work, system_img, '/system/framework/services.jar', patched_services.read_bytes(), sys_label, preserve_label=True)
    for stale in (
        '/system/framework/services.jar.fsv_meta',
        '/system/framework/services.jar.prof',
        '/system/framework/oat/arm64/services.art',
        '/system/framework/oat/arm64/services.art.fsv_meta',
        '/system/framework/oat/arm64/services.odex',
        '/system/framework/oat/arm64/services.odex.fsv_meta',
        '/system/framework/oat/arm64/services.vdex',
        '/system/framework/oat/arm64/services.vdex.fsv_meta',
    ):
        _rm_if_exists(system_img, stale)

    _write_file(work, system_img, '/system/app/SecureElement/SecureElement.apk', patched_se.read_bytes(), sys_label, preserve_label=True)
    for stale in (
        '/system/app/SecureElement/SecureElement.apk.fsv_meta',
        '/system/app/SecureElement/SecureElement.apk.prof',
        '/system/app/SecureElement/oat/arm64/SecureElement.odex',
        '/system/app/SecureElement/oat/arm64/SecureElement.vdex',
        '/system/app/SecureElement/oat/arm64',
        '/system/app/SecureElement/oat',
    ):
        _rm_if_exists(system_img, stale)

    sp.run(['e2fsck', '-fn', system_img], check=True, stdout=sp.DEVNULL)

    # 4. Register device_states in /system_ext/etc/selinux/system_ext_service_contexts
    sc_path = '/etc/selinux/system_ext_service_contexts'
    sc_txt = _dbg(sysext_img, 'cat ' + sc_path).decode('utf-8')
    if not re.search(r'^device_states\s+', sc_txt, re.M):
        if not sc_txt.endswith('\n'):
            sc_txt += '\n'
        sc_txt += 'device_states                                  u:object_r:device_state_service:s0\n'
        _expand_ext4(sysext_img, 2 << 20)
        _write_file(work, sysext_img, sc_path, sc_txt.encode('utf-8'), sys_label, preserve_label=True)
        sp.run(['e2fsck', '-fn', sysext_img], check=True, stdout=sp.DEVNULL)

    # 4b. Add Flyme Wallet / UnionPay CUPTSM properties and exported_default_prop contexts to product.img
    #     so UpayManager (ro.product.cuptsm=MEIZU|ESE|01|02) and FlymeOSUtils initialize cleanly.
    prod_bp_path = '/etc/build.prop'
    prod_bp = _dbg(product_img, 'cat ' + prod_bp_path).decode('utf-8')
    wallet_props = (
        ('ro.product.cuptsm', 'MEIZU|ESE|01|02'),
        ('ro.product.flyme.model', 'M2392'),
        ('ro.meizu.product.model', 'M2392'),
        ('ro.build.flyme.version', '12'),
        ('ro.flyme.version.id', 'AQ3A.250129.001_'),
        ('ro.meizu.project.id', 'mars-12'),
        ('ro.flyme.published', 'true'),
    )
    missing_props = [f'{k}={v}' for k, v in wallet_props if not re.search(rf'^{re.escape(k)}=', prod_bp, re.M)]

    prod_pc_path = '/etc/selinux/product_property_contexts'
    prod_pc = _dbg(product_img, 'cat ' + prod_pc_path).decode('utf-8')
    wallet_pcs = (
        ('ro.product.cuptsm', 'ro.product.cuptsm             u:object_r:exported_default_prop:s0'),
        ('ro.product.flyme.', 'ro.product.flyme.             u:object_r:exported_default_prop:s0'),
        ('ro.meizu.',         'ro.meizu.                     u:object_r:exported_default_prop:s0'),
        ('ro.build.flyme.',   'ro.build.flyme.               u:object_r:exported_default_prop:s0'),
        ('ro.flyme.',         'ro.flyme.                     u:object_r:exported_default_prop:s0'),
    )
    missing_pcs = [line for key, line in wallet_pcs if not re.search(rf'^{re.escape(key)}\s+', prod_pc, re.M)]

    if missing_props or missing_pcs:
        _expand_ext4(product_img, 2 << 20)
        if missing_props:
            if not prod_bp.endswith('\n'):
                prod_bp += '\n'
            prod_bp += '\n# Flyme Wallet / UnionPay CUPTSM properties\n' + '\n'.join(missing_props) + '\n'
            _write_file(work, product_img, prod_bp_path, prod_bp.encode('utf-8'), sys_label, preserve_label=True)
        if missing_pcs:
            if not prod_pc.endswith('\n'):
                prod_pc += '\n'
            prod_pc += '\n# Flyme Wallet / UnionPay CUPTSM readable properties\n' + '\n'.join(missing_pcs) + '\n'
            _write_file(work, product_img, prod_pc_path, prod_pc.encode('utf-8'), sys_label, preserve_label=True)
        sp.run(['e2fsck', '-fn', product_img], check=True, stdout=sp.DEVNULL)

    # 5. Patch vendor libnfc-*.conf eSE route 0x01 -> 0xC0, wire /proc/mz_info & FOD/HBM SELinux,
    #    register IXjsdFingerprint & IIFAADaemon hwservice contexts + IFAA VINTF manifest,
    #    disable ST NFC HAL (nfc_hal_service poisons vendor.qti.ese.hw.info=STM and breaks NXP eSE1),
    #    and disable unused Flyme face/qsee HALs that crash-loop on PixelOS.
    _patch_vendor_libnfc_ese_route(vendor_img)
    from radio import append_vendor_text
    from adapt import replace
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_sepolicy.cil',
        (
            b'\n(genfscon proc "/mz_info/sec" (u object_r proc_cmdline ((s0) (s0))))\n'
            b'(genfscon proc "/mz_info/psn" (u object_r proc_cmdline ((s0) (s0))))\n'
            b'(genfscon proc "/mz_info/chipid" (u object_r proc_cmdline ((s0) (s0))))\n'
            b'(genfscon sysfs "/kernel/display_drivers/hbm" (u object_r vendor_sysfs_graphics ((s0) (s0))))\n'
            b'(genfscon sysfs "/kernel/display_drivers/ofp_press_status" (u object_r vendor_sysfs_graphics ((s0) (s0))))\n'
            b'(genfscon sysfs "/kernel/display_drivers/fp_result" (u object_r vendor_sysfs_graphics ((s0) (s0))))\n'
            b'(genfscon sysfs "/kernel/display_drivers/panel_status" (u object_r vendor_sysfs_graphics ((s0) (s0))))\n'
            b'(genfscon sysfs "/devices/platform/goodix_ts.0/fod_en" (u object_r vendor_sysfs_graphics ((s0) (s0))))\n'
            b'(genfscon sysfs "/devices/platform/mx-gs/gesture_control" (u object_r vendor_sysfs_graphics ((s0) (s0))))\n'
        ),
    )
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_file_contexts',
        (
            b'\n/mnt/vendor/persist/goodix(/.*)? u:object_r:vendor_persist_fingerprint_file:s0\n'
            b'/data/vendor/goodix(/.*)?        u:object_r:fingerprint_vendor_data_file:s0\n'
        ),
    )
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_property_contexts',
        b'\nvendor.meizu.fingerprint. u:object_r:vendor_fingerprint_prop:s0\n',
    )
    append_vendor_text(
        vendor_img,
        '/etc/init/android.hardware.biometrics.fingerprint@2.1-service.rc',
        (
            b'\non boot\n'
            b'    chown system system /sys/devices/platform/mx-gs/gesture_control\n'
            b'    chmod 0666 /sys/devices/platform/mx-gs/gesture_control\n'
            b'    chown system system /sys/devices/platform/goodix_ts.0/fod_en\n'
            b'    chmod 0666 /sys/devices/platform/goodix_ts.0/fod_en\n'
            b'\non post-fs-data\n'
            b'    restorecon_recursive /mnt/vendor/persist/goodix\n'
            b'    restorecon_recursive /data/vendor/goodix\n'
        ),
    )
    append_vendor_text(
        vendor_img,
        '/etc/selinux/vendor_hwservice_contexts',
        (
            b'\nvendor.xjsd.hardware.fingerprint::IXjsdFingerprint                       u:object_r:hal_fingerprint_hwservice:s0\n'
            b'vendor.goodix.hardware.biometrics.fingerprint::IGoodixFingerprintDaemon u:object_r:hal_fingerprint_hwservice:s0\n'
            b'vendor.meizu.hardware.ifaa::IIFAADaemon                                 u:object_r:hal_fingerprint_hwservice:s0\n'
        ),
    )
    vcfg_lbl = work / 'vcfg_lbl'
    vcfg_lbl.write_bytes(b'u:object_r:vendor_configs_file:s0\0')
    _write_file(work, vendor_img, '/etc/vintf/manifest/vendor.meizu.hardware.ifaa@1.0-service.xml', IFAA_VINTF_XML, vcfg_lbl)

    vkl_lbl = work / 'vkl_lbl'
    vkl_lbl.write_bytes(b'u:object_r:vendor_keylayout_file:s0\0')
    _mkdir_p(vendor_img, '/usr/keylayout', vkl_lbl)
    _write_file(work, vendor_img, '/usr/keylayout/goodix_ts.kl', GOODIX_TS_KL, vkl_lbl)

    st_nfc_rc = '/etc/init/android.hardware.nfc@1.2-service-st.rc'
    if b'disabled' not in _dbg(vendor_img, 'cat ' + st_nfc_rc):
        append_vendor_text(vendor_img, st_nfc_rc, b'    disabled\n')

    for unused_rc in (
        '/etc/init/vendor.xingji.hardware.biometrics.face@1.0-service.rc',
        '/etc/init/vendor.xingji.hardware.qsee.store@1.0-service.rc',
    ):
        replace(vendor_img, unused_rc, [(b'    # /data is mounted.', b'    disabled')])

    print(f'Flyme Wallet, UDFPS, IFAA & NFC/eSE stack verified ({len(stage_files)} system files staged)', flush=True)
