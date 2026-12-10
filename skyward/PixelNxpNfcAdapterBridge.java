package com.nxp.nfc;

import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.os.RemoteException;
import android.util.Log;

import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * Android 17 (NfcNciApex) compatibility bridge implementing Flyme 12.5.1's
 * com.nxp.nfc.INxpNfcAdapter wire protocol (TX 0x01..0x22) on top of Android 17's
 * standard android.nfc.INfcAdapter service, where getNfcAdapterVendorInterface()
 * has been removed from Mainline com.android.nfcservices.
 */
public final class PixelNxpNfcAdapterBridge extends Binder {
    private static final String TAG = "MzNxpNfcBridgeP17";
    private static final String DESCRIPTOR = "com.nxp.nfc.INxpNfcAdapter";

    private static final int TX_DEFAULT_ROUTE_SET = 0x01;
    private static final int TX_MIFARE_DESFIRE_ROUTE_SET = 0x02;
    private static final int TX_MIFARE_CLT_ROUTE_SET = 0x03;
    private static final int TX_NFCF_ROUTE_SET = 0x04;
    private static final int TX_GET_ACTIVE_SE_LIST = 0x05;
    private static final int TX_GET_EXTRAS_INTERFACE = 0x06;
    private static final int TX_MPOS_SET_READER_MODE = 0x07;
    private static final int TX_MPOS_GET_READER_MODE = 0x08;
    private static final int TX_STOP_POLL = 0x09;
    private static final int TX_CHANGE_DISCOVERY_TECH = 0x0a;
    private static final int TX_START_POLL = 0x0b;
    private static final int TX_GET_FW_VERSION = 0x0c;
    private static final int TX_SET_CONFIG = 0x0d;
    private static final int TX_SELECT_UICC = 0x0e;
    private static final int TX_GET_MAX_AID_ROUTING_TABLE_SIZE = 0x0f;
    private static final int TX_GET_COMMITTED_AID_ROUTING_TABLE_SIZE = 0x10;
    private static final int TX_GET_SELECTED_UICC = 0x11;
    private static final int TX_ACTIVATE_SE_INTERFACE = 0x12;
    private static final int TX_DEACTIVATE_SE_INTERFACE = 0x13;
    private static final int TX_SET_FIELD_DETECT_MODE = 0x14;
    private static final int TX_IS_FIELD_DETECT_ENABLED = 0x15;
    private static final int TX_DO_WRITE_T4T_DATA = 0x16;
    private static final int TX_DO_READ_T4T_DATA = 0x17;
    private static final int TX_NFC_SELF_TEST = 0x18;
    private static final int TX_CONFIGURE_SECURE_READER = 0x19;
    private static final int TX_START_EXTENDED_FIELD_DETECT = 0x1a;
    private static final int TX_STOP_EXTENDED_FIELD_DETECT = 0x1b;
    private static final int TX_START_CARD_EMULATION = 0x1c;
    private static final int TX_START_RSSI_MODE = 0x1d;
    private static final int TX_STOP_RSSI_MODE = 0x1e;
    private static final int TX_IS_RSSI_ENABLED = 0x1f;
    private static final int TX_SET_LISTEN_TECH_MASK = 0x20;
    private static final int TX_GET_DEFAULT_AID_ROUTE_LOC_MZ = 0x21;
    private static final int TX_CHANGE_RF_PARAMS = 0x22;

    private static volatile PixelNxpNfcAdapterBridge sInstance;

    private final Object mNfcService;
    private volatile int mDefaultRouteLoc = 1; // eSE
    private final Binder mTechToken = new Binder();

    public static IBinder getOrCreate(Object nfcService) {
        PixelNxpNfcAdapterBridge inst = sInstance;
        if (inst != null && inst.mNfcService == nfcService) {
            return inst;
        }
        synchronized (PixelNxpNfcAdapterBridge.class) {
            if (sInstance == null || sInstance.mNfcService != nfcService) {
                sInstance = new PixelNxpNfcAdapterBridge(nfcService);
            }
            return sInstance;
        }
    }

    private PixelNxpNfcAdapterBridge(Object nfcService) {
        mNfcService = nfcService;
    }

