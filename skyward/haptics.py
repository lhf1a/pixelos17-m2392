"""Adapt the local Flyme mEngine bridge to the standard PixelOS AIDL endpoint."""
from pathlib import Path
import re, subprocess as sp
HERE=Path(__file__).resolve().parent
def haptics(work, img, workspace):
 work.mkdir()
 bridge=workspace/'hyperos4_port/devices/meizu20Inf/vibrator_bridge/vendor_mengine_xiaomi_vibrator.cpp'
 source=bridge.read_text()
 assert source.count('int main(void)')==1
 # Do not register Xiaomi's extra service or Binder extension on PixelOS.
 start=source.index('static AIBinder *createVibratorWithExt(')
 source=source[:start]+'''int main(void) {
    ABinderProcess_setThreadPoolMaxThreadCount(4);
    ABinderProcess_startThreadPool();
    schedulerInit();
    backendInit();
    AIBinder_Class *vibClass = AIBinder_Class_define(
        kIVibratorDescriptor, vibOnCreate, vibOnDestroy, vibOnTransact);
    gCallbackClass = AIBinder_Class_define(
        kIVibratorCallbackDescriptor, vibOnCreate, vibOnDestroy,
        [](AIBinder *, transaction_code_t, const AParcel *, AParcel *) -> binder_status_t {
            return STATUS_UNKNOWN_TRANSACTION;
        });
    if (!vibClass || !gCallbackClass) return 1;
    AIBinder_Class_setOnDump(vibClass, vibOnDump);
    AIBinder *vib = AIBinder_new(vibClass, nullptr);
    if (!vib) return 1;
    AIBinder_markVintfStability(vib);
    if (AServiceManager_addService(vib, "android.hardware.vibrator.IVibrator/default") != STATUS_OK) return 1;
    ABinderProcess_joinThreadPool();
    return 0;
}
'''
 source=re.sub(r'static const int32_t kSupportedEffects\[\] = \{.*?\};','static const int32_t kSupportedEffects[] = {0, 1, 2, 3, 4, 5, 21};',source, count=1,flags=re.S)
 source=source.replace('Meizu mEngine <-> HyperOS 4 vibrator bridge','m2392 Flyme mEngine / PixelOS vibrator bridge')
 a=source.index('            // <= 40 ms one-shots'); b=source.index('            float scale',a)
 source=source[:a]+'''            const M2392Tick tick = m2392Tick(timeoutMs);
            const bool isLong = tick.strength == 0;
            const bool userHaptic = !isLong;
'''+source[b:]
 a=source.index('                    // Short oneshot pulse:');b=source.index('                } else if',a)
 source=source[:a]+'''                    MEngineEvent ev = {HE_TYPE_TRANSIENT, 0, tick.strength, tick.frequency, 0};
                    (void)playHeEventsLocked(&ev, 1, tick.durationMs, hwGain, 1, 0);
'''+source[b:]
 assert source.count('schedulerArm(callback, skip ? 1 : timeoutMs);') == 1
 source=source.replace('schedulerArm(callback, skip ? 1 : timeoutMs);','schedulerArm(callback, skip ? 1 : tick.durationMs);')
 src=work/'vibrator.cpp';src.write_text('#include "mengine_tick.h"\n'+source)
 ndk=Path('/mnt/spx-workspace/toolchains/sq2-graphics/android-ndk-r28c/toolchains/llvm/prebuilt/linux-x86_64/bin')
 # Use the same vendor LL-NDK interface as the existing bridge build.
 binder=workspace/'haotian_os4/fs/system/system/lib64/libbinder_ndk.so'
 exe=work/'vendor.qti.hardware.vibrator.service'
 sp.run([ndk/'aarch64-linux-android33-clang++','-std=c++17','-O2','-ffunction-sections','-fdata-sections','-fno-exceptions','-fno-rtti','-nostdlib++','-fPIE','-pie','-Wl,--gc-sections','-I',HERE,src,binder,'-llog','-ldl','-lm','-Wl,--allow-shlib-undefined','-o',exe],check=True)
 sp.run([ndk/'llvm-strip','--strip-unneeded',exe],check=True)
 def dbg(x,write=False):
  return sp.run(['debugfs',*(['-w'] if write else []),'-R',x,img],check=True,capture_output=True).stdout
 target='/bin/hw/vendor.qti.hardware.vibrator.service'
 st=dbg('stat '+target)
 assert b'Links: 1' in st and b'Type: regular' in st
 f=work/'label';dbg(f'ea_get -f {f} {target} security.selinux')
 assert f.read_bytes()==b'u:object_r:hal_vibrator_default_exec:s0\0'
 # All edits occur on the candidate vendor copy.
 dbg('rm '+target,True);dbg(f'write {exe} {target}',True)
 for field in ('mode 0100755','uid 0','gid 2000'):dbg(f'sif {target} {field}',True)
 dbg(f'ea_set -f {f} {target} security.selinux',True)
 assert dbg('cat '+target)==exe.read_bytes()
 verify=work/'label-readback';dbg(f'ea_get -f {verify} {target} security.selinux')
 assert verify.read_bytes()==f.read_bytes()
 contexts='/etc/selinux/vendor_file_contexts'
 from radio import append_vendor_text
 append_vendor_text(img,contexts,b'\n/dev/aac_richtap_dev u:object_r:aac_richtap_device:s0\n')
 print("PixelOS mEngine standard AIDL service and RichTap node context verified",flush=True)
