"""Wire AIDL IPower Mode::DOUBLE_TAP_TO_WAKE to m2392 Goodix gesture/double_en."""
from pathlib import Path
import subprocess as sp

DT2W_C = r'''#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>

typedef struct AIBinder AIBinder;
typedef struct AIBinder_Class AIBinder_Class;
typedef struct AParcel AParcel;
typedef struct AStatus AStatus;
typedef uint32_t transaction_code_t;
typedef int32_t binder_status_t;

typedef void *(*AIBinder_Class_onCreate)(void *args);
typedef void (*AIBinder_Class_onDestroy)(void *userData);
typedef binder_status_t (*AIBinder_Class_onTransact)(
    AIBinder *binder, transaction_code_t code, const AParcel *in, AParcel *out);

typedef AIBinder_Class *(*class_define_fn)(
    const char *interfaceDescriptor,
    AIBinder_Class_onCreate onCreate,
    AIBinder_Class_onDestroy onDestroy,
    AIBinder_Class_onTransact onTransact);

extern int32_t AParcel_getDataPosition(const AParcel *parcel);
extern binder_status_t AParcel_setDataPosition(const AParcel *parcel, int32_t position);
extern binder_status_t AParcel_readInt32(const AParcel *parcel, int32_t *value);
extern binder_status_t AParcel_readBool(const AParcel *parcel, bool *value);
extern binder_status_t AParcel_writeBool(AParcel *parcel, bool value);
extern binder_status_t AParcel_writeStatusHeader(AParcel *parcel, const AStatus *status);
extern AStatus *AStatus_newOk(void);
extern void AStatus_delete(AStatus *status);

#define STATUS_OK 0
#define TX_SET_MODE 1
#define TX_IS_MODE_SUPPORTED 2
#define MODE_DOUBLE_TAP_TO_WAKE 0
#define DT2W_SYSFS_PATH "/sys/devices/platform/goodix_ts.0/gesture/double_en"

static AIBinder_Class_onTransact g_real_power_on_transact = NULL;

static void write_dt2w_sysfs(bool enabled) {
    int fd = open(DT2W_SYSFS_PATH, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return;
    const char *val = enabled ? "1\n" : "0\n";
    (void)write(fd, val, 2);
    close(fd);
}

static binder_status_t m2392_power_on_transact(
    AIBinder *binder, transaction_code_t code, const AParcel *in, AParcel *out) {
    if (code == TX_SET_MODE) {
        int32_t pos = AParcel_getDataPosition(in);
        int32_t mode = -1;
        bool enabled = false;
        if (AParcel_readInt32(in, &mode) == STATUS_OK &&
            mode == MODE_DOUBLE_TAP_TO_WAKE &&
            AParcel_readBool(in, &enabled) == STATUS_OK) {
            write_dt2w_sysfs(enabled);
            return STATUS_OK;
        }
        (void)AParcel_setDataPosition(in, pos);
    } else if (code == TX_IS_MODE_SUPPORTED) {
        int32_t pos = AParcel_getDataPosition(in);
        int32_t mode = -1;
        if (AParcel_readInt32(in, &mode) == STATUS_OK &&
            mode == MODE_DOUBLE_TAP_TO_WAKE) {
            AStatus *ok = AStatus_newOk();
            binder_status_t st = AParcel_writeStatusHeader(out, ok);
            AStatus_delete(ok);
            if (st != STATUS_OK) return st;
            return AParcel_writeBool(out, true);
        }
        (void)AParcel_setDataPosition(in, pos);
    }
    return g_real_power_on_transact(binder, code, in, out);
}

__attribute__((visibility("default")))
AIBinder_Class *AIBinder_Class_define(
    const char *interfaceDescriptor,
    AIBinder_Class_onCreate onCreate,
    AIBinder_Class_onDestroy onDestroy,
    AIBinder_Class_onTransact onTransact) {
    static class_define_fn real_define = NULL;
    if (!real_define) {
        real_define = (class_define_fn)dlsym(RTLD_NEXT, "AIBinder_Class_define");
    }
    if (!real_define) return NULL;
    if (interfaceDescriptor &&
        strcmp(interfaceDescriptor, "android.hardware.power.IPower") == 0 &&
        onTransact) {
        g_real_power_on_transact = onTransact;
        onTransact = m2392_power_on_transact;
    }
    return real_define(interfaceDescriptor, onCreate, onDestroy, onTransact);
}
'''

DT2W_MAP = '''LIBBINDER_NDK {
  global:
    AIBinder_Class_define;
  local:
    *;
};
'''