    private static Object invoke(Object target, String name, Class<?>[] types, Object... args) {
        if (target == null) {
            return null;
        }
        try {
            Method m = target.getClass().getMethod(name, types);
            return m.invoke(target, args);
        } catch (Throwable t) {
            Log.d(TAG, "invoke " + name + " fallback: " + t.getClass().getSimpleName());
            return null;
        }
    }

    @Override
    protected boolean onTransact(int code, Parcel data, Parcel reply, int flags)
            throws RemoteException {
        if (code == INTERFACE_TRANSACTION) {
            reply.writeString(DESCRIPTOR);
            return true;
        }
        if (code < TX_DEFAULT_ROUTE_SET || code > TX_CHANGE_RF_PARAMS) {
            return super.onTransact(code, data, reply, flags);
        }

        data.enforceInterface(DESCRIPTOR);

        switch (code) {
            case TX_DEFAULT_ROUTE_SET: {
                int routeLoc = data.readInt();
                data.readBoolean();
                data.readBoolean();
                data.readBoolean();
                if (routeLoc != 3) {
                    mDefaultRouteLoc = routeLoc;
                }
                reply.writeNoException();
                return true;
            }
            case TX_MIFARE_DESFIRE_ROUTE_SET:
            case TX_MIFARE_CLT_ROUTE_SET:
            case TX_NFCF_ROUTE_SET: {
                data.readInt();
                data.readBoolean();
                data.readBoolean();
                data.readBoolean();
                reply.writeNoException();
                return true;
            }
            case TX_GET_ACTIVE_SE_LIST: {
                data.readString();
                int[] res = handleGetActiveSeList();
                reply.writeNoException();
                reply.writeIntArray(res);
                return true;
            }
            case TX_GET_EXTRAS_INTERFACE: {
                reply.writeNoException();
                reply.writeStrongInterface(null);
                return true;
            }
            case TX_MPOS_SET_READER_MODE: {
                data.readString();
                data.readBoolean();
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_MPOS_GET_READER_MODE: {
                data.readString();
                reply.writeNoException();
                reply.writeBoolean(false);
                return true;
            }
            case TX_STOP_POLL: {
                data.readString();
                data.readInt();
                invoke(mNfcService, "pausePolling", new Class<?>[]{long.class}, 10000L);
                reply.writeNoException();
                return true;
            }
            case TX_CHANGE_DISCOVERY_TECH: {
                IBinder token = data.readStrongBinder();
                int pollTech = data.readInt();
                int listenTech = data.readInt();
                invoke(
                    mNfcService,
                    "updateDiscoveryTechnology",
                    new Class<?>[]{IBinder.class, int.class, int.class, String.class},
                    token != null ? token : mTechToken,
                    pollTech,
                    listenTech,
                    "com.meizu.mznfcpay"
                );
                reply.writeNoException();
                return true;
            }
            case TX_START_POLL: {
                data.readString();
                invoke(mNfcService, "resumePolling", new Class<?>[0]);
                reply.writeNoException();
                return true;
            }
            case TX_GET_FW_VERSION: {
                byte[] ver = handleGetFwVersion();
                reply.writeNoException();
                reply.writeByteArray(ver);
                return true;
            }
            case TX_SET_CONFIG: {
                data.readString();
                data.readString();
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_SELECT_UICC: {
                data.readInt();
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_GET_MAX_AID_ROUTING_TABLE_SIZE: {
                reply.writeNoException();
                reply.writeInt(1280);
                return true;
            }
            case TX_GET_COMMITTED_AID_ROUTING_TABLE_SIZE: {
                int committed = 0;
                Object listObj = invoke(mNfcService, "getRoutingTableEntryList", new Class<?>[0]);
                if (listObj instanceof List) {
                    committed = ((List<?>) listObj).size() * 16;
                }
                reply.writeNoException();
                reply.writeInt(committed);
                return true;
            }
            case TX_GET_SELECTED_UICC: {
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_ACTIVATE_SE_INTERFACE:
            case TX_DEACTIVATE_SE_INTERFACE:
            case TX_START_CARD_EMULATION:
            case TX_STOP_EXTENDED_FIELD_DETECT:
            case TX_STOP_RSSI_MODE: {
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_SET_FIELD_DETECT_MODE: {
                data.readBoolean();
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_IS_FIELD_DETECT_ENABLED:
            case TX_IS_RSSI_ENABLED: {
                reply.writeNoException();
                reply.writeBoolean(false);
                return true;
            }
            case TX_DO_WRITE_T4T_DATA: {
                data.createByteArray();
                data.createByteArray();
                data.readInt();
                reply.writeNoException();
                reply.writeInt(-1);
                return true;
            }
            case TX_DO_READ_T4T_DATA: {
                data.createByteArray();
                reply.writeNoException();
                reply.writeByteArray(null);
                return true;
            }
            case TX_NFC_SELF_TEST:
            case TX_START_EXTENDED_FIELD_DETECT:
            case TX_START_RSSI_MODE: {
                data.readInt();
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_CONFIGURE_SECURE_READER: {
                data.readBoolean();
                data.readString();
                reply.writeNoException();
                reply.writeInt(0);
                return true;
            }
            case TX_SET_LISTEN_TECH_MASK: {
                int mask = data.readInt();
                int enableOverride = data.readInt();
                int listenBits;
                if (enableOverride == 0) {
                    listenBits = -1; // FLAG_LISTEN_RESET
                } else {
                    listenBits = (((mask & 0x04) != 0) ? 0x01 : 0)
                               | (((mask & 0x02) != 0) ? 0x02 : 0)
                               | (((mask & 0x01) != 0) ? 0x04 : 0);
                }
                invoke(
                    mNfcService,
                    "updateDiscoveryTechnology",
                    new Class<?>[]{IBinder.class, int.class, int.class, String.class},
                    mTechToken,
                    -1,
                    listenBits,
                    "com.meizu.mznfcpay"
                );
                reply.writeNoException();
                return true;
            }
            case TX_GET_DEFAULT_AID_ROUTE_LOC_MZ: {
                reply.writeNoException();
                reply.writeInt(mDefaultRouteLoc);
                return true;
            }
            case TX_CHANGE_RF_PARAMS: {
                byte[] params = data.createByteArray();
                data.readBoolean();
                reply.writeNoException();
                reply.writeInt((params != null && params.length >= 4) ? 0 : -1);
                return true;
            }
            default:
                return super.onTransact(code, data, reply, flags);
        }
    }

    @SuppressWarnings("unchecked")
    private int[] handleGetActiveSeList() {
        Object mapObj = invoke(mNfcService, "fetchActiveNfceeList", new Class<?>[0]);
        if (mapObj instanceof Map) {
            Map<String, Integer> map = (Map<String, Integer>) mapObj;
            ArrayList<Integer> out = new ArrayList<>();
            for (String key : map.keySet()) {
                if (key == null) {
                    continue;
                }
                if (key.startsWith("eSE")) {
                    out.add(1);
                } else if (key.startsWith("SIM1")) {
                    out.add(2);
                } else if (key.startsWith("SIM2")) {
                    out.add(4);
                }
            }
            if (!out.isEmpty()) {
                int[] arr = new int[out.size()];
                for (int i = 0; i < out.size(); i++) {
                    arr[i] = out.get(i);
                }
                return arr;
            }
        }
        return new int[]{1};
    }

    private byte[] handleGetFwVersion() {
        try {
            Class<?> sp = Class.forName("android.os.SystemProperties");
            Method get = sp.getMethod("get", String.class, String.class);
            String ver = (String) get.invoke(null, "vendor.qti.nfc.fwver", "");
            if (ver != null && !ver.isEmpty()) {
                String[] parts = ver.trim().split("\\.");
                if (parts.length >= 3) {
                    return new byte[]{
                        (byte) (Integer.parseInt(parts[0], 16) & 0xff),
                        (byte) (Integer.parseInt(parts[1], 16) & 0xff),
                        (byte) (Integer.parseInt(parts[2], 16) & 0xff),
                    };
                }
            }
        } catch (Throwable t) {
            Log.w(TAG, "Failed to parse vendor.qti.nfc.fwver: " + t);
        }
        return new byte[]{0x01, 0x10, 0x68};
    }
}
