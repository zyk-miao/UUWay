# 官方 UU Linux 客户端的 KDE Wayland 修复包

本目录是 2026-11-30 留存的独立源码包，可以单独复制到其他机器构建安装，不需要完整 UUWay 仓库。
用于网易官方原生 Linux 客户端 `uuyc-bin`，安装目录为 `/opt/uuyc`。

## 已验证范围

本机 Manjaro x86_64、Plasma/KWin 6.8.2、PipeWire 1.6.11，官方客户端版本 **4.48.7.27441**：

- 修复一直停在“传输画面中”：补齐 Mutter 显示/远控接口到 KDE Portal 的转换、桌面总线身份和 Wayland 对端身份适配。
- 用户已从控制端成功进入本机桌面；官方后台记录取屏启动成功。
- 修复 KDE 原生应用复制文本无法传到控制端：新增 Wayland 到官方客户端 X11 剪贴板的桥接；用户已确认文本同步成功。
- 针对远控滚轮方向相反的反馈，修正垂直/水平滚轮增量；保留触摸板连续滚动方向。自动测试已通过，实际方向待用户复测。
- 共享真实物理屏幕；需要已登录的 Plasma Wayland 桌面和本机共享授权。

这个包不需要 Wine 或 CUDA，也不包含 UU 客户端、用户账号、密码、Portal 授权令牌或临时诊断注入库。
其他机器和更新版本的官方客户端需要重新验证。它依赖官方客户端使用的 Mutter 私有接口；不保证未来版本兼容。
长期画面稳定性、完整键盘功能、远程图像/文件剪贴板、登录界面和无人登录远控不在本包的验证结论内。

## 其他机器安装

先安装官方 Linux 客户端；Manjaro/Arch 可使用 `yay -S uuyc-bin`。
请在**目标机器已登录的 KDE Wayland 桌面终端**执行以下步骤。

安装构建与运行依赖：

```sh
sudo pacman -S --needed base-devel pkgconf dbus python-gobject kscreen \
  xdg-desktop-portal xdg-desktop-portal-kde pipewire wayland \
  libx11 libxfixes xorg-xwayland
```

进入本目录，构建并安装：

```sh
sh build.sh
sh install.sh
```

`install.sh` 会先构建，因此也可以只执行第二条命令。以普通桌面用户运行；系统组件安装时自动调用 sudo。
在 KDE 弹窗中选择要共享的物理屏幕，并允许键盘、鼠标控制。
每台机器都要自行授权和登录 UU，不要复制另一台机器的账号目录或共享授权文件。

安装脚本会启用用户服务、导入当前桌面环境，随后自动重启官方后台和客户端界面。
当前远控连接会断开，安装完成后从控制端重新连接，无需重启电脑。
若取消了共享授权，检查日志并重新运行安装脚本，在共享弹窗中授权。

用户服务设置为进入桌面时启动。**下一次登录后的完整自动启动流程尚未实测**；若登录后又出现等待画面，
在桌面终端重新运行 `sh install.sh`，它会按顺序启动适配层并重启官方后台。
修改 Portal 授权后可能同样需要重连。不同机器的 GPU、驱动和官方编码器仍由官方客户端负责。

## 文件及用途

| 文件 | 用途 |
| --- | --- |
| `scripts/uuyc-kde-bridge.py` | Mutter D-Bus 接口、KDE Portal 取屏输入、Wayland 转发端点 |
| `src/uuyc_kde_bus.c` | 官方后台连接桌面总线的身份修正及 Wayland 端点选择 |
| `src/uu_clipboard_bridge.c` | 官方客户端与 KDE Wayland 剪贴板适配 |
| `build.sh` | 本地编译两个组件，无需下载源码 |
| `install.sh` / `install-system.sh` | 用户组件及系统组件安装，自动重启服务 |
| `uninstall.sh` | 停用适配服务并恢复官方后台启动配置 |
| `test.sh` | 隔离测试与服务单元检查 |
| `make-dist.sh` | 生成可带到另一台机器的源码归档及 SHA256 |

本目录的 `src/`、`scripts/`、`systemd/`、`protocols/`、`tests/` 是已修复版本的源码快照，
不通过符号链接引用上层目录。以后修改上层实现时需同步更新本目录并重新测试、打包。
代码沿用项目 GPL 许可证，见 `LICENSE`；Wayland 协议的授权声明保留在 XML 内。

## 检查与测试

```sh
systemctl --user status uuyc-kde-bridge uuyc-kde-clipboard
journalctl --user -u uuyc-kde-bridge -u uuyc-kde-clipboard -n 40 --no-pager
systemctl status uuyc.service
```

`portal_ready` 表示取得共享授权；`remote_session_created`、`capture_session_created` 和
`pipewire_stream_announced` 表示官方客户端已开始使用取屏接口；最终以控制端实际显示和操作为准。
剪贴板日志记录格式大小和摘要，不记录文本内容。

可选自动测试需要额外安装 `xorg-server-xvfb`、`xclip`、`xorg-xprop` 和 `kwin`：

```sh
sh test.sh
```

剪贴板测试使用独立的虚拟 KWin/Xvfb，不连接真实桌面的剪贴板。依赖缺失时相关测试会显示跳过，
不要将跳过视为验证通过。`bus-probe` 是可选的真实桌面总线身份测试，不自动以 root 执行。

## 打包与卸载

```sh
sh make-dist.sh
```

输出在 `build/uuyc-native-kde-fix-20261130.tar.gz` 和同名 `.sha256` 文件。
把这两个文件放到目标机同一目录，可以用以下命令检查和解包：

```sh
sha256sum -c uuyc-native-kde-fix-20261130.tar.gz.sha256
mkdir uuyc-native-kde-fix
tar -xzf uuyc-native-kde-fix-20261130.tar.gz -C uuyc-native-kde-fix
cd uuyc-native-kde-fix
sh install.sh
```

卸载适配：

```sh
sh uninstall.sh
```

卸载会重启官方后台并断开当前远控；保留官方账号、本机 Portal 授权和已安装的组件文件。
安装位置为 `~/.local/lib/uuway/uuyc-kde/`、`~/.config/systemd/user/uuyc-kde-*.service`、
`/usr/local/lib/uuyc-kde/bus.so` 和 `/etc/systemd/system/uuyc.service.d/80-kde-bus.conf`。
本包不更改现有 Wine UUWay 安装，也不替换官方 `/opt/uuyc` 文件。
