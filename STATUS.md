# m2392 PixelOS 17 progress


## dev10p on m2392, 2026-12-01

- PixelOS booted from the slot-A secondary with a private 48 GiB DSU userdata image. Skyward opened the owner folders with the PixelOS screen lock. After a cold boot, Android reported user 0 as `RUNNING_UNLOCKED` and Calculator opened.
- HyperOS 4 mounted the physical userdata after switching back. Its previously shared owner remained `RUNNING_LOCKED`: KeyMint returned `-38` during the unlock-key upgrade and System UI restarted during PIN verification. Moving PixelOS to its own volume did not recover that owner.
- A subsequent whole-device factory reset removed both PixelOS and its private volume. Clean HyperOS user 0 unlocked, and the foreground Calculator returned 5 for 2 + 3.

## Earlier dev8 testing

- Booted the dev8 development image in Skyward's A-slot secondary system on Linux 6.18.33. Recovery opened the same encrypted data volume; PixelOS booted using a temporary AppOps compatibility view. An unattended cold boot is not accepted yet. Recovery validates a known root image by size and digest; an independently rebuilt archive requires a new matching profile.
- Cellular: after re-registration, the default network was validated as cellular, and a browser-equivalent HTTPS request succeeded while Wi-Fi was off. IMS registered and an inbound call connected. This is not evidence that call audio or SMS is fixed.
- Call audio: speaker, earpiece and microphone were silent on a connected cellular call. Logs showed Telecom selecting MODE_IN_COMMUNICATION, while Qualcomm received the modem voice session. An OEM overlay sets config_use_voip_mode_for_ims=true. The one-property candidate under skyward/ims-audio-rro is not deployed or verified.
- SMS: inbound IMS reached Android, which refused to open the shared v117 SMS database with its v73 provider. An isolated v73 database passed SQLite checks; one alternate query path still hit v117 and inbox delivery was not confirmed. No original SMS database change was observed. A separate MMS attachment directory must be selected before first-time database creation; the first probe logged cleanup before that isolation, and prior attachment contents could not be verified. No user databases are in Git.
- Back gesture: the PixelOS packer maps threshold activation to the mEngine bridge's predefined CLICK and deactivation to TICK. On-device framework and RichTap playback checks passed after a framework restart. The live configuration is temporary until a rebuilt system is installed. Physical feedback still needs confirmation.
- Also verified: Camera2 front/rear preview and JPEG capture, BLE GATT read/write, local hotspot, ambient-light driven brightness, 30/60/120 Hz display modes, and battery/USB status reporting. Wi-Fi STA, Bluetooth media audio, Flyme camera and Flyme wallet are not fully accepted.
- Stability: a biometric scheduler exception triggered RescueParty; disabling only the vendor fingerprint service temporarily allowed a further boot. An ADB interruption at the end of testing left the current device state unconfirmed. Do not reset data to bypass these errors.
