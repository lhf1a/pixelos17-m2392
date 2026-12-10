package com.meizu.server;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.graphics.PorterDuff;
import android.graphics.Rect;
import android.hardware.display.DisplayManager;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.PowerManager;
import android.os.Process;
import android.os.SystemClock;
import android.util.Log;
import android.view.Display;
import android.view.KeyEvent;
import android.view.Surface;
import android.view.SurfaceControl;

import java.io.BufferedReader;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FileReader;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * PixelOS 17 optical UDFPS hardware + brightness-compensated dim layer bridge for
 * Meizu 20 INFINITY (m2392, Goodix GW9628 HIDL 2.1 + BOE NT37290 Global HBM).
 *
 * All surface transactions and sysfs HBM transitions execute sequentially on a single
 * high-priority HandlerThread (MeizuUdfpsWorker) inside system_server, guaranteeing
 * strict hardware frame ordering with zero press/release flashes across Lockscreen,
 * BiometricPrompt, Enrollment, AOD (30 Hz), Screen-Off, Landscape, and 912x2128 / 1368x3192:
 *
 *   Press:
 *     1. Compute exact dimAlpha from hardware 12-bit DBV (/sys/class/backlight/panel0-backlight/brightness)
 *        using stock Flyme 12.5.1 NT37290_BOE / NT37290_BOE_PVT nits LUT:
 *          alpha = 1 - (currentNits / HBM_NITS)^(1 / 2.2)
 *     2. Commit meizu_fod_dim (0x7fffffef) + meizu_fod_spotlight (0x7ffffff0) via Transaction.apply(true)
 *        (returns once SurfaceFlinger has latched the dimmed frame for the current VSYNC)
 *     3. Immediately enable HBM (/sys/kernel/display_drivers/hbm = 1) so DDIC DBV and dimmed frame
 *        land on the same TE/VSYNC window (zero black gap, zero white flash) -> XJSD UI_READY ->
 *        35ms settle -> XJSD FINGER_DOWN
 *
 *   Release (immediate on onAuthenticated / onEnrollResult / onError / GOODIX_VENDOR_FINGER_UP / onFingerUp):
 *     1. Write fp_result=1 on auth success; send XJSD FINGER_UP + UI_DISAPPEAR
 *     2. Disable HBM (/sys/kernel/display_drivers/hbm = 0) FIRST (blocks until DSI DCS 51 is sent)
 *     3. Immediately hide meizu_fod_dim + meizu_fod_spotlight via Transaction.apply(true) so normal DBV
 *        and overlay removal land on the same VSYNC window; clear ofp_press_status=0
 */
public final class MeizuUdfpsHelper {
    private static final String TAG = "MeizuUdfpsHelper";

    private static final String XJSD_IFACE = "vendor.xjsd.hardware.fingerprint@2.1::IXjsdFingerprint";
    private static final int XJSD_TX_SEND_CUSTOMIZED_CMD = 1;
    private static final int XJSD_CMD_TYPE = 10;
    private static final int XJSD_UI_READY = 0x647;
    private static final int XJSD_FINGER_DOWN = 0x600;
    private static final int XJSD_FINGER_UP = 0x601;
    private static final int XJSD_UI_DISAPPEAR = 0x648;

    private static final String PATH_HBM = "/sys/kernel/display_drivers/hbm";
    private static final String PATH_OFP_PRESS = "/sys/kernel/display_drivers/ofp_press_status";
    private static final String PATH_FP_RESULT = "/sys/kernel/display_drivers/fp_result";
    private static final String PATH_PANEL_STATUS = "/sys/kernel/display_drivers/panel_status";
    private static final String PATH_PANEL_INFO = "/sys/kernel/display_drivers/panel_info";
    private static final String PATH_CMDLINE = "/proc/cmdline";
    private static final String PATH_BACKLIGHT = "/sys/class/backlight/panel0-backlight/brightness";
    private static final String PATH_GOODIX_FOD_EN = "/sys/devices/platform/goodix_ts.0/fod_en";
    private static final String PATH_GESTURE_CONTROL = "/sys/devices/platform/mx-gs/gesture_control";
    private static final int SCANCODE_MEIZU_FOD = 0x272;
    private static final int GESTURE_BIT_FOD = (1 << 24);
    private static final int GESTURE_BIT_ENABLE = (1 << 31);

    // Hardware-exact m2392 GW9628 coordinates from stock Flyme 12.5.1 framework-res:
    // config_udfps_sensor_props = [684, 2281, 132], fingerprint_down_mars = 275x275 solid white
    private static final float NATIVE_WIDTH = 1368.0f;
    private static final float NATIVE_HEIGHT = 3192.0f;
    private static final float CENTER_X = 684.0f;
    private static final float CENTER_Y = 2281.0f;
    private static final int SPOT_RADIUS = 136;
    private static final int SPOT_SIZE = 280;
    private static final int TOP_LAYER = 0x7ffffff0;
    private static final int DIM_LAYER = TOP_LAYER - 1;
    private static final Rect FULL_DIM_CROP = new Rect(0, 0, 4096, 4096);
    private static final float[] BLACK_RGB = new float[] { 0.0f, 0.0f, 0.0f };

    // Stock Flyme 12.5.1 NT37290_BOE (non-PVT) 12-bit (0..4095) normalized brightness -> nits LUT
    private static final float[] BRIGHTNESS_POINTS_STD = new float[] {
        0.000854597f, 0.003663004f, 0.007326007f, 0.024420024f, 0.043956044f,
        0.058608059f, 0.085470085f, 0.122100122f, 0.183150183f, 0.244200244f,
        0.305250305f, 0.366300366f, 0.488400488f, 0.610500611f, 0.732600733f,
        0.858363858f, 0.858608059f, 0.915750916f, 0.976800977f, 1.000000000f
    };
    private static final float[] NITS_POINTS_STD = new float[] {
        2.0f, 3.98f, 5.84f, 16.2f, 30.87f,
        40.2f, 60.13f, 85.2f, 123.7f, 164.5f,
        200.7f, 243.5f, 326.7f, 402.2f, 489.0f,
        580.4f, 585.5f, 831.0f, 1141.0f, 1273.0f
    };
    // DBV 0x0F46 (3910) on NT37290_BOE: linear interp (3750->831, 4000->1141) = 1029.4 nits
    private static final double HBM_NITS_STD = 1029.4;

