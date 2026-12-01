package org.skyward.m2392.hyperos;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.KeyguardManager;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.RecoverySystem;
import android.os.UserManager;
import android.util.Log;

import java.lang.reflect.Method;

public final class SwitchActivity extends Activity {
    private static final String TAG = "SkywardHyperOsSwitch";
    private static final String SWITCH_COMMAND = "--switch_system=installed\n";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        if (!canSwitch()) {
            showMessage(R.string.unavailable);
            return;
        }
        AlertDialog confirmation = new AlertDialog.Builder(this)
                .setTitle(R.string.reboot_to_hyperos)
                .setMessage(R.string.confirm_message)
                .setNegativeButton(android.R.string.cancel, (dialog, which) -> finish())
                .setPositiveButton(R.string.reboot, (dialog, which) -> requestSwitch())
                .setOnCancelListener(dialog -> finish())
                .show();
        confirmation.getButton(AlertDialog.BUTTON_POSITIVE).setFilterTouchesWhenObscured(true);
    }

    private boolean canSwitch() {
        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_SYSTEM) == 0
                || !"meizu20Inf".equals(Build.DEVICE)
                || !getSystemService(UserManager.class).isSystemUser()
                || getSystemService(KeyguardManager.class).isDeviceLocked()
                || checkSelfPermission("android.permission.RECOVERY") != PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.REBOOT) != PackageManager.PERMISSION_GRANTED) {
            return false;
        }
        try {
            Method get = Class.forName("android.os.SystemProperties").getMethod("get", String.class);
            return "_a".equals(get.invoke(null, "ro.boot.slot_suffix"));
        } catch (ReflectiveOperationException e) {
            Log.e(TAG, "Cannot read the PixelOS boot properties", e);
            return false;
        }
    }

    private void requestSwitch() {
        if (!canSwitch()) {
            showMessage(R.string.unavailable);
            return;
        }
        new Thread(() -> {
            try {
                RecoverySystem recovery = getSystemService(RecoverySystem.class);
                Method reboot = RecoverySystem.class.getDeclaredMethod(
                        "rebootRecoveryWithCommand", String.class);
                reboot.setAccessible(true);
                reboot.invoke(recovery, SWITCH_COMMAND);
            } catch (ReflectiveOperationException | RuntimeException e) {
                Log.e(TAG, "Recovery switch failed", e);
            }
            runOnUiThread(() -> {
                if (!isFinishing() && !isDestroyed()) showMessage(R.string.failed);
            });
        }, "skyward-reboot").start();
    }

    private void showMessage(int message) {
        new AlertDialog.Builder(this)
                .setTitle(R.string.reboot_to_hyperos)
                .setMessage(message)
                .setPositiveButton(android.R.string.ok, (dialog, which) -> finish())
                .setOnCancelListener(dialog -> finish())
                .show();
    }
}
