package org.skyward.m2392.hyperos;

import android.app.PendingIntent;
import android.content.Intent;
import android.service.quicksettings.TileService;

public final class SwitchTile extends TileService {
    @Override
    public void onClick() {
        unlockAndRun(() -> startActivityAndCollapse(PendingIntent.getActivity(
                this, 0, new Intent(this, SwitchActivity.class), PendingIntent.FLAG_IMMUTABLE)));
    }
}