    // Stock Flyme 12.5.1 NT37290_BOE_PVT (retail PVT) gamma 12-bit (0..4095) -> nits LUT
    private static final float[] BRIGHTNESS_POINTS_PVT = new float[] {
        0.000854597f, 0.001953602f, 0.012210012f, 0.024420024f, 0.048840049f,
        0.061050061f, 0.073260073f, 0.085470085f, 0.097680098f, 0.109890110f,
        0.122100122f, 0.134310134f, 0.146520147f, 0.158730159f, 0.170940171f,
        0.183150183f, 0.195360195f, 0.207570208f, 0.219780220f, 0.231990232f,
        0.244200244f, 0.268620269f, 0.293040293f, 0.317460317f, 0.341880342f,
        0.366300366f, 0.402930403f, 0.439560440f, 0.476190476f, 0.512820513f,
        0.549450549f, 0.586080586f, 0.622710623f, 0.659340659f, 0.695970696f,
        0.732600733f, 0.769230769f, 0.805860806f, 0.842490842f, 0.858363858f,
        1.000000000f
    };
    private static final float[] NITS_POINTS_PVT = new float[] {
        1.8f, 2.007f, 2.311f, 2.71f, 3.651f,
        4.271f, 5.032f, 5.847f, 6.91f, 8.543f,
        10.17f, 11.88f, 14.02f, 16.29f, 18.78f,
        21.64f, 23.75f, 29.01f, 34.09f, 38.87f,
        43.1f, 51.19f, 58.01f, 69.37f, 81.02f,
        91.72f, 111.6f, 134.7f, 160.9f, 190.6f,
        220.9f, 254.0f, 292.2f, 332.7f, 374.0f,
        419.3f, 466.2f, 516.2f, 570.2f, 595.2f,
        1273.0f
    };
    // DBV 0x0F46 (3910) on NT37290_BOE_PVT: linear interp (3515->595.2, 4095->1273.0) = 1056.8 nits
    private static final double HBM_NITS_PVT = 1056.8;
    private static final double INV_GAMMA = 1.0 / 2.2;

    private static final float MAX_AWAKE_DIM_ALPHA = 0.93f;
    private static final float MIN_DOZE_DIM_ALPHA = 0.95f;
    private static final float MAX_DOZE_DIM_ALPHA = 0.98f;

    private static final long HBM_SETTLE_MS = 35L;
    private static final long HBM_SETTLE_AOD_MS = 160L;
    private static final long WATCHDOG_MS = 1500L;

    // BOE NT37290 hardware lowest DRM refresh rate (30 Hz) for non-fullscreen AOD
    private static final float DOZE_MIN_REFRESH_RATE = 30.0f;
    private static final int VOTE_PRIORITY_LAYOUT_LIMITED_REFRESH_RATE = 16;
    private static final int VOTE_PRIORITY_LAYOUT_LIMITED_FRAME_RATE = 17;
    private static final int DISPLAY_STATE_DOZE = 3;
    private static final int DISPLAY_STATE_DOZE_SUSPEND = 4;
    private static final int DISPLAY_STATE_ON_SUSPEND = 6;

    // AOSP BiometricFingerprintConstants
    private static final int FINGERPRINT_ACQUIRED_VENDOR = 6;
    private static final int FINGERPRINT_ACQUIRED_START = 7;
    private static final int GOODIX_VENDOR_FINGER_DOWN = 2; // GF_HAL acquired_info=1002
    private static final int GOODIX_VENDOR_FINGER_UP = 3;   // GF_HAL acquired_info=1003

    private static final Object LOCK = new Object();
    private static final Object UDFPS_TOKEN = new Object();
    private static Handler sHandler;
    private static long sGen;
    private static boolean sPressed;
    private static boolean sOverlayVisible;
    private static boolean sHbmOn;
    private static boolean sOfpPressActive;
    private static boolean sFingerDownSent;
    private static long sLastFramePeriodMs = 9L;
    private static boolean sLastWasDoze;
    private static volatile boolean sAuthSessionActive;
    private static volatile boolean sAodFodPressed;

    private static Object sXjsdBinder;
    private static volatile boolean sDozeVoteActive;
    private static volatile int sCachedDisplayState = Display.STATE_ON;
    private static volatile Context sSystemContext;
    private static volatile DisplayManager sDisplayManager;
    private static volatile PowerManager.WakeLock sFodWakeLock;
    private static volatile Boolean sIsPvtPanel;

    // SurfaceFlinger layers & reflected hidden methods (accessed only on MeizuUdfpsWorker)
    private static SurfaceControl sDimSc;
    private static Surface sDimFallbackSurface;
    private static boolean sDimIsColorLayer;
    private static SurfaceControl sSpotSc;
    private static Surface sSpotSurface;
    private static boolean sScMethodsResolved;
    private static Method sApplySync;
    private static Method sSetTrusted;
    private static Method sSetLayerStack;
    private static Method sSetColorLayer;
    private static Method sSetColor;
    private static Method sSetMatrix;
    private static Method sSetOpaque;

    private static volatile Method sOnAcquiredMethod;
    private static volatile Method sGetBrightnessMethod;
    private static volatile boolean sGetBrightnessChecked;

    private MeizuUdfpsHelper() {}

    /**
     * Called from SystemServer right after MeizuCompatHelper.registerDeviceStateService(Context).
     * Caches system context and pre-warms SurfaceControl layers once SurfaceFlinger is ready.
     */
    public static void init(Context context) {
        if (context != null) {
            sSystemContext = context;
        }
        getHandler().post(() -> prewarmSurfaces(0));
    }

    private static void prewarmSurfaces(int attempt) {
        isPvtPanel();
        if (ensureSurfaces()) {
            Log.i(TAG, "UDFPS dim+spotlight surfaces ready (colorLayer=" + sDimIsColorLayer + ")");
            return;
        }
        if (attempt < 40) {
            getHandler().postDelayed(() -> prewarmSurfaces(attempt + 1), 250L);
        } else {
            Log.w(TAG, "Failed to prewarm UDFPS surfaces after 40 attempts");
        }
    }

