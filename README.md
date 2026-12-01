# PixelOS 17 · Meizu 20 INFINITY (m2392)
dev10 系列是 Skyward 的 A 槽第二系统开发包。HyperOS 4 使用物理 userdata；PixelOS 的数据布局由构建选项决定。
## 构建
1. 在本目录运行 `./prepare.sh` 准备同机型 EvoX vendor/odm 和 6.18.33 内核五件套。
2. 将官方 OnePlus 12R (aston) 的 PixelOS_aston-17.0-20261109-2000.zip 放入 inputs/donor；文件名、SHA 见 target.conf。原包在 https://sourceforge.net/projects/pixelos-releases/files/seventeen/aston/ ；官方校验在 https://github.com/PixelOS-AOSP/official_devices/blob/seventeen/API/updater/aston.json 。
3. 在 WSL 运行 `python3 skyward/pack.py`。输出在 out/，附同名 .sha256。构建使用工作区自带的 payload-dumper-go、unpack_bootimg 和本机的 Python 3.12、aarch64-linux-gnu-gcc、qemu-aarch64、cpio、lz4、debugfs、erofs-utils。整个过程无需 root，不访问设备。
## 镜像组成
- boot 是 m2392 6.18.33-android17-6-lhf1a-g8736a06ec5b5；主系统共享 vendor_boot、dtbo。内核源码在 ../k618_src/kernel，外置模块在 ../k618_src/m2391-modules。配套 root 构建和打包脚本在 ../k618_src。
- Skyward 生成第一层 init_boot、加载主系统早期驱动、映射 EROFS rootfs。/pixel-init 在 A 槽设置七个只读 loop，交给 PixelOS 的 Android 第一阶段 init。system/system_ext/product 来自 aston；vendor/odm 来自同机型 EvoX；两个 DLKM 与 m2392 内核配套。没有打包 donor 固件、super 或 vbmeta。
- 主系统身份取自本机 odm/vendor，保留 PixelOS 供体构建来源。Flyme 12.5.1 与 EvoX 的 userdata fstab 行一致；保留 f2fs、inlinecrypt、wrappedkey_v0、metadata 密钥目录，去掉共享 data/metadata 的失败格式化及自动扩容。沿用 HyperOS 4 工作区的早期 ADB 调试配置。不带 MIUI 服务。禁用供体物理 OTA 后端及其分区清单。
## 验证与首次启动边界
原包官方 SHA-256、开发包 ZIP CRC/SHA、boot 原样比对、EROFS 解码和本机 Skyward 0.5.1 包解析已通过。供体 Android vintf 的 HAL 双向矩阵通过；WSL 无设备 SELinux runtime 版本，整机 VINTF 不是通过状态。已用供体 secilc 合编实际五个分区的 CIL，保留 neverallow。dev10p 已在真机完成启动、用户 0 解锁和 Recovery 解密。
默认 dev10 与 HyperOS 共用完整的 /data。实测切回 HyperOS 后，原用户 0 无法解锁应用数据。

使用 `M2392_PRIVATE_PIXEL_DATA=1 python3 skyward/pack.py` 可构建 dev10p。它使用预先分配并在 Skyward 登记的 PixelOS DSU 数据卷。构建命令只生成安装包，分配和登记需要单独完成。实测卷为 48 GiB，位于物理 userdata 内；格式化物理分区会同时删除 PixelOS 系统和数据。

先确认实际 vendor_boot/dtbo 与 inputs.sha256 匹配，并确认下一启动槽与 Skyward 记录的占用槽均不涉及 B。包内槽位检查发生在启动时，不能阻止 Recovery 在切换前写错槽。禁止进入 fastbootd。

## Reboot to HyperOS 4

On the Meizu's Skyward PixelOS system, open **Reboot to HyperOS** from the app drawer or add its tile from **Edit Quick Settings**. After you unlock and confirm, PixelOS asks Skyward Recovery to restore the installed system's slot-A boot set. Skyward handles the switch and restart. Use Skyward Recovery's **Dual boot** page to return to PixelOS.

The packer builds and signs the switch app with the Android SDK build tools and a local development key under ignored `out/`. Use `HYPEROS_SWITCH_KEYSTORE`, `HYPEROS_SWITCH_KEY_ALIAS` and `HYPEROS_SWITCH_KEY_PASSWORD` to keep the same signing identity across build hosts.

## Source-only checkpoint
See [STATUS.md](STATUS.md) for device results and unresolved issues. Keep this repository under the existing workspace's work directory so it can use the adjacent EvoX, Flyme, HyperOS and 6.18.33 build inputs. ROM ZIPs, binary blobs, generated images and runtime data are deliberately excluded.
The packer builds the MMTEL RRO from its manifest and resources into the build directory. Set ANDROID_SDK_ROOT / ANDROID_BUILD_TOOLS / ANDROID_PLATFORM_JAR for a different SDK layout. The default local RRO development key lives under ignored out/; set RRO_KEYSTORE, RRO_KEY_ALIAS and RRO_KEY_PASSWORD to use a persistent local development key instead. Do not copy key material into this repository.
