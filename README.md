# LANCast · 局域网投屏

![Windows](https://img.shields.io/badge/Windows-10%2F11-0078D4?logo=windows&logoColor=white)
![Android](https://img.shields.io/badge/Android-7.0%2B-3DDC84?logo=android&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Protocol](https://img.shields.io/badge/protocol-v1-blue)
![License](https://img.shields.io/badge/license-TBD-lightgrey)

> Windows 电脑 → Android 投影仪 / 电视，无需 HDMI 线。局域网内低延迟投屏，支持**屏幕镜像**与**视频推送**，音视频同步，接收端使用投影仪自身的硬件解码。

LANCast 由两部分组成：Windows 发送端（抓屏或读视频文件 → 编码 → RTP/UDP 推流）和 Android 接收端（收包 → `MediaCodec` 硬解 → `SurfaceView` 显示 / `AudioTrack` 播放）。控制信令走独立的 WebSocket，媒体数据不经过服务器中转。

---

## 目录

- [特性](#特性)
- [快速开始](#快速开始)
- [使用指南](#使用指南)
- [架构与原理](#架构与原理)
- [配置参考](#配置参考)
- [从源码构建与测试](#从源码构建与测试)
- [排障](#排障)
- [已知限制](#已知限制)
- [设计决策与工程经验](#设计决策与工程经验)
- [项目结构](#项目结构)
- [贡献](#贡献)
- [许可](#许可)

---

## 特性

- **两种模式**：屏幕镜像（整屏实时复制）；视频推送（只推文件内容，电脑可关屏）。
- **低延迟**：UDP 直传、无 B 帧、`zerolatency` 调优，典型端到端 50–150 ms。
- **硬件编码自适应**：NVENC → AMD AMF → Intel QSV → Windows MediaFoundation → x264 兜底；控制面板显示实际编码器。
- **硬件解码**：Android 端用 `MediaCodec` 直接输出到 `SurfaceView`，投影仪 SoC 负责解码。
- **画质档位**：原生 60/30（按屏幕自适应，默认）、4K75/60/30、2K60、1080P120/60/30、720P60，运行时可切换。
- **播放器体验**：进度拖动、±10 s / 遥控器左右键 ±5 s、外挂字幕（SRT/ASS/SSA/VTT）、遥控器焦点动画。
- **热切换**：连续切换画质或模式会合并为一次会话重建；接收端合并突发 `start`，避免解码器释放竞态。
- **自适应镜像帧率**：服务端同时播放视频导致 GPU 紧张时，镜像模式自动降帧保流畅。
- **即连即投**：UDP 广播自动发现，也支持手动输入 IP；接收端可开机自启、常亮防休眠。
- **单文件部署**：发送端打包为约 50 MB 的独立 exe，目标机无需安装 Python。

---

## 快速开始

### 环境要求

| 角色 | 要求 |
| --- | --- |
| 发送端 | 64 位 Windows 10/11；源码运行需 Python 3.10+；需登录桌面会话（抓屏） |
| 接收端 | Android 7.0（API 24）+ 的手机 / 电视 / 投影仪 |
| 网络 | 同一局域网；4K 高帧率建议千兆有线或 WiFi 6 |

### 1. 启动 Windows 发送端

**方式 A：预编译 exe（推荐）**

从本仓库 [Releases](../../releases) 下载 `LANCast-Sender.exe`，双击运行，首次解压约几秒，随后自动打开控制面板 <http://localhost:42104>。保持命令行窗口开启；关闭窗口即停止服务。无需安装 Python、无需管理员权限。

> 仓库不收录构建产物（exe / APK）与私人视频素材，请从 Releases 获取或使用方式 B 自行构建。

**方式 B：源码运行（开发调试）**

双击项目根目录 `launch.bat`，首次会自动创建 `.venv` 并安装 `requirements.txt` 中的依赖，然后打开控制面板。或手动执行：

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python.exe -m sender.main
```

### 2. 安装 Android 接收端

从本仓库 [Releases](../../releases) 下载 `LANCast-receiver.apk`，或按「从源码构建与测试」自行编译。任选一种方式安装：

- **U 盘安装**：拷到 U 盘插到投影仪，用文件管理器安装；如提示未知来源，先在设置中允许。
- **网页安装**：运行 `receiver/install-server.bat`，在投影仪浏览器访问显示的局域网地址下载 APK。
- **ADB**：开启 USB 调试后执行 `adb install LANCast-receiver.apk`。

首次启动请授予通知权限，App 会常驻扫描局域网。

### 3. 连接

- **自动发现（默认）**：App 启动后自动列出设备，点击设备名即可投屏。服务端向所有网卡的子网定向广播 beacon，避免被虚拟网卡 / VPN 的默认路由吞掉。
- **手动 IP**：若被路由器隔离或跨网段，在扫描面板输入框填写 `192.168.1.10` 或 `192.168.1.10:42101`，点「手动连接」；地址会被记住。

端口固定：发现 `UDP/42100`、信令 `WS/42101`、视频 `UDP/42102`、音频 `UDP/42103`、控制面板 `HTTP/42104`。

---

## 使用指南

### 屏幕镜像

接收端连接后立即播放电脑桌面，像 HDMI 一样。镜像模式采集系统声音（WASAPI loopback）。

> 若服务端同时用播放器看本地视频，桌面解码/渲染会与抓屏、编码抢 GPU。镜像循环会自适应降帧保稳定；想流畅看片请改用「视频推送」。

### 视频推送

1. 在控制面板切到「视频推送」标签。
2. 点「选择文件」打开 Windows 原生文件对话框，或直接粘贴文件路径。选文件**只记录路径，不会自动播放**。
3. 点「开始推送」才真正推流；电脑可关屏。
4. 点「停止推送」切回屏幕镜像；片源播放完也会自动切回镜像。
5. 推送过程中点「屏幕镜像」标签**不会**切换模式，请先点「停止推送」。

推送使用片源文件自带音轨（PyAV 解码 → AAC 重编码），按文件自身 PTS 播放，A/V 共用媒体时钟，落后时不跳帧。

### 进度、字幕与遥控器

- 客户端播放页点画面或按遥控器任意方向键唤出控制条，最后一次操作 4 秒后自动隐藏。
- 进度条可拖动；遥控器左右键每次 ±5 s，停手 350 ms 后提交；OK 键立即提交；±10 s 按钮也可用。
- 服务端控制面板也有进度条，两端共用一个媒体时钟。跳转由服务端 `av.seek()` 完成，不重开 UDP 端口；关键帧级定位误差约 1–2 s。
- 字幕自动匹配同目录同名文件（`.srt/.ass/.ssa/.vtt`），也可手动选择；支持 GBK 与 UTF-8 BOM。字幕以矢量文字叠加，不受视频压缩影响。
- 控制面板每个功能名后的圆形 `i` 标记可悬停 / 聚焦 / 点击查看完整说明与数值判读方法。

---

## 架构与原理

### 数据流

```text
Windows 发送端                           网络                      Android 接收端
┌──────────────────────┐                                   ┌──────────────────────┐
│ 采集                                                     │                      │
│  镜像: dxcam / DXGI  │                                   │  监听 UDP 42100 发现 │
│  推送: PyAV 解码文件 │                                   │  WebSocket 42101 协商│
│         ↓ 原生 YUV   │                                   │         ↓            │
│ 编码                 │   RTP/UDP 42102 (H.264, PT=96) ──→│  RTP 收包 + FU-A 重组│
│  H.264 + AAC         │   RTP/UDP 42103 (AAC,   PT=97) ──→│         ↓            │
│         ↓            │                                   │  MediaCodec 硬解码   │
│ 发包                 │                                   │  SurfaceView 显示    │
└──────────────────────┘                                   │  AudioTrack 播放     │
         ↑                                                └──────────────────────┘
   HTTP 42104 控制面板 / Win32 原生文件对话框
```

### 关键设计

- **两种时钟策略**：镜像按墙钟节拍发送，落后就丢旧帧（latest-frame-wins）保证低延迟；推送按文件 PTS 发送，A/V 共用媒体时钟、落后不跳帧，保证画面完整与同步。
- **零拷贝推送**：`MediaSource.next_frame_raw()` 直接返回解码器的原生 YUV 帧，`VideoEncoder.encode_frame()` 直接编码，避免 4K 下每帧 RGB 往返的数十毫秒开销。
- **协商可靠**：硬件编码器必须实际编出含 SPS/PPS 的 H.264 才被采用；探测结果进程级缓存。
- **接收端重组**：视频按 RTP 时间戳把一帧的所有 NAL 拼成完整 Access Unit（Annex-B）后一次提交 `MediaCodec`；RTP 序号跳变时主动请求 IDR 恢复。
- **质量控制**：软件编码用 CRF（zerolatency 下 ABR 失效），硬件编码用码率控制；面板显示实测码率而非配置值。

完整协议契约见 [`protocol/PROTOCOL.md`](protocol/PROTOCOL.md)。

---

## 配置参考

### 画质档位

档位是目标上限（`native*` 除外）；推送模式下固定档位按片源比例缩放，**只降不升**，原生档跟随片源。

| 档位 | 分辨率 | 帧率 | 目标码率 |
| --- | --- | --- | --- |
| `native60`（默认） | 跟随屏幕 / 片源 | 60 | 按像素吞吐自动估算（4K60 约 60 Mbps） |
| `native30` | 跟随屏幕 / 片源 | 30 | 自动估算 |
| `4k75` | 3840×2160 | 75 | 100 Mbps |
| `4k60` | 3840×2160 | 60 | 80 Mbps |
| `4k30` | 3840×2160 | 30 | 50 Mbps |
| `1440p60` | 2560×1440 | 60 | 40 Mbps |
| `1080p120` | 1920×1080 | 120 | 32 Mbps |
| `1080p60` | 1920×1080 | 60 | 20 Mbps |
| `1080p30` | 1920×1080 | 30 | 12 Mbps |
| `720p60` | 1280×720 | 60 | 10 Mbps |

> 推送模式不会插帧：30 fps 的片源始终按 30 fps 播放；选择 4K75 只影响编码分辨率上限和码率预算。

### 控制面板 API

| 路径 | 用途 |
| --- | --- |
| `GET /api/status` | 实时状态、统计、实际分辨率、编码器、片源位置 |
| `POST /api/config` | 切换画质（会重建当前会话） |
| `POST /api/pick-file` / `/api/pick-subtitle` | Win32 原生文件选择对话框 |
| `POST /api/push` | 用指定视频与字幕开始推送 |
| `POST /api/stop` | 停止推送并切回镜像 |
| `POST /api/seek` | 跳转播放位置 |

---

## 从源码构建与测试

### Windows 发送端

```bash
# 依赖: dxcam, av(PyAV), soundcard, aiohttp
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python.exe -m sender.main
```

打包单文件 exe：

```bash
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm \
  --distpath packaging/dist --workpath packaging/build \
  packaging/LANCast-Sender.spec
```

### Android 接收端

```bash
cd receiver
JAVA_HOME=<JDK17> ANDROID_HOME=<Android SDK> \
  <Gradle 8.9>/bin/gradle assembleDebug --no-daemon
```

`receiver/build-apk.bat` 可自动准备工具链并编译（首次约 500 MB）。自动化环境不要用它：脚本末尾有 `pause`。

### 测试

```bash
.venv\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\python.exe tests/check_env.py
.venv\Scripts\python.exe tests/test_e2e.py
```

`tests/test_e2e.py` 会启动真实发送端并模拟接收端，校验 WebSocket 协商与 H.264/AAC RTP 包。设置 `SKIP_LAUNCH=1` 可连接已运行的实例。

---

## 排障

按链路逐层定位：**采集 → 编码 → 传输 → 解码 → 显示**，不要凭现象猜。

| 现象 | 先看什么 | 常见根因 |
| --- | --- | --- |
| 扫描不到设备，手动 IP 能连 | 广播 | 多网卡/VPN 路由；路由器 AP 隔离 |
| 画面模糊 | 面板实测码率 | 长期 <100 kbps：zerolatency 下 ABR 失效，应用 CRF |
| 完全黑屏 | 接收端 AU 组装 | 多 NAL 必须拼成 Annex-B Access Unit 一次提交 |
| 卡顿 / 跳帧增长 | 编码耗时 | 持续 >16 ms（60 fps）说明编码跟不上，降档或换硬件编码 |
| 有声音无画面 | 关键帧 | seek 后必须强制 IDR，接收端 `MediaCodec.flush()` |
| 播完显示「出错」 | 状态栏错误文本 | 旧版把 EOF 的 `StopIteration` 当异常，新版已正常切回镜像 |
| 切画质 / 切模式闪退 | 客户端日志 | 突发 `start` 导致解码器/Socket 释放竞态，新版已合并重建 |

```bash
# 确认抓屏是否完整（尺寸与显示器一致、std>0、四角像素各异）
.venv\Scripts\python.exe -c "import dxcam; print(dxcam.output_info())"
```

调试纪律：用真实桌面帧测编码，不要用合成图（x264 对合成图压缩率异常高，会掩盖码率失效）；改完参数确认服务端已重启、指标确实跳变，再判断修改是否生效。

---

## 已知限制

- 当前未实现鉴权或加密，请仅在可信局域网使用。
- 固定档位只降不升；4K75 需千兆 / WiFi 6 且接收端支持 4K75 H.264 硬解，不支持时请选 4K60 或原生 60。
- 推送定位为关键帧级（误差约 1–2 s），跳转后约 0.2–1 s 短暂黑屏属正常。
- 字幕仅支持外挂纯文本，不支持 MKV 内封图形字幕（PGS）与 ASS 卡拉 OK / 定位特效。
- 蓝牙耳机等切换播放设备后，镜像音频采集可能需要重连。
- 部分厂商系统会限制 Android 开机自启，需手动授予自启动权限。
- 镜像模式在服务端同时播放视频时会与抓屏/编码抢 GPU，自适应帧率只能保稳定，不能突破硬件上限。

---

## 设计决策与工程经验

这些经验来自实际排障，集中记录以避免重复踩坑：

1. **文件播放与实时镜像必须分时钟**：镜像墙钟 + 丢旧帧；推送片源 PTS + 不跳帧。混用会造成卡顿和音画失步。
2. **PyAV 上下文不可跨线程共享**：音视频必须各自 `av.open()` 独立 container；seek 前显式关闭旧 generator，`stop()` 先等解码线程结束再关 container。
3. **解码 EOF 要用专用异常**：`StopIteration` 穿过 `run_in_executor` 的 Future 会被 Python 3.13 改写成 `RuntimeError`；需转成 `MediaEOF` 作为正常完成处理。
4. **热切换要合并 + 串行化**：服务端防抖只重建最后一次选择，客户端合并 `start` 并对 `stop/release` 加保护。
5. **Surface 回调不能作为唯一初始化入口**：已存在的 Surface 不会补发 `surfaceCreated/Changed`，需主动检查 `surface.isValid`。
6. **硬件编码必须实测出帧**：仅 `open()` 成功不可靠；SPS/PPS 解析要兼容 AVCC 与 Annex-B；seek 后强制 IDR 并保留 pending keyframe。
7. **广播要按网卡逐个子网发**：只发 `255.255.255.255` 会被默认路由（虚拟网卡/VPN）吞掉。
8. **4K 下杜绝 RGB 往返**：直接复用解码 YUV 平面；一次往返实测每帧增加数十毫秒。
9. **质量看实测码率，不看配置值**：zerolatency + ABR 会失效；CRF 才是稳定质量控制。
10. **关键状态要展示出来**：实际分辨率、实测码率、编码耗时、跳帧、解码器名称都要在面板/overlay 可见，否则无法判断是否生效。

---

## 项目结构

```text
hdmiapp/
├── launch.bat                 电脑端一键启动
├── requirements.txt           Python 依赖
├── branding/                  品牌 SVG / ICO / PNG
├── packaging/                 PyInstaller 配置与单文件 exe
├── protocol/PROTOCOL.md       两端协议契约
├── sender/                    Python 发送端
│   ├── main.py                入口：发现 + 信令 + 控制面
│   ├── session.py             会话生命周期与音视频循环
│   ├── capture/               屏幕 / 系统音频 / 视频文件采集
│   ├── encode/                H.264 / AAC 编码
│   ├── net/                   信标广播 / RTP 传输
│   ├── web/                   控制面板 UI
│   └── media/                 推送模式视频文件目录
├── receiver/                  Android 接收端（Kotlin）
│   └── app/src/main/java/com/sccasc/cast/
│       ├── MainActivity.kt     设备发现、连接、播放
│       ├── Discovery.kt        UDP 设备发现
│       ├── Signaling.kt        WebSocket 信令
│       ├── Rtp.kt              RTP 解包与 FU-A 重组
│       └── Decoders.kt         MediaCodec / AudioTrack
└── tests/                     单测、环境冒烟、端到端测试
```

---

## 贡献

欢迎提交 Issue 与 Pull Request：

1. Fork 仓库并创建功能分支。
2. 修改后跑通 `unittest` 与 `tests/test_e2e.py`。
3. 说明改动动机、验证指标和测试结果。
4. 涉及协议变更时，请同步更新 [`protocol/PROTOCOL.md`](protocol/PROTOCOL.md) 的两端实现。

---

## 许可

尚未指定开源许可证。发布前请根据需要在仓库根目录添加 `LICENSE`（如 MIT / GPL-3.0），并在本节省略此提示。
