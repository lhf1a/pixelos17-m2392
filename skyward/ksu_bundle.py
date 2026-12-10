"""Bundle BakaSU, device_faker_gfx (with k6.18.33 df_gpu_vfs.ko + vendor proxies), and KSU modules #1-#5."""
from pathlib import Path
import hashlib, subprocess as sp, zipfile

KSU_MODULE_ZIPS = (
    '00_meta_overlayfs.zip',
    '01_zygisk_next.zip',
    '02_keymint.zip',
    '03_hma_oss.zip',
    '04_fusehide.zip',
    '05_hide_list_loader.zip',
    '06_device_faker_gfx.zip',
)

VENDOR_DF_PROXIES = (
    ('system/vendor/lib64/hw/vulkan.df_proxy.so', '/lib64/hw/vulkan.df_proxy.so'),
    ('system/vendor/lib64/egl/libEGL_df_proxy.so', '/lib64/egl/libEGL_df_proxy.so'),
    ('system/vendor/lib64/egl/libGLESv2_df_proxy.so', '/lib64/egl/libGLESv2_df_proxy.so'),
)

SEED_SCRIPT = r'''#!/system/bin/sh
# One-shot first-boot seeder for BakaSU, device_faker_gfx, and default KSU modules.
SENTINEL="/data/adb/.m2392_ksu_seeded_v1"
SRC="/product/etc/m2392_ksu"
LOG="/data/adb/m2392_ksu_seed.log"

[ -f "$SENTINEL" ] && exit 0
[ -d "$SRC" ] || exit 0

mkdir -p /data/adb
chmod 0700 /data/adb

log() {
    printf '%s | %s\n' "$(date '+%F %T' 2>/dev/null || echo boot)" "$*" >> "$LOG"
}

log "=== m2392 KSU first-boot seed start ==="

# Wait for PackageManager service & user 0 CE storage to be ready
i=0
while [ "$i" -lt 90 ]; do
    if [ "$(getprop sys.user.0.ce_available 2>/dev/null)" = "true" ] && \
       pm path android >/dev/null 2>&1; then
        break
    fi
    sleep 2
    i=$((i + 2))
done

install_apk_retry() {
    apk="$1"
    pkg="$2"
    [ -f "$apk" ] || return 1
    pm path "$pkg" >/dev/null 2>&1 && return 0
    for try in 1 2 3 4 5; do
        if pm install -r --user 0 "$apk" >>"$LOG" 2>&1; then
            return 0
        fi
        sleep 3
    done
    return 1
}

# 1. Install BakaSU manager APK into /data/app so kernel throne_tracker binds it
OK=1
if install_apk_retry "$SRC/BakaSU-arm64-v8a-release.apk" com.resukisu.resukisu; then
    log "BakaSU manager APK ready"
else
    log "FAIL: pm install BakaSU failed"
    OK=0
fi

# 2. Bootstrap /data/adb/ksud + /data/adb/ksu/bin/{busybox,resetprop}
if [ ! -x /data/adb/ksud ]; then
    "$SRC/ksud" install >>"$LOG" 2>&1 || true
fi
if [ ! -x /data/adb/ksud ]; then
    cp -f "$SRC/ksud" /data/adb/ksud
    chmod 0755 /data/adb/ksud
    /data/adb/ksud install >>"$LOG" 2>&1 || true
fi
log "ksud ready: $(/data/adb/ksud --version 2>&1 || echo unknown)"

# 3. Install default KSU modules in dependency order (metamodule first)
for z in \
    00_meta_overlayfs.zip \
    01_zygisk_next.zip \
    02_keymint.zip \
    03_hma_oss.zip \
    04_fusehide.zip \
    05_hide_list_loader.zip \
    06_device_faker_gfx.zip
do
    [ -f "$SRC/$z" ] || continue
    log "Installing $z ..."
    if /data/adb/ksud module install "$SRC/$z" >>"$LOG" 2>&1; then
        log "OK: $z"
    else
        log "FAIL: $z"
        OK=0
    fi
done

# Ensure HMA-OSS manager APK is installed even if module customize.sh ran before CE unlock
for hma_apk in /data/adb/modules_update/hma_oss_zygisk/manager.apk /data/adb/modules/hma_oss_zygisk/manager.apk; do
    if [ -f "$hma_apk" ]; then
        if install_apk_retry "$hma_apk" org.frknkrc44.hma_oss; then
            log "HMA-OSS manager APK ready"
        else
            log "FAIL: pm install HMA-OSS manager failed"
            OK=0
        fi
        break
    fi
done

# 4. Tailor BakaSU features, SUSFS, and Keymint configs for m2392 PixelOS 17
/data/adb/ksud feature set selinux_hide 1 >>"$LOG" 2>&1 || true
/data/adb/ksud feature set shell_su_adb_only 1 >>"$LOG" 2>&1 || true
/data/adb/ksud feature save >>"$LOG" 2>&1 || true
/data/adb/ksud susfs config hide_sus_mnts_for_non_su_procs add >>"$LOG" 2>&1 || true
/data/adb/ksud susfs config avc_log_spoofing add >>"$LOG" 2>&1 || true
/data/adb/ksud susfs config sus_path add /data/adb >>"$LOG" 2>&1 || true
/data/adb/ksud susfs config sus_map add /dev/__properties__/u:object_r:qemu_sf_lcd_density_prop:s0 >>"$LOG" 2>&1 || true
/data/adb/ksud susfs config sus_map add /dev/__properties__/u:object_r:qemu_hw_prop:s0 >>"$LOG" 2>&1 || true
/data/adb/ksud susfs config priority_uid_filter add com.resukisu.resukisu,io.github.xiaotong6666.fusehide,org.frknkrc44.hma_oss >>"$LOG" 2>&1 || true

# Sync /data/adb/boot_hash with OMK vb_hash so ro.boot.vbmeta.digest matches attestation
if [ ! -f /data/adb/boot_hash ] && [ -f /data/misc/keystore/omk/config.toml ]; then
    vb_hash=$(sed -n 's/^[[:space:]]*vb_hash[[:space:]]*=[[:space:]]*"\([0-9a-fA-F]\{64,128\}\)".*/\1/p' /data/misc/keystore/omk/config.toml | head -n 1)
    if [ -n "$vb_hash" ]; then
        printf '%s\n' "$vb_hash" > /data/adb/boot_hash
        chmod 0600 /data/adb/boot_hash
    fi
fi

# Remove stale disabled PixelProps / PIF residue properties and compact prop areas on each boot
mkdir -p /data/adb/boot-completed.d
cat <<'PIF_EOF' > /data/adb/boot-completed.d/clean_pif_props.sh
#!/system/bin/sh
RESETPROP=/data/adb/ksu/bin/resetprop
[ -x "$RESETPROP" ] || exit 0
(
    sleep 25
    for p in \
        persist.sys.spoof.gms \
        persist.sys.pixelprops.gapps \
        persist.sys.pixelprops.gms \
        persist.sys.pixelprops.google \
        persist.sys.pixelprops.pi
    do
        [ "$(getprop "$p" 2>/dev/null)" = "false" ] && "$RESETPROP" -p -d "$p" >/dev/null 2>&1 || true
    done
    "$RESETPROP" -c >/dev/null 2>&1 || true
) &
PIF_EOF
chmod 0755 /data/adb/boot-completed.d/clean_pif_props.sh
/data/adb/ksu/bin/resetprop -c >>"$LOG" 2>&1 || true

for omk_inj in /data/adb/modules_update/oh_my_keymint/injector.toml /data/adb/modules/oh_my_keymint/injector.toml /data/misc/keystore/omk/injector.toml; do
    [ -f "$omk_inj" ] || continue
    sed -i '/com\.oplus\.engineermode/d' "$omk_inj" 2>/dev/null || true
    grep -q 'com.google.ambient.streaming' "$omk_inj" || \
        sed -i 's/"com\.google\.android\.gms",/"com.google.android.gms",\n  "com.google.ambient.streaming",/' "$omk_inj" 2>/dev/null || true
    grep -q 'com.meizu.account.pay' "$omk_inj" || \
        sed -i 's/"com\.meizu\.account",/"com.meizu.account",\n  "com.meizu.account.pay",/' "$omk_inj" 2>/dev/null || true
    sed -i 's/log_level = "debug"/log_level = "info"/g' "$omk_inj" 2>/dev/null || true
done
for omk_cfg in /data/adb/modules_update/oh_my_keymint/config.toml /data/adb/modules/oh_my_keymint/config.toml /data/misc/keystore/omk/config.toml; do
    [ -f "$omk_cfg" ] || continue
    sed -i 's/log_level = "debug"/log_level = "info"/g' "$omk_cfg" 2>/dev/null || true
done

if [ "$OK" = "1" ]; then
    : > "$SENTINEL"
    chmod 0600 "$SENTINEL"
    log "=== m2392 KSU first-boot seed complete ==="
else
    log "=== m2392 KSU first-boot seed finished with errors (will retry next boot) ==="
fi
exit 0
'''

