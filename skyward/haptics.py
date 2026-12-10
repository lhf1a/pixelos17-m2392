"""Adapt the local Flyme mEngine bridge to the standard PixelOS AIDL endpoint with Flyme-grade strength."""
from pathlib import Path
import re, subprocess as sp
HERE=Path(__file__).resolve().parent

def _replace_exact(source: str, old: str, new: str) -> str:
    assert source.count(old) == 1, f'Expected 1 occurrence of:\n{old}'
    return source.replace(old, new, 1)

def haptics(work, img, workspace):
    work.mkdir(parents=True, exist_ok=True)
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

    # 1. Full 8.6V LRA headroom (255) matching stock Flyme AAC RichTap calibration
    source=_replace_exact(
        source,
        '    float maxCeiling = isContinuousLong ? 245.0f : 225.0f;\n    float minFloor = 24.0f;',
        '    float maxCeiling = 255.0f;\n    float minFloor = 36.0f;',
    )

    # 2. Match stock Flyme 12.5.1 /vendor/etc/aac/*.he predefined effect intensities
    source=_replace_exact(
        source,
        '''        case 0: // EFFECT_CLICK / tap.normal (Meizu D_click.he)
            p.count = 1; p.nominalDurMs = 15;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 82, 75, 0};
            return p;

        case 1: // EFFECT_DOUBLE_CLICK / alert (Meizu 81_fingerprint_error.he)
            p.count = 2; p.nominalDurMs = 82;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 86, 70, 0};
            p.events[1] = {HE_TYPE_TRANSIENT, 58, 92, 56, 0};
            return p;

        case 2: // EFFECT_TICK / tap.light / clock_tick (Meizu 4_dot.he)
            p.count = 1; p.nominalDurMs = 10;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 56, 82, 0};
            return p;

        case 3: // EFFECT_THUD / popup.normal (Meizu 10_back.he)
            p.count = 1; p.nominalDurMs = 20;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 82, 48, 0};
            return p;

        case 4: // EFFECT_POP / popup.light (Meizu 11_gesture.he)
            p.count = 1; p.nominalDurMs = 14;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 72, 68, 0};
            return p;

        case 5: // EFFECT_HEAVY_CLICK / long.press (Meizu 3_press.he)
            p.count = 1; p.nominalDurMs = 24;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 96, 50, 0};
            return p;

        case 21: // EFFECT_TEXTURE_TICK / micro detent (Meizu 7_volume.he)
            p.count = 1; p.nominalDurMs = 9;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 44, 84, 0};
            return p;''',
        '''        case 0: // EFFECT_CLICK / tap.normal (Flyme D_click.he: 100/75)
            p.count = 1; p.nominalDurMs = 15;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 100, 75, 0};
            return p;

        case 1: // EFFECT_DOUBLE_CLICK / alert (Flyme 81_fingerprint_error.he: 90/70 + 90/56)
            p.count = 2; p.nominalDurMs = 82;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 92, 70, 0};
            p.events[1] = {HE_TYPE_TRANSIENT, 58, 96, 56, 0};
            return p;

        case 2: // EFFECT_TICK / tap.light / clock_tick (Flyme 4_dot.he: 70/80)
            p.count = 1; p.nominalDurMs = 12;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 74, 80, 0};
            return p;

        case 3: // EFFECT_THUD / popup.normal (Flyme 10_back.he: 85/55)
            p.count = 1; p.nominalDurMs = 20;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 90, 52, 0};
            return p;

        case 4: // EFFECT_POP / popup.light (Flyme 11_gesture.he: 75/65)
            p.count = 1; p.nominalDurMs = 15;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 82, 65, 0};
            return p;

        case 5: // EFFECT_HEAVY_CLICK / long.press (Flyme 3_press.he: 100/50)
            p.count = 1; p.nominalDurMs = 24;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 100, 50, 0};
            return p;

        case 21: // EFFECT_TEXTURE_TICK / micro detent (Flyme crisp tick)
            p.count = 1; p.nominalDurMs = 10;
            p.events[0] = {HE_TYPE_TRANSIENT, 0, 62, 78, 0};
            return p;''',
    )

    # 3. Avoid double-attenuation on PixelOS default MEDIUM strength
    source=_replace_exact(
        source,
        '''            float strengthScale = 0.80f;
            if (strengthEnum <= 0) strengthScale = 0.55f;      // LIGHT
            else if (strengthEnum == 1) strengthScale = 0.80f; // MEDIUM
            else strengthScale = 1.00f;                        // STRONG''',
        '''            float strengthScale = 0.95f;
            if (strengthEnum <= 0) strengthScale = 0.75f;      // LIGHT
            else if (strengthEnum == 1) strengthScale = 0.95f; // MEDIUM (PixelOS default)
            else strengthScale = 1.05f;                        // STRONG''',
    )

    # 4. Lift TX_COMPOSE primitive scaling so Launcher/SystemUI compositions feel punchy like Flyme
    source=_replace_exact(
        source,
        '''                int32_t inten = clampi((int32_t)lroundf(clampf(scale, 0.05f, 1.0f) * 95.0f), 15, 100);
                MEngineEvent ev = {HE_TYPE_TRANSIENT, curTimeMs, inten, 75, 0};
                int32_t dur = primitiveDurationMs(primitive);
                switch (primitive) {
                    case 2: ev.frequency = 45; break; // THUD
                    case 3: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 60; ev.durationMs = dur; break;
                    case 4: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 70; ev.durationMs = dur; break;
                    case 5: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 55; ev.durationMs = dur; break;
                    case 6: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 45; ev.durationMs = dur; break;
                    case 7: ev.frequency = 86; ev.intensity = clampi((inten * 65) / 100, 15, 80); break;
                    case 8: ev.frequency = 50; ev.intensity = clampi((inten * 75) / 100, 15, 90); break;
                    default: ev.frequency = 76; break; // CLICK
                }''',
        '''                int32_t inten = clampi((int32_t)lroundf(powf(clampf(scale, 0.05f, 1.0f), 0.72f) * 100.0f), 32, 100);
                MEngineEvent ev = {HE_TYPE_TRANSIENT, curTimeMs, inten, 75, 0};
                int32_t dur = primitiveDurationMs(primitive);
                switch (primitive) {
                    case 2: ev.frequency = 48; break; // THUD
                    case 3: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 60; ev.durationMs = dur; break;
                    case 4: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 70; ev.durationMs = dur; break;
                    case 5: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 55; ev.durationMs = dur; break;
                    case 6: ev.type = HE_TYPE_CONTINUOUS; ev.frequency = 45; ev.durationMs = dur; break;
                    case 7: ev.frequency = 82; ev.intensity = clampi((inten * 80) / 100, 30, 92); break;
                    case 8: ev.frequency = 52; ev.intensity = clampi((inten * 88) / 100, 35, 96); break;
                    default: ev.frequency = 75; break; // CLICK
                }''',
    )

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
    print("PixelOS mEngine standard AIDL service (Flyme-tuned gain/curves) verified",flush=True)