    /**
     * Called from HidlToAidlCallbackConverter.onAcquired_2_2(long, int, int).
     * Goodix GW9628 sends (VENDOR=6, vendorCode=2 [1002]) right at FingerDown BEFORE
     * its ~127ms optical capture. Remap (6, 2) -> (7, 0) so SystemUI keeps illumination
     * alive, and on (6, 3) [1003 = finger up] drop forwarding and release HBM immediately.
     */
    public static void onHidlAcquired(Object aidlResponseHandler, int acquiredInfo, int vendorCode) {
        if (aidlResponseHandler == null) {
            return;
        }
        if (acquiredInfo == FINGERPRINT_ACQUIRED_VENDOR) {
            if (vendorCode == GOODIX_VENDOR_FINGER_DOWN) {
                acquiredInfo = FINGERPRINT_ACQUIRED_START;
                vendorCode = 0;
            } else if (vendorCode == GOODIX_VENDOR_FINGER_UP) {
                releaseNow(false);
                return;
            }
        }
        try {
            Method m = sOnAcquiredMethod;
            if (m == null) {
                m = aidlResponseHandler.getClass().getMethod("onAcquired", int.class, int.class);
                sOnAcquiredMethod = m;
            }
            m.invoke(aidlResponseHandler, acquiredInfo, vendorCode);
        } catch (Throwable t) {
            Log.w(TAG, "onHidlAcquired(" + acquiredInfo + ", " + vendorCode + ") failed: " + t);
        }
    }

    /**
     * Called from HidlToAidlCallbackConverter.onAuthenticated(long, int fingerId, int, ArrayList).
     * Optical image capture is complete as soon as Goodix reports match or non-match;
     * release HBM immediately instead of waiting for SystemUI onFingerUp or watchdog.
     */
    public static void onHidlAuthenticated(int fingerId) {
        releaseNow(fingerId != 0);
        if (fingerId != 0) {
            onAuthSessionChanged(false);
        }
    }

    /**
     * Called from HidlToAidlCallbackConverter.onEnrollResult(long, int, int, int remaining).
     * Releases HBM immediately once each enrollment capture finishes.
     */
    public static void onHidlEnrollResult(int remaining) {
        releaseNow(remaining == 0);
    }

    /**
     * Called from HidlToAidlCallbackConverter.onError(long, int error, int vendorCode).
     */
    public static void onHidlError(int error) {
        releaseNow(false);
        onAuthSessionChanged(false);
    }

    /**
     * Called from DisplayModeDirector$BrightnessObserver.setDefaultDisplayState(int).
     * Drops default display physical & render refresh rates to the BOE NT37290 hardware
     * minimum timing (30 Hz) during DOZE / DOZE_SUSPEND, and releases the vote on wake.
     */
    public static void onDefaultDisplayStateChanged(Object displayModeDirector, int state) {
        sCachedDisplayState = state;
        if (displayModeDirector == null) {
            return;
        }
        final boolean isDoze = (state == DISPLAY_STATE_DOZE
                || state == DISPLAY_STATE_DOZE_SUSPEND
                || state == DISPLAY_STATE_ON_SUSPEND);
        if (isDoze == sDozeVoteActive) {
            return;
        }
        sDozeVoteActive = isDoze;
        getHandler().post(() -> applyDozeRefreshRateVote(displayModeDirector, isDoze));
    }

    private static void applyDozeRefreshRateVote(Object displayModeDirector, boolean isDoze) {
        try {
            Field storageField = displayModeDirector.getClass().getDeclaredField("mVotesStorage");
            storageField.setAccessible(true);
            Object storage = storageField.get(displayModeDirector);
            if (storage == null) {
                return;
            }
            Class<?> voteCls = Class.forName("com.android.server.display.mode.Vote");
            Method updateVote = storage.getClass().getMethod("updateVote", int.class, int.class, voteCls);
            Object physVote = null;
            Object renderVote = null;
            if (isDoze) {
                physVote = voteCls.getMethod("forPhysicalRefreshRates", float.class, float.class)
                        .invoke(null, 0.0f, DOZE_MIN_REFRESH_RATE);
                renderVote = voteCls.getMethod("forRenderFrameRates", float.class, float.class)
                        .invoke(null, 0.0f, DOZE_MIN_REFRESH_RATE);
            }
            updateVote.invoke(storage, 0, VOTE_PRIORITY_LAYOUT_LIMITED_REFRESH_RATE, physVote);
            updateVote.invoke(storage, 0, VOTE_PRIORITY_LAYOUT_LIMITED_FRAME_RATE, renderVote);
        } catch (Throwable t) {
            Log.w(TAG, "applyDozeRefreshRateVote(" + isDoze + ") failed: " + t);
        }
    }

    private static Handler getHandler() {
        synchronized (LOCK) {
            if (sHandler == null) {
                HandlerThread ht = new HandlerThread(
                        "MeizuUdfpsWorker", Process.THREAD_PRIORITY_URGENT_DISPLAY);
                ht.start();
                sHandler = new Handler(ht.getLooper());
            }
            return sHandler;
        }
    }

    /**
     * Called from FingerprintAuthenticationClient.startHalOperation() / stopHalOperation().
     * Enables Goodix low-power FOD gesture reporting (0x272) during active auth sessions
     * so tapping the fingerprint icon in AOD unlocks directly without waking first.
     */
    public static void onAuthSessionChanged(boolean active) {
        sAuthSessionActive = active;
        if (!active && sAodFodPressed) {
            sAodFodPressed = false;
            releaseNow(false);
        }
        getHandler().post(() -> syncTouchFod(active));
    }

