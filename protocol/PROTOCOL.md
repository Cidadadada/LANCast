# LANCast 投屏协议 v1

两端共用契约。发送端（Windows）为服务端，接收端（Android 投影仪）为客户端。

## 1. 网络与端口

| 用途 | 协议 | 端口 | 方向 |
| --- | --- | --- | --- |
| 设备发现 | UDP 广播 | 42100 | 发送端 → 网段 |
| 信令控制 | WebSocket | 42101 | 接收端 → 发送端 |
| 视频流 | RTP over UDP | 42102 | 发送端 → 接收端 |
| 音频流 | RTP over UDP | 42103 | 发送端 → 接收端 |
| 本机控制面板 | HTTP | 42104 | 浏览器 → 发送端 |

所有多字节整数为大端序。控制消息为 UTF-8 JSON，无空格紧凑格式。

## 2. 发现阶段

发送端每 2 秒向 `255.255.255.255:42100` 广播一帧 beacon：

```json
{
  "t": "beacon",
  "v": 1,
  "id": "sender-uuid",
  "name": "客厅电脑",
  "sig": 42101,
  "caps": {
    "codecs": ["h264"],
    "audio": ["aac"],
    "res": ["1920x1080@60", "3840x2160@30"]
  }
}
```

接收端监听该端口，缓存 8 秒内收到的设备。停止广播即视为离线。

## 3. 信令阶段

接收端连接 `ws://<sender_ip>:42101/ws`，按以下时序：

```
接收端                          发送端
  |--- hello -------------------->|
  |                               | 校验能力协商
  |<-- start ---------------------|
  | 绑定 UDP 端口                 |
  |--- ready -------------------->|
  |<-- RTP 视频/音频流 ------------|
  |--- ping --------------------->|
  |<-- pong ----------------------|
  |--- stop --------------------->|
```

**hello**

```json
{
  "t": "hello", "v": 1, "id": "receiver-uuid", "name": "客厅投影",
  "display": {"w": 1920, "h": 1080, "fps": 60},
  "codecs": ["h264"], "audio": ["aac"]
}
```

**start**

```json
{
  "t": "start", "v": 1,
  "video": {
    "codec": "h264", "w": 1920, "h": 1080, "fps": 60,
    "profile": 100, "port": 42102, "ssrc": 1279348547,
    "clock": 90000, "pt": 96,
    "sps": "base64...", "pps": "base64..."
  },
  "audio": {
    "codec": "aac", "rate": 48000, "channels": 2,
    "port": 42103, "ssrc": 1279348548,
    "clock": 48000, "pt": 97, "frame_size": 1024,
    "asc": "base64..."
  }
}
```

`asc` 为 AAC AudioSpecificConfig，配置为 MediaCodec 的 `csd-0`。
`sps` / `pps` 配置为视频解码器的 `csd-0` / `csd-1`。

**ready / stop / ping / pong**：仅含 `t` 字段。

**stats**（发送端 → 接收端，每秒一次）

```json
{"t": "stats", "latency_ms": 42, "fps": 60, "bitrate_kbps": 11800, "dropped": 0}
```

**error**（发送端 → 接收端）

```json
{"t": "error", "message": "no video stream"}
```

## 4. RTP 媒体传输

### 4.1 RTP 固定头（12 字节）

```
 0                   1                   2                   3
|V=2|P|X| CC=0  |M|   PT        |     sequence number         |
|                   timestamp                               |
|                      SSRC                                 |
```

- 视频：PT=96，时钟 90000 Hz，M 位标记一帧最后一个分片
- 音频：PT=97，时钟 48000 Hz

### 4.2 H.264 负载（RFC 6184）

- NAL 长度 ≤ MTU（默认 1200 字节）：直接作为 RTP 负载
- NAL 超过 MTU：使用 FU-A 分片

FU-A 指示字节：`(nal[0] & 0xE0) | 28`
FU-A 头字节：`S(1) | E(1) | R(1) | nal_type(5)`
- 首片 S=1，末片 E=1
- 重组时首片恢复 `nal[0] = (indicator & 0xE0) | nal_type`

### 4.3 AAC 负载

裸 AAC-LC 帧（ADTS 头已剥离），每帧 1024 samples @ 48kHz。
解码参数由 start 消息中的 `asc` 提供。

### 4.4 时间戳与同步

- 视频时间戳按 90000/fps 递增，同一帧的所有分片时间戳相同
- 音频时间戳按 1024 递增
- 两者使用同一采集起点作为 0 基准
- 接收端各维持 80ms 抖动缓冲，按 RTP 时间戳调度呈现

## 5. 状态机

发送端：`IDLE → DISCOVERING → NEGOTIATING → STREAMING → IDLE`

接收端：`SCANNING → CONNECTING → BUFFERING → PLAYING → SCANNING`

断开信令或 5 秒未收到媒体包即回退到 IDLE/SCANNING。

## 6. 媒体源模式

- **镜像模式**：采集整个桌面，帧来自 DXGI/WGC
- **推送模式**：读取本地视频文件，解码后重新编码为同一 H.264 流

两种模式共用编码与传输管道，仅输入源不同。

## 7. 参考实现

`sender/protocol.py` 为权威 Python 实现，`tests/test_protocol.py` 为契约测试。
Android 端的 `Rtp.kt` / `Protocol.kt` 必须与此保持一致。