def build_dt2w_lib(work: Path, workspace: Path) -> Path:
    work.mkdir(parents=True, exist_ok=True)
    src = work / 'm2392_power_dt2w.c'
    vmap = work / 'm2392_power_dt2w.map'
    out_so = work / 'libm2392_power_dt2w.so'
    src.write_text(DT2W_C)
    vmap.write_text(DT2W_MAP)
    ndk = Path('/mnt/spx-workspace/toolchains/sq2-graphics/android-ndk-r28c/toolchains/llvm/prebuilt/linux-x86_64/bin')
    binder = workspace / 'haotian_os4/fs/system/system/lib64/libbinder_ndk.so'
    sp.run([
        ndk / 'aarch64-linux-android33-clang',
        '-shared', '-fPIC', '-O2',
        '-Wl,-z,global',
        '-Wl,-soname,libm2392_power_dt2w.so',
        f'-Wl,--version-script={vmap}',
        src, binder, '-ldl', '-Wl,--allow-shlib-undefined',
        '-o', out_so,
    ], check=True)
    sp.run([ndk / 'llvm-strip', '--strip-unneeded', out_so], check=True)
    return out_so


def patch_power_dt2w(work: Path, img: Path, workspace: Path) -> None:
    """Install libm2392_power_dt2w.so, link it into power-service, and grant SELinux/init access."""
    from radio import append_vendor_text

    so_path = build_dt2w_lib(work, workspace)

    def dbg(cmd, write=False):
        return sp.run(
            ['debugfs', *(['-w'] if write else []), '-R', cmd, img],
            check=True, capture_output=True,
        ).stdout

    # 1. Install /vendor/lib64/libm2392_power_dt2w.so with vendor_file label.
    so_dest = '/lib64/libm2392_power_dt2w.so'
    assert not dbg('stat ' + so_dest), f'{so_dest} already exists'
    dbg(f'write {so_path} {so_dest}', True)
    for field in ('mode 0100644', 'uid 0', 'gid 0'):
        dbg(f'sif {so_dest} {field}', True)
    vendor_file_lbl = work / 'vendor_file.lbl'
    vendor_file_lbl.write_bytes(b'u:object_r:vendor_file:s0\x00')
    dbg(f'ea_set -f {vendor_file_lbl} {so_dest} security.selinux', True)
    assert dbg('cat ' + so_dest) == so_path.read_bytes()
    assert b'vendor_file' in dbg('ea_list ' + so_dest)

    # 2. Prepend DT_NEEDED libm2392_power_dt2w.so to /vendor/bin/hw/android.hardware.power-service.
    svc_target = '/bin/hw/android.hardware.power-service'
    svc_orig = work / 'android.hardware.power-service'
    svc_orig.write_bytes(dbg('cat ' + svc_target))
    svc_lbl = work / 'power_svc.lbl'
    dbg(f'ea_get -f {svc_lbl} {svc_target} security.selinux')
    assert svc_lbl.read_bytes() == b'u:object_r:hal_power_default_exec:s0\x00'
    sp.run(['patchelf', '--add-needed', 'libm2392_power_dt2w.so', svc_orig], check=True)
    dbg('rm ' + svc_target, True)
    dbg(f'write {svc_orig} {svc_target}', True)
    for field in ('mode 0100755', 'uid 0', 'gid 2000'):
        dbg(f'sif {svc_target} {field}', True)
    dbg(f'ea_set -f {svc_lbl} {svc_target} security.selinux', True)
    assert dbg('cat ' + svc_target) == svc_orig.read_bytes()
    verify_lbl = work / 'power_svc_verify.lbl'
    dbg(f'ea_get -f {verify_lbl} {svc_target} security.selinux')
    assert verify_lbl.read_bytes() == svc_lbl.read_bytes()

    # 3. Allow user system (hal_power_default) to write Goodix DT2W sysfs node at boot.
    rc_path = '/etc/init/android.hardware.power-service.rc'
    rc_add = (
        b'\non boot\n'
        b'    chown system system /sys/devices/platform/goodix_ts.0/gesture/double_en\n'
        b'    chmod 0664 /sys/devices/platform/goodix_ts.0/gesture/double_en\n'
    )
    append_vendor_text(img, rc_path, rc_add)

    # 4. Label Goodix DT2W sysfs node as vendor_hbtp_kernel_sysfs (hal_power_default already has rw).
    cil_rule = (
        b'\n(genfscon sysfs "/devices/platform/goodix_ts.0/gesture/double_en" '
        b'(u object_r vendor_hbtp_kernel_sysfs ((s0) (s0))))\n'
    )
    append_vendor_text(img, '/etc/selinux/vendor_sepolicy.cil', cil_rule)
    print('PowerHAL DT2W shim installed and SELinux/init rules verified', flush=True)