    /**
     * Called at entry of PhoneWindowManager.interceptKeyBeforeQueueing(KeyEvent, int).
     * Consumes Meizu Goodix FOD scan code 0x272 (626) so it never leaks to apps, and
     * drives optical FOD capture directly while the display is in AOD / DOZE.
     */
    public static boolean interceptFodKey(KeyEvent event) {
        if (event == null || event.getScanCode() != SCANCODE_MEIZU_FOD) {
            return false;
        }
        final int action = event.getAction();
        if (action == KeyEvent.ACTION_DOWN) {
            if (event.getRepeatCount() == 0 && sAuthSessionActive && isDozeState(queryDisplayState())) {
                sAodFodPressed = true;
                acquireFodWakeLock();
                onFingerDown();
            }
        } else if (action == KeyEvent.ACTION_UP) {
            if (sAodFodPressed) {
                sAodFodPressed = false;
                onFingerUp();
            }
        }
        return true;
    }

    private static void acquireFodWakeLock() {
        try {
            PowerManager.WakeLock wl = sFodWakeLock;
            if (wl == null) {
                Context ctx = getSystemContext();
                if (ctx == null) {
                    return;
                }
                PowerManager pm = ctx.getSystemService(PowerManager.class);
                if (pm == null) {
                    return;
                }
                wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "MeizuUdfpsHelper:FOD");
                wl.setReferenceCounted(false);
                sFodWakeLock = wl;
            }
            wl.acquire(WATCHDOG_MS + 500L);
        } catch (Throwable ignored) {}
    }

    private static void releaseFodWakeLock() {
        PowerManager.WakeLock wl = sFodWakeLock;
        if (wl != null) {
            try {
                if (wl.isHeld()) {
                    wl.release();
                }
            } catch (Throwable ignored) {}
        }
    }

    private static int queryDisplayState() {
        int st = sCachedDisplayState;
        DisplayManager dm = getDisplayManager();
        if (dm != null) {
            try {
                Display d = dm.getDisplay(Display.DEFAULT_DISPLAY);
                if (d != null) {
                    int ds = d.getState();
                    if (ds != Display.STATE_UNKNOWN) {
                        st = ds;
                    }
                }
            } catch (Throwable ignored) {}
        }
        return st;
    }

    private static void syncTouchFod(boolean enable) {
        writeSysfs(PATH_GOODIX_FOD_EN, enable ? "1" : "0");
        int curMask = 0;
        String hex = readFirstLine(PATH_GESTURE_CONTROL);
        if (hex != null && !hex.isEmpty()) {
            try {
                curMask = (int) Long.parseLong(hex.trim(), 16);
            } catch (Throwable ignored) {}
        }
        int next = curMask & ~GESTURE_BIT_ENABLE;
        if (enable) {
            next |= GESTURE_BIT_FOD;
        } else {
            next &= ~GESTURE_BIT_FOD;
        }
        int control = (next != 0) ? (next | GESTURE_BIT_ENABLE) : 0;
        byte[] le = new byte[] {
            (byte) (control & 0xff),
            (byte) ((control >>> 8) & 0xff),
            (byte) ((control >>> 16) & 0xff),
            (byte) ((control >>> 24) & 0xff),
        };
        try (FileOutputStream fos = new FileOutputStream(PATH_GESTURE_CONTROL)) {
            fos.write(le);
        } catch (Throwable t) {
            Log.w(TAG, "write(" + PATH_GESTURE_CONTROL + ", 0x" + Integer.toHexString(control) + ") failed: " + t.getMessage());
        }
    }

    public static void onFingerDown() {
        final long myGen;
        synchronized (LOCK) {
            sGen++;
            myGen = sGen;
            sPressed = true;
            LOCK.notifyAll();
        }
        Handler h = getHandler();
        h.removeCallbacksAndMessages(UDFPS_TOKEN);
        h.postAtTime(() -> handleFingerDown(myGen), UDFPS_TOKEN, SystemClock.uptimeMillis());
    }

    public static void onFingerUp() {
        releaseNow(false);
    }

    private static void releaseNow(boolean authSuccess) {
        sAodFodPressed = false;
        final long myGen;
        final boolean needWork;
        synchronized (LOCK) {
            needWork = sPressed || sHbmOn || sOverlayVisible || sOfpPressActive || sFingerDownSent;
            if (!needWork && !authSuccess) {
                return;
            }
            sGen++;
            myGen = sGen;
            sPressed = false;
            LOCK.notifyAll();
        }
        Handler h = getHandler();
        h.removeCallbacksAndMessages(UDFPS_TOKEN);
        h.postAtTime(() -> handleRelease(myGen, authSuccess), UDFPS_TOKEN, SystemClock.uptimeMillis());
    }

    private static void handleFingerDown(long myGen) {
        synchronized (LOCK) {
            if (myGen != sGen || !sPressed) {
                return;
            }
        }

        // 1. Query display state, active refresh rate, and current physical mode dimensions
        boolean panelOff = (readSysfsInt(PATH_PANEL_STATUS, 1) == 0);
        int displayState = sCachedDisplayState;
        float refreshRate = isDozeState(displayState) ? DOZE_MIN_REFRESH_RATE : 120.0f;
        int physW = (int) NATIVE_WIDTH;
        int physH = (int) NATIVE_HEIGHT;

        DisplayManager dm = getDisplayManager();
        if (dm != null) {
            try {
                Display d = dm.getDisplay(Display.DEFAULT_DISPLAY);
                if (d != null) {
                    int st = d.getState();
                    if (st != Display.STATE_UNKNOWN) {
                        displayState = st;
                    }
                    Display.Mode mode = d.getMode();
                    if (mode != null) {
                        float rr = mode.getRefreshRate();
                        if (rr >= 24.0f && rr <= 240.0f) {
                            refreshRate = rr;
                        }
                        int mw = mode.getPhysicalWidth();
                        int mh = mode.getPhysicalHeight();
                        if (mw > 0 && mh > 0) {
                            physW = mw;
                            physH = mh;
                        }
                    }
                }
            } catch (Throwable ignored) {}
        }
        final boolean inDoze = isDozeState(displayState);
        if (inDoze && refreshRate > DOZE_MIN_REFRESH_RATE) {
            refreshRate = DOZE_MIN_REFRESH_RATE;
        }
        long framePeriodMs = (long) Math.ceil(1000.0 / Math.max(30.0f, refreshRate));
        sLastFramePeriodMs = framePeriodMs;
        sLastWasDoze = inDoze;

        // 2. Compute exact brightness-compensated dim alpha using hardware 12-bit DBV
        float dimAlpha = computeDimAlpha(panelOff, displayState, dm);

        // 3. Signal press status and commit dim layer + optical spotlight, waiting on
        //    TransactionCommittedListener so SurfaceFlinger has actually submitted the dimmed
        //    frame to HWC/DRM before enabling Global HBM (zero bright flash, zero multi-frame black flash).
        writeSysfs(PATH_FP_RESULT, "0");
        boolean pressOk = writeSysfs(PATH_OFP_PRESS, "1");
        synchronized (LOCK) {
            sOfpPressActive = pressOk;
            if (myGen != sGen || !sPressed) {
                cleanupLocked(false);
                return;
            }
        }

        CountDownLatch commitLatch = new CountDownLatch(1);
        boolean shown = showOverlayWithCommit(dimAlpha, physW, physH, commitLatch);
        synchronized (LOCK) {
            sOverlayVisible = shown;
            if (myGen != sGen || !sPressed) {
                cleanupLocked(false);
                return;
            }
        }
        if (shown) {
            long commitTimeoutMs = Math.min(80L, Math.max(25L, framePeriodMs * 2L));
            try {
                commitLatch.await(commitTimeoutMs, TimeUnit.MILLISECONDS);
            } catch (InterruptedException ignored) {}
            // TransactionCommittedListener fires when SF latches the layer and begins HWC
            // composition (~4-6ms @ 120Hz, ~25-34ms @ 30Hz AOD before DDIC GRAM receives the
            // dimmed frame), whereas hbm=1 goes direct over DSI in ~1ms. Waiting ~3/4 frame
            // awake (6ms @ 120Hz) and >1 full frame in 30Hz AOD (38ms) ensures the dimmed
            // frame reaches GRAM before HBM fires (zero bright flash in both awake and AOD).
            long postCommitMs = inDoze
                    ? Math.min(48L, Math.max(34L, framePeriodMs + 4L))
                    : Math.min(12L, Math.max(6L, (framePeriodMs * 3L) / 4L));
            SystemClock.sleep(postCommitMs);
            synchronized (LOCK) {
                if (myGen != sGen || !sPressed) {
                    cleanupLocked(false);
                    return;
                }
            }
        }

        // 4. Immediately enable Global HBM (kernel display_lock serializes right after DRM frame)
        //    and notify Goodix XJSD HAL.
        boolean hbmOk = writeSysfs(PATH_HBM, "1");
        synchronized (LOCK) {
            sHbmOn = hbmOk;
            if (myGen != sGen || !sPressed) {
                cleanupLocked(false);
                return;
            }
        }
        int hbmMode = readSysfsInt(PATH_HBM, isDozeState(displayState) ? 2 : 1);
        long settleMs = (hbmMode == 2 || isDozeState(displayState)) ? HBM_SETTLE_AOD_MS : HBM_SETTLE_MS;
        sendXjsd(XJSD_UI_READY);

        getHandler().postAtTime(() -> {
            synchronized (LOCK) {
                if (myGen != sGen || !sPressed) {
                    return;
                }
                sFingerDownSent = true;
            }
            sendXjsd(XJSD_FINGER_DOWN);
        }, UDFPS_TOKEN, SystemClock.uptimeMillis() + settleMs);

        getHandler().postAtTime(() -> {
            boolean needReset;
            synchronized (LOCK) {
                needReset = (myGen == sGen && sPressed);
                if (needReset) {
                    sGen++;
                    sPressed = false;
                    LOCK.notifyAll();
                }
            }
            if (needReset) {
                Log.w(TAG, "UDFPS press watchdog expired; releasing HBM");
                cleanupLocked(false);
            }
        }, UDFPS_TOKEN, SystemClock.uptimeMillis() + WATCHDOG_MS);
    }

    private static void handleRelease(long myGen, boolean authSuccess) {
        synchronized (LOCK) {
            if (myGen != sGen) {
                return;
            }
        }
        cleanupLocked(authSuccess);
    }

    private static void cleanupLocked(boolean authSuccess) {
        final boolean sentDown;
        final boolean hbmWasOn;
        final boolean overlayWasVisible;
        final boolean ofpWasActive;
        synchronized (LOCK) {
            sentDown = sFingerDownSent;
            hbmWasOn = sHbmOn;
            overlayWasVisible = sOverlayVisible;
            ofpWasActive = sOfpPressActive;
            sFingerDownSent = false;
            sHbmOn = false;
            sOverlayVisible = false;
            sOfpPressActive = false;
        }

        if (authSuccess) {
            writeSysfs(PATH_FP_RESULT, "1");
        }
        if (sentDown) {
            sendXjsd(XJSD_FINGER_UP);
        }
        if (sentDown || hbmWasOn || ofpWasActive) {
            sendXjsd(XJSD_UI_DISAPPEAR);
        }

        // Turn HBM OFF first (kernel synchronously sends DCS 51 <restore_bl> over DSI before
        // returning). Because hideOverlaySync() traverses SF->HWC->DRM (~1 frame), a brief
        // half-frame guard (4ms @ 120Hz) ensures normal DBV is already latched before the dim
        // layer clears without introducing a multi-frame black flash.
        if (hbmWasOn) {
            writeSysfs(PATH_HBM, "0");
            if (overlayWasVisible) {
                long capMs = sLastWasDoze ? (authSuccess ? 12L : 20L) : (authSuccess ? 4L : 8L);
                long postHbmWaitMs = Math.min(capMs, Math.max(3L, framePeriodMsForRelease()));
                SystemClock.sleep(postHbmWaitMs);
            }
        }
        if (overlayWasVisible) {
            hideOverlaySync();
        }
        if (ofpWasActive) {
            writeSysfs(PATH_OFP_PRESS, "0");
        }
        releaseFodWakeLock();
    }

    private static long framePeriodMsForRelease() {
        return Math.max(3L, sLastFramePeriodMs / 2L);
    }

    private static boolean isDozeState(int state) {
        return state == DISPLAY_STATE_DOZE
                || state == DISPLAY_STATE_DOZE_SUSPEND
                || state == DISPLAY_STATE_ON_SUSPEND;
    }

    private static Context getSystemContext() {
        Context ctx = sSystemContext;
        if (ctx != null) {
            return ctx;
        }
        try {
            Class<?> atCls = Class.forName("android.app.ActivityThread");
            Object at = atCls.getMethod("currentActivityThread").invoke(null);
            if (at == null) {
                return null;
            }
            ctx = (Context) atCls.getMethod("getSystemContext").invoke(at);
            if (ctx != null) {
                sSystemContext = ctx;
            }
        } catch (Throwable ignored) {}
        return ctx;
    }

    private static DisplayManager getDisplayManager() {
        DisplayManager dm = sDisplayManager;
        if (dm != null) {
            return dm;
        }
        Context ctx = getSystemContext();
        if (ctx == null) {
            return null;
        }
        dm = ctx.getSystemService(DisplayManager.class);
        if (dm != null) {
            sDisplayManager = dm;
        }
        return dm;
    }

    private static boolean isPvtPanel() {
        Boolean cached = sIsPvtPanel;
        if (cached != null) {
            return cached;
        }
        boolean pvt = false;
        String info = readFirstLine(PATH_PANEL_INFO);
        if (info != null && !info.isEmpty()) {
            pvt = info.toUpperCase(Locale.ROOT).contains("PVT");
        } else {
            String cmdline = readFirstLine(PATH_CMDLINE);
            if (cmdline != null && !cmdline.isEmpty()) {
                pvt = cmdline.toLowerCase(Locale.ROOT).contains("nt37290_boe_pvt");
            }
        }
        sIsPvtPanel = pvt;
        return pvt;
    }

    private static float getHardwareNormalizedBrightness(DisplayManager dm, int displayState) {
        // Prefer direct kernel 12-bit DBV read: lock-free (~0.05ms), exact during ramps/ExtraDim/AOD
        int bl = readSysfsInt(PATH_BACKLIGHT, -1);
        if (bl > 0) {
            return Math.min(1.0f, bl / 4095.0f);
        }
        if (dm != null) {
            if (!sGetBrightnessChecked) {
                sGetBrightnessChecked = true;
                try {
                    sGetBrightnessMethod = DisplayManager.class.getMethod("getBrightness", int.class);
                } catch (Throwable ignored) {}
            }
            Method m = sGetBrightnessMethod;
            if (m != null) {
                try {
                    Object res = m.invoke(dm, Display.DEFAULT_DISPLAY);
                    if (res instanceof Float) {
                        float b = (Float) res;
                        if (!Float.isNaN(b) && b > 0.0f && b <= 1.0f) {
                            return b;
                        }
                    }
                } catch (Throwable ignored) {}
            }
        }
        return isDozeState(displayState) ? 0.004f : 0.15f;
    }

    private static float brightnessToNits(float b) {
        boolean pvt = isPvtPanel();
        float[] xs = pvt ? BRIGHTNESS_POINTS_PVT : BRIGHTNESS_POINTS_STD;
        float[] ys = pvt ? NITS_POINTS_PVT : NITS_POINTS_STD;
        if (b <= xs[0]) {
            return ys[0];
        }
        int last = xs.length - 1;
        if (b >= xs[last]) {
            return ys[last];
        }
        for (int i = 1; i <= last; i++) {
            if (b <= xs[i]) {
                float x0 = xs[i - 1];
                float x1 = xs[i];
                float y0 = ys[i - 1];
                float y1 = ys[i];
                float t = (b - x0) / (x1 - x0);
                return y0 + t * (y1 - y0);
            }
        }
        return ys[last];
    }

    private static float computeDimAlpha(boolean panelOff, int displayState, DisplayManager dm) {
        if (panelOff || displayState == Display.STATE_OFF) {
            return 1.0f;
        }
        float b = getHardwareNormalizedBrightness(dm, displayState);
        float nits = brightnessToNits(b);
        double hbmNits = isPvtPanel() ? HBM_NITS_PVT : HBM_NITS_STD;
        double ratio = Math.max(0.0, Math.min(1.0, nits / hbmNits));
        float alpha = (float) (1.0 - Math.pow(ratio, INV_GAMMA));

        if (isDozeState(displayState)) {
            if (alpha < MIN_DOZE_DIM_ALPHA) alpha = MIN_DOZE_DIM_ALPHA;
            if (alpha > MAX_DOZE_DIM_ALPHA) alpha = MAX_DOZE_DIM_ALPHA;
            return alpha;
        }

        // During early AOD fade-in (policy=DOZE, bl<=100 / ~14 nits before hardware LP1),
        // keep a stronger dim floor so the AOD clock never brightens under 1029-nit HBM.
        if (b > 0.0f && b <= (100.0f / 4095.0f) && alpha < 0.91f) {
            alpha = 0.91f;
        }
        if (alpha < 0.0f) alpha = 0.0f;
        if (alpha > MAX_AWAKE_DIM_ALPHA) alpha = MAX_AWAKE_DIM_ALPHA;
        return alpha;
    }

    private static void resolveSurfaceControlMethods() {
        if (sScMethodsResolved) {
            return;
        }
        sScMethodsResolved = true;
        try {
            sApplySync = SurfaceControl.Transaction.class.getMethod("apply", boolean.class);
        } catch (Throwable ignored) {}
        try {
            sSetTrusted = SurfaceControl.Transaction.class.getMethod(
                    "setTrustedOverlay", SurfaceControl.class, boolean.class);
        } catch (Throwable ignored) {}
        try {
            sSetLayerStack = SurfaceControl.Transaction.class.getMethod(
                    "setLayerStack", SurfaceControl.class, int.class);
        } catch (Throwable ignored) {}
        try {
            sSetColorLayer = SurfaceControl.Builder.class.getMethod("setColorLayer");
        } catch (Throwable ignored) {}
        try {
            sSetColor = SurfaceControl.Transaction.class.getMethod(
                    "setColor", SurfaceControl.class, float[].class);
        } catch (Throwable ignored) {}
        try {
            sSetMatrix = SurfaceControl.Transaction.class.getMethod(
                    "setMatrix", SurfaceControl.class,
                    float.class, float.class, float.class, float.class);
        } catch (Throwable ignored) {}
        try {
            sSetOpaque = SurfaceControl.Transaction.class.getMethod(
                    "setOpaque", SurfaceControl.class, boolean.class);
        } catch (Throwable ignored) {}
    }

    private static void applyTx(SurfaceControl.Transaction tx) {
        if (sApplySync != null) {
            try {
                sApplySync.invoke(tx, Boolean.TRUE);
                return;
            } catch (Throwable ignored) {}
        }
        tx.apply();
    }

    private static boolean ensureSurfaces() {
        resolveSurfaceControlMethods();

        // 1. Ensure optical white spotlight surface
        if (sSpotSc == null || !sSpotSc.isValid()) {
            releaseSpotSurface();
            try {
                SurfaceControl sc = new SurfaceControl.Builder()
                        .setName("meizu_fod_spotlight")
                        .setBufferSize(SPOT_SIZE, SPOT_SIZE)
                        .setFormat(PixelFormat.RGBA_8888)
                        .build();
                Surface surf = new Surface(sc);
                Canvas c = surf.lockCanvas(null);
                c.drawColor(Color.TRANSPARENT, PorterDuff.Mode.CLEAR);
                Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
                p.setColor(0xFFFFFFFF);
                p.setStyle(Paint.Style.FILL);
                c.drawCircle(SPOT_SIZE / 2.0f, SPOT_SIZE / 2.0f, (float) SPOT_RADIUS, p);
                surf.unlockCanvasAndPost(c);
                try (SurfaceControl.Transaction tx = new SurfaceControl.Transaction()) {
                    tx.setLayer(sc, TOP_LAYER);
                    tx.setAlpha(sc, 1.0f);
                    if (sSetLayerStack != null) {
                        try { sSetLayerStack.invoke(tx, sc, 0); } catch (Throwable ignored) {}
                    }
                    if (sSetTrusted != null) {
                        try { sSetTrusted.invoke(tx, sc, Boolean.TRUE); } catch (Throwable ignored) {}
                    }
                    tx.setVisibility(sc, false);
                    applyTx(tx);
                }
                sSpotSc = sc;
                sSpotSurface = surf;
            } catch (Throwable t) {
                releaseSpotSurface();
                return false;
            }
        }

        // 2. Ensure full-screen black dim layer (prefer 0-buffer ColorLayer; fallback to 1x1 black buffer)
        if (sDimSc == null || !sDimSc.isValid()) {
            releaseDimSurface();
            if (sSetColorLayer != null && sSetColor != null) {
                try {
                    SurfaceControl.Builder builder = new SurfaceControl.Builder()
                            .setName("meizu_fod_dim");
                    sSetColorLayer.invoke(builder);
                    SurfaceControl dimSc = builder.build();
                    try (SurfaceControl.Transaction tx = new SurfaceControl.Transaction()) {
                        sSetColor.invoke(tx, dimSc, BLACK_RGB);
                        if (sSetOpaque != null) {
                            try { sSetOpaque.invoke(tx, dimSc, Boolean.FALSE); } catch (Throwable ignored) {}
                        }
                        tx.setCrop(dimSc, FULL_DIM_CROP);
                        tx.setLayer(dimSc, DIM_LAYER);
                        tx.setAlpha(dimSc, 0.0f);
                        if (sSetLayerStack != null) {
                            try { sSetLayerStack.invoke(tx, dimSc, 0); } catch (Throwable ignored) {}
                        }
                        if (sSetTrusted != null) {
                            try { sSetTrusted.invoke(tx, dimSc, Boolean.TRUE); } catch (Throwable ignored) {}
                        }
                        tx.setVisibility(dimSc, false);
                        applyTx(tx);
                    }
                    sDimSc = dimSc;
                    sDimIsColorLayer = true;
                } catch (Throwable t) {
                    Log.w(TAG, "ColorLayer creation failed; falling back to 1x1 black buffer", t);
                    releaseDimSurface();
                }
            }
            if (sDimSc == null) {
                try {
                    SurfaceControl dimSc = new SurfaceControl.Builder()
                            .setName("meizu_fod_dim")
                            .setBufferSize(1, 1)
                            .setFormat(PixelFormat.RGBA_8888)
                            .build();
                    Surface surf = new Surface(dimSc);
                    Canvas c = surf.lockCanvas(null);
                    c.drawColor(Color.BLACK);
                    surf.unlockCanvasAndPost(c);
                    try (SurfaceControl.Transaction tx = new SurfaceControl.Transaction()) {
                        tx.setLayer(dimSc, DIM_LAYER);
                        tx.setAlpha(dimSc, 0.0f);
                        if (sSetMatrix != null) {
                            try {
                                sSetMatrix.invoke(tx, dimSc, 4096.0f, 0.0f, 0.0f, 4096.0f);
                            } catch (Throwable ignored) {}
                        }
                        if (sSetLayerStack != null) {
                            try { sSetLayerStack.invoke(tx, dimSc, 0); } catch (Throwable ignored) {}
                        }
                        if (sSetTrusted != null) {
                            try { sSetTrusted.invoke(tx, dimSc, Boolean.TRUE); } catch (Throwable ignored) {}
                        }
                        tx.setVisibility(dimSc, false);
                        applyTx(tx);
                    }
                    sDimSc = dimSc;
                    sDimFallbackSurface = surf;
                    sDimIsColorLayer = false;
                } catch (Throwable t) {
                    Log.w(TAG, "Fallback dim buffer creation failed", t);
                    releaseDimSurface();
                }
            }
        }
        return (sSpotSc != null && sSpotSc.isValid());
    }

    private static void releaseSpotSurface() {
        if (sSpotSurface != null) {
            try { sSpotSurface.release(); } catch (Throwable ignored) {}
            sSpotSurface = null;
        }
        if (sSpotSc != null) {
            try { sSpotSc.release(); } catch (Throwable ignored) {}
            sSpotSc = null;
        }
    }

    private static void releaseDimSurface() {
        if (sDimFallbackSurface != null) {
            try { sDimFallbackSurface.release(); } catch (Throwable ignored) {}
            sDimFallbackSurface = null;
        }
        if (sDimSc != null) {
            try { sDimSc.release(); } catch (Throwable ignored) {}
            sDimSc = null;
        }
        sDimIsColorLayer = false;
    }

    private static boolean showOverlayWithCommit(
            float dimAlpha, int physW, int physH, CountDownLatch commitLatch) {
        if (!ensureSurfaces()) {
            return false;
        }
        float scaleX = physW / NATIVE_WIDTH;
        float scaleY = physH / NATIVE_HEIGHT;
        float posX = (CENTER_X - SPOT_SIZE / 2.0f) * scaleX;
        float posY = (CENTER_Y - SPOT_SIZE / 2.0f) * scaleY;

        try (SurfaceControl.Transaction tx = new SurfaceControl.Transaction()) {
            if (sDimSc != null && sDimSc.isValid()) {
                if (dimAlpha > 0.005f) {
                    if (sSetOpaque != null) {
                        try { sSetOpaque.invoke(tx, sDimSc, Boolean.FALSE); } catch (Throwable ignored) {}
                    }
                    tx.setLayer(sDimSc, DIM_LAYER);
                    tx.setAlpha(sDimSc, dimAlpha);
                    if (sDimIsColorLayer) {
                        tx.setCrop(sDimSc, FULL_DIM_CROP);
                    } else if (sSetMatrix != null) {
                        try {
                            sSetMatrix.invoke(tx, sDimSc, 4096.0f, 0.0f, 0.0f, 4096.0f);
                        } catch (Throwable ignored) {}
                    }
                    tx.setVisibility(sDimSc, true);
                } else {
                    tx.setVisibility(sDimSc, false);
                }
            }
            tx.setPosition(sSpotSc, posX, posY);
            if (sSetMatrix != null) {
                try {
                    sSetMatrix.invoke(tx, sSpotSc, scaleX, 0.0f, 0.0f, scaleY);
                } catch (Throwable ignored) {}
            }
            tx.setLayer(sSpotSc, TOP_LAYER);
            tx.setAlpha(sSpotSc, 1.0f);
            tx.setVisibility(sSpotSc, true);
            if (commitLatch != null) {
                tx.addTransactionCommittedListener(Runnable::run, commitLatch::countDown);
            }
            tx.apply();
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "showOverlayWithCommit failed", t);
            if (commitLatch != null) {
                commitLatch.countDown();
            }
            return false;
        }
    }

    private static void hideOverlaySync() {
        if (sDimSc == null && sSpotSc == null) {
            return;
        }
        try (SurfaceControl.Transaction tx = new SurfaceControl.Transaction()) {
            if (sDimSc != null && sDimSc.isValid()) {
                tx.setVisibility(sDimSc, false);
            }
            if (sSpotSc != null && sSpotSc.isValid()) {
                tx.setVisibility(sSpotSc, false);
            }
            applyTx(tx);
        } catch (Throwable t) {
            Log.w(TAG, "hideOverlaySync failed", t);
        }
    }

    private static int readSysfsInt(String path, int fallback) {
        byte[] buf = new byte[32];
        try (FileInputStream fis = new FileInputStream(path)) {
            int n = fis.read(buf);
            if (n > 0) {
                int val = 0;
                boolean found = false;
                for (int i = 0; i < n; i++) {
                    char c = (char) buf[i];
                    if (c >= '0' && c <= '9') {
                        val = val * 10 + (c - '0');
                        found = true;
                    } else if (found) {
                        break;
                    }
                }
                if (found) {
                    return val;
                }
            }
        } catch (Throwable ignored) {}
        return fallback;
    }

    private static String readFirstLine(String path) {
        try (BufferedReader br = new BufferedReader(new FileReader(path))) {
            String line = br.readLine();
            return line != null ? line.trim() : null;
        } catch (Throwable ignored) {
            return null;
        }
    }

    private static boolean writeSysfs(String path, String value) {
        try (FileOutputStream fos = new FileOutputStream(path)) {
            fos.write(value.getBytes(StandardCharsets.US_ASCII));
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "writeSysfs(" + path + ", " + value + ") failed: " + t.getMessage());
            return false;
        }
    }

    private static boolean sendXjsd(int extra) {
        for (int attempt = 0; attempt < 2; attempt++) {
            try {
                Class<?> hwBinderCls = Class.forName("android.os.HwBinder");
                Class<?> iHwBinderCls = Class.forName("android.os.IHwBinder");
                Class<?> hwParcelCls = Class.forName("android.os.HwParcel");

                Object remote = sXjsdBinder;
                if (remote == null) {
                    Method getSvc = hwBinderCls.getMethod("getService", String.class, String.class, boolean.class);
                    remote = getSvc.invoke(null, XJSD_IFACE, "default", false);
                    if (remote == null) {
                        Log.w(TAG, "IXjsdFingerprint/default unavailable");
                        return false;
                    }
                    sXjsdBinder = remote;
                }

                Object data = hwParcelCls.getDeclaredConstructor().newInstance();
                Object reply = hwParcelCls.getDeclaredConstructor().newInstance();
                try {
                    hwParcelCls.getMethod("writeInterfaceToken", String.class).invoke(data, XJSD_IFACE);
                    hwParcelCls.getMethod("writeInt32", int.class).invoke(data, XJSD_CMD_TYPE);
                    hwParcelCls.getMethod("writeInt32", int.class).invoke(data, extra);
                    Method transact = iHwBinderCls.getMethod("transact", int.class, hwParcelCls, hwParcelCls, int.class);
                    transact.invoke(remote, XJSD_TX_SEND_CUSTOMIZED_CMD, data, reply, 0);
                    hwParcelCls.getMethod("verifySuccess").invoke(reply);
                    return true;
                } finally {
                    try {
                        hwParcelCls.getMethod("release").invoke(reply);
                    } catch (Throwable ignored) {}
                }
            } catch (Throwable t) {
                Log.w(TAG, "sendXjsd(0x" + Integer.toHexString(extra) + ") failed: " + t);
                sXjsdBinder = null;
            }
        }
        return false;
    }
}
