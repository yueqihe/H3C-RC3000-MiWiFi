# H3C RC3000 移植 MiWiFi

适用于 **H3C RC3000 D0 Y2 / VER.A**。使用 Redmi AX3000（RA81）1.0.68 作为系统基础，保留 H3C U-Boot。开机从本机 APPSBLENV 读取 SN 和基准 MAC，从本机 ART 读取两路无线校准。板级适配包含交换机接口、双频无线、指示灯、Reset 与 WPS。

恢复出厂后，2.4 GHz 和 5 GHz 都广播开放的 `MI-RC3000`。连接后打开 `192.168.31.1`，通过初始化向导设置 Wi-Fi 和管理密码。

## 本地构建

准备 Python 3.10 或更新版本、`squashfs-tools` 提供的 `sqfstar`，以及以下文件。原厂镜像与备份由构建者在本地提供。

| 文件 | 来源 |
| --- | --- |
| `RA81_1.0.68.bin` | Redmi AX3000 RA81 1.0.68 的 HDR1 固件，也可提供其中的 `root.ubi` |
| `h3c-kernel.bin` | RC3000 原厂系统槽 UBI 的 `kernel` 卷，以 FIT 开头 |
| `h3c-wifi_fw.bin` | 同一原厂 UBI 的 `wifi_fw` 卷，以 SquashFS 开头 |
| `h3c-mibib.bin` | RC3000 原厂 `0:MIBIB` 分区备份 |

已备份原厂 NAND 时，可用 UBI Reader 从原厂系统槽副本提取 `kernel` 和 `wifi_fw`。原厂槽从物理偏移 `0x03100000` 开始，长 `0x02800000` 字节。这里的偏移适用于本机验收所用的无 OOB、按物理偏移保存的数据备份格式。

```sh
python -m pip install -r requirements.txt
python tools/build.py --ra81 inputs/RA81_1.0.68.bin --h3c-kernel inputs/h3c-kernel.bin --h3c-mibib inputs/h3c-mibib.bin --h3c-wifi inputs/h3c-wifi_fw.bin --output out/rc3000
```

如果 `sqfstar` 未加入 PATH，用 `--sqfstar` 指定可执行文件。构建生成 `h3c-rc3000-xiaomi-slot0.ubi`、`kernel.itb`、设备树和含 SHA-256 的 `manifest.json`。首刷使用本机现有的 BOOTCONFIG 确认槽位。镜像采用 NAND 的 UBI 格式，写入目标是物理系统槽 0，原厂槽映射为只读。原厂 Web 上传页需要厂商升级容器，不能直接接收这个 UBI 文件。

## 实机验证范围

- 已在一台同版 RC3000 上测试 NAND 启动、本机身份和校准、双频取址、初始化提交和恢复出厂。5 GHz 实测协商 2401 Mbps。
- 上述实机使用已扩容的分区布局。此仓库构建保留原厂系统槽的版本，空白 `bdata` 的首次初始化与另一台机器的首次刷入尚待验证。
- 小米官方 OTA 与这里的分区布局不兼容。升级需要使用适配镜像和已验证的恢复路径。