SEED_RC = r'''service m2392_ksu_seed /system/bin/sh /system/bin/m2392-ksu-seed.sh
    class late_start
    user root
    group root
    seclabel u:r:ksu:s0
    oneshot
    disabled

on property:sys.boot_completed=1
    start m2392_ksu_seed
'''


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
                label_file: Path, mode: str = '0100644') -> None:
    tmp_data = work / ('ksu_' + hashlib.sha256(path.encode()).hexdigest()[:12])
    tmp_data.write_bytes(data)
    if _dbg(img, 'stat ' + path).strip():
        _dbg(img, 'rm ' + path, True)
    _dbg(img, f'write {tmp_data} {path}', True)
    _dbg(img, f'sif {path} mode {mode}', True)
    _dbg(img, f'ea_set -f {label_file} {path} security.selinux', True)
    assert hashlib.sha256(_dbg(img, 'cat ' + path)).digest() == hashlib.sha256(data).digest(), path


def bundle_ksu(work: Path, images: dict[str, Path], ksu_inputs: Path) -> None:
    work.mkdir(parents=True, exist_ok=True)
    bakasu_apk = ksu_inputs / 'BakaSU-arm64-v8a-release.apk'
    df_zip = ksu_inputs / '06_device_faker_gfx.zip'
    assert bakasu_apk.is_file(), f'Missing {bakasu_apk}'
    assert df_zip.is_file(), f'Missing {df_zip}'

    # 1. Stage device_faker_gfx 3 sphal proxy libraries into vendor.img
    vendor_img = images['vendor']
    sphal_lbl = work / 'sphal_label'
    sphal_lbl.write_bytes(b'u:object_r:same_process_hal_file:s0\0')
    with zipfile.ZipFile(df_zip, 'r') as zf:
        for entry, dst in VENDOR_DF_PROXIES:
            data = zf.read(entry)
            _write_file(work, vendor_img, dst, data, sphal_lbl, mode='0100644')
            assert b'same_process_hal_file' in _dbg(vendor_img, 'ea_list ' + dst)
    sp.run(['e2fsck', '-fn', vendor_img], check=True, stdout=sp.DEVNULL)
    print('device_faker_gfx vendor sphal proxies verified', flush=True)

    # 2. Extract ksud from BakaSU APK and stage payload in product.img:/etc/m2392_ksu/
    with zipfile.ZipFile(bakasu_apk, 'r') as zf:
        ksud_bytes = zf.read('lib/arm64-v8a/libksud.so')
    assert len(ksud_bytes) > 1_000_000

    prod_files: list[tuple[str, bytes, str]] = [
        ('/etc/m2392_ksu/BakaSU-arm64-v8a-release.apk', bakasu_apk.read_bytes(), '0100644'),
        ('/etc/m2392_ksu/ksud', ksud_bytes, '0100755'),
    ]
    for zname in KSU_MODULE_ZIPS:
        zp = ksu_inputs / zname
        assert zp.is_file(), f'Missing {zp}'
        prod_files.append((f'/etc/m2392_ksu/{zname}', zp.read_bytes(), '0100644'))

    product_img = images['product']
    _expand_ext4(product_img, sum(len(b) for _, b, _ in prod_files) + (16 << 20))
    sys_lbl = work / 'sys_label'
    sys_lbl.write_bytes(b'u:object_r:system_file:s0\0')
    _mkdir_p(product_img, '/etc/m2392_ksu', sys_lbl)
    for dst, data, mode in prod_files:
        _write_file(work, product_img, dst, data, sys_lbl, mode=mode)
    sp.run(['e2fsck', '-fn', product_img], check=True, stdout=sp.DEVNULL)

    # 3. Install first-boot seeder script & init rc into system.img
    system_img = images['system']
    _expand_ext4(system_img, 4 << 20)
    _write_file(work, system_img, '/system/bin/m2392-ksu-seed.sh', SEED_SCRIPT.encode('utf-8'), sys_lbl, mode='0100755')
    _write_file(work, system_img, '/system/etc/init/m2392-ksu-seed.rc', SEED_RC.encode('utf-8'), sys_lbl, mode='0100644')
    sp.run(['e2fsck', '-fn', system_img], check=True, stdout=sp.DEVNULL)
    print(f'BakaSU + device_faker_gfx + 5 KSU modules staged ({len(prod_files)} payload files)', flush=True)
