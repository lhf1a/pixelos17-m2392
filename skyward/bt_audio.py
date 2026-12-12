"""Enable Bluetooth Classic/Audio profiles and patch Flyme XjAudioDevice on m2392."""
from pathlib import Path
import struct

from adapt import read, replace, rewrite_file

# Stock Flyme 12.5.1 / HyperOS 4 Bluetooth profile properties.
# PixelOS_aston keeps these in its vendor/odm build.prop, whereas m2392's EvoX
# vendor image omits them, leaving only GATT and HEARING_AID enabled at boot.
# Placing all bluetooth.profile.* keys in system_ext/etc/build.prop ensures init
# applies them directly without vendor_init SELinux restrictions.
SYSEXT_BT_PROPS = [
    'bluetooth.device.class_of_device=90,2,12',
    'bluetooth.profile.a2dp.source.enabled=true',
    'bluetooth.profile.asha.central.enabled=true',
    'bluetooth.profile.avrcp.controller.enabled=false',
    'bluetooth.profile.avrcp.target.enabled=true',
    'bluetooth.profile.bap.broadcast.assist.enabled=false',
    'bluetooth.profile.bap.broadcast.source.enabled=false',
    'bluetooth.profile.bap.unicast.client.enabled=false',
    'bluetooth.profile.bas.client.enabled=true',
    'bluetooth.profile.csip.set_coordinator.enabled=false',
    'bluetooth.profile.gatt.enabled=true',
    'bluetooth.profile.hfp.ag.enabled=true',
    'bluetooth.profile.hid.device.enabled=true',
    'bluetooth.profile.hid.host.enabled=true',
    'bluetooth.profile.map.server.enabled=true',
    'bluetooth.profile.opp.enabled=true',
    'bluetooth.profile.pan.nap.enabled=true',
    'bluetooth.profile.pan.panu.enabled=true',
    'bluetooth.profile.pbap.server.enabled=true',
    'bluetooth.profile.sap.server.enabled=true',
    'bluetooth.profile.vcp.controller.enabled=false',
]

# Stock Flyme 12.5.1 / HyperOS 4 QTI A2DP offload properties (all permitted in
# vendor_property_contexts: persist.bluetooth.* / persist.vendor.qcom.bluetooth.*).
VENDOR_BT_UPDATES = {
    'persist.bluetooth.a2dp_offload.cap': 'sbc-aac-aptx-aptxhd-ldac',
    'persist.bluetooth.a2dp_offload.disabled': 'false',
    'ro.bluetooth.a2dp_offload.supported': 'true',
    'persist.vendor.qcom.bluetooth.a2dp_offload_cap': 'sbc-aptx-aptxtws-aptxhd-aac-ldac-aptxadaptiver2',
    'persist.vendor.qcom.bluetooth.aac_frm_ctl.enabled': 'true',
    'persist.vendor.qcom.bluetooth.aac_vbr_ctl.enabled': 'true',
    'persist.vendor.qcom.bluetooth.aptxadaptiver2_1_support': 'true',
}

# Same XjAudioDevice constructor patch as hyperos4_port/lib/patch_audio_hal_xj.py:
# forces is_flyme=1, is_cts=0 when ro.build.user != "flyme" (e.g. PixelOS "ci").
ORIG_AARCH64 = bytes.fromhex(
    '17170094'  # bl strcmp@plt
    '1f000071'  # cmp w0, #0
    '41fcfff0'  # adrp x1, 0x12000
    '62fcfff0'  # adrp x2, 0x16000
    '43fcfff0'  # adrp x3, 0x12000
    'e8179f1a'  # cset w8, eq
    'e9079f1a'  # cset w9, ne
)
PATCH_AARCH64 = bytes.fromhex(
    '17170094'
    '1f000071'
    '41fcfff0'
    '62fcfff0'
    '43fcfff0'
    '28008052'  # mov w8, #1 (is_flyme = 1)
    '09008052'  # mov w9, #0 (is_cts = 0)
)

ORIG_ARM32 = bytes.fromhex(
    '04f066e8'  # blx strcmp@plt
    '0028'      # cmp r0, #0
    'b0fa80f1'  # clz r1, r0
    '18bf'      # it ne
    '0120'      # movne r0, #1
    '6071'      # strb r0, [r4, #5]
    '4809'      # lsrs r0, r1, #5
    '84f83100'  # strb.w r0, [r4, #0x31]
)
PATCH_ARM32 = bytes.fromhex(
    '04f066e8'
    '0020'      # movs r0, #0
    'b0fa80f1'
    '00bf'      # nop
    '00bf'      # nop
    '6071'
    '4809'
    '84f83100'
)


def _upsert_props(text: str, updates: dict[str, str], comment: str) -> bytes:
    lines = []
    seen = set()
    for line in text.splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            k = line.split('=', 1)[0]
            if k in updates:
                lines.append(f'{k}={updates[k]}')
                seen.add(k)
                continue
        lines.append(line)
    missing = [f'{k}={v}' for k, v in updates.items() if k not in seen]
    if missing:
        lines.append('')
        lines.append(comment)
        lines.extend(missing)
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _xj_audio_pair(data: bytes, label: str) -> tuple[bytes, bytes] | None:
    if len(data) < 20 or data[:4] != b'\x7fELF':
        raise ValueError(f'{label}: not an ELF binary')
    e_machine = struct.unpack_from('<H', data, 18)[0]
    if e_machine == 183:
        orig, patched = ORIG_AARCH64, PATCH_AARCH64
    elif e_machine == 40:
        orig, patched = ORIG_ARM32, PATCH_ARM32
    else:
        raise ValueError(f'{label}: unsupported ELF machine {e_machine}')
    assert len(orig) == len(patched)
    if data.count(patched) == 1 and data.count(orig) == 0:
        return None
    if data.count(orig) != 1:
        raise ValueError(f'{label}: expected 1 XjAudioDevice match, found {data.count(orig)}')
    return orig, patched


def bluetooth_audio(images: dict[str, Path]) -> None:
    """Enable Bluetooth Classic/Audio profiles and patch Flyme audio.primary.kalama.so in place."""
    sysext_updates = dict(item.split('=', 1) for item in SYSEXT_BT_PROPS)
    sysext_txt = read(images['system_ext'], 'cat /etc/build.prop').decode('utf-8')
    rewrite_file(
        images['system_ext'],
        '/etc/build.prop',
        _upsert_props(sysext_txt, sysext_updates, '# m2392 Bluetooth Classic & Audio profiles'),
    )

    vendor_txt = read(images['vendor'], 'cat /build.prop').decode('utf-8')
    rewrite_file(
        images['vendor'],
        '/build.prop',
        _upsert_props(vendor_txt, VENDOR_BT_UPDATES, '# m2392 QTI Bluetooth A2DP offload config'),
    )

    for so_path in ('/lib64/hw/audio.primary.kalama.so', '/lib/hw/audio.primary.kalama.so'):
        raw = read(images['vendor'], 'cat ' + so_path)
        pair = _xj_audio_pair(raw, so_path)
        if pair is not None:
            replace(images['vendor'], so_path, [pair])
    print('Bluetooth profiles, QTI A2DP offload props, and XjAudioDevice patch applied', flush=True)
