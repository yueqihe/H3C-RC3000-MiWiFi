# H3C RC3000 移植 MiWiFi

| 版本 | 固件基底 | 入口 |
| --- | --- | --- |
| AX3000 原版移植 | Redmi AX3000（RA81）1.0.68 | [本地构建与实机记录](#ax3000-原版移植) |
| AX3000 V2 移植 | 小米 AX3000 v2（RA80V2）1.0.37 | [V2 测试版下载](https://github.com/yueqihe/H3C-RC3000-MiWiFi/releases/tag/ax3000-v2-1.0.37) · [适用范围与刷写说明](docs/ax3000-v2.md) |

## AX3000 原版移植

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

- 在一台 RC3000 D0 Y2 / VER.A 上验证了 NAND 启动、读取本机 SN 和 MAC、加载本机无线校准、实体 Reset 恢复出厂及原版向导初始化。双频均能取址和上网，5 GHz 在 160 MHz 下协商到 2401 Mbps。
- 三个 LAN 口均建立千兆链路。QCA8337 的端口 4 对应 LAN3，右侧 WAN 使用独立 PHY。移植版已解除 LAN3 对 WAN 链路状态的影响，修复拔掉 LAN3 时 WAN 丢失默认路由的问题。新版写入系统卷并重启后，三个 LAN 口均实测可访问公网，电脑从 LAN3 切回 LAN1 后仍可上网。
- 网口映射随只读系统镜像启动，恢复出厂时会保留。此前已实测 WAN 拔线亮橙灯，恢复 DHCP 联网后亮绿灯。
- 原版 PPPoE 客户端已在本地测试服务端完成认证、IPv4 地址分配和 LAN 转发。运营商线路拨号未测。IPv6 Native 已验证 WAN 访问公网，LAN 公网 IPv6 仍缺上级前缀委派的实测。
- 实机使用已扩容的分区布局。仓库构建的镜像保留原厂系统槽，已完成本地构建。空白 `bdata` 的首次初始化、另一台设备首次刷入及保留原厂槽的镜像启动仍待实机验证。
- 小米官方 OTA 与这里的分区布局不兼容。升级需要使用适配镜像和已验证的恢复路径。
