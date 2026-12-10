# 小智（XiaoZhi）固件架构分析

> 适用代码版本：`PROJECT_VER = 2.5.3`（以根目录 `CMakeLists.txt` 为准）
> 本文基于当前仓库源码整理，描述的是**现有实现**而非设计目标。协议字段、板卡清单等快速变化的信息，请以对应的专题文档和源码为准。

## 1. 项目定位

XiaoZhi 是一个基于 ESP-IDF 的语音助手固件：

- 以语音为交互入口，通过 Wi-Fi / 以太网 / USB RNDIS / Cat.1 蜂窝网络连接云端。
- 支持离线唤醒词（ESP-SR）、Opus 音频流、AEC、VAD、流式 ASR/LLM/TTS 以及 Realtime 端到端语音模型。
- 通过 **MCP（Model Context Protocol）** 让云端大模型调用设备端能力（音量、屏幕、摄像头、GPIO、舵机等）。
- 同一套核心代码通过 **Board 抽象 + Kconfig + CMake** 适配大量芯片与板卡；一次构建只选择一个板卡实现。

### 1.1 SDK 与目标平台

- 推荐 ESP-IDF v6.1，最低支持 v6.0.1；不支持 IDF 5.x。
- 支持的芯片目标：`esp32`、`esp32c3`、`esp32c5`、`esp32c6`、`esp32s3`、`esp32p4`、`esp32s31`。
- 当前仓库 `main/boards/**/config.json` 共约 **156 个板卡目录、189 个 build 条目**（实际可构建变体会再按 IDF 版本和 target 过滤）。

### 1.2 主要第三方组件

| 领域 | 组件/库 |
| --- | --- |
| 语音唤醒/前端 | `espressif/esp-sr`（WakeNet、MultiNet、AFE） |
| 音频编解码 | `espressif/esp_audio_codec`、`esp_audio_effects`、Opus |
| 显示 | `lvgl/lvgl`、`esp_lvgl_port`、各 LCD 面板驱动 |
| 图像/表情 | `esp_image_effects`、`image_player`、`esp_emote_expression` |
| 网络 | `78/esp-wifi-connect`、`78/esp-ml307`、`iot_usbh_rndis`、`esp_hosted` |
| 外设 | `led_strip`、`button`、`knob`、各类触摸/PMIC 驱动 |
| 资源 | `78/xiaozhi-fonts`、`esp_mmap_assets` |

依赖清单见 `main/idf_component.yml`。

## 2. 仓库结构

```text
xiaozhi-esp32/
├── main/
│   ├── main.cc                  # app_main：NVS 初始化 + Application 启动
│   ├── application.{h,cc}       # 应用编排、主事件循环、协议生命周期
│   ├── device_state*.{h,cc}     # 设备状态与合法状态迁移
│   ├── audio/                   # 音频服务、引擎、编解码器、唤醒词、Opus
│   ├── protocols/               # Protocol 抽象 + WebSocket / MQTT+UDP
│   ├── mcp_server.{h,cc}        # 设备侧 MCP 工具注册与分发
│   ├── display/                 # Display 抽象、LVGL、LCD/OLED、Emote
│   ├── led/                     # GPIO/单灯/灯带 LED 实现
│   ├── notify/                  # 服务端通知音频（HTTP + Ogg）播放
│   ├── assets/                  # 语言、字体、提示音等内置资源
│   ├── boards/
│   │   ├── common/              # Board 基类、网络基类、通用外设助手
│   │   └── <vendor>/<board>/    # 板卡引脚、初始化、config.json
│   ├── assets.{h,cc}            # 资源分区映射、下载、应用
│   ├── ota.{h,cc}               # 版本检查、激活、固件升级
│   ├── settings.{h,cc}          # NVS 键值封装
│   ├── system_info.{h,cc}       # 芯片/内存/任务信息
│   ├── CMakeLists.txt           # 源文件、板卡、语言、字体、资源选择
│   └── Kconfig.projbuild        # 板卡与功能开关
├── partitions/v1, v2/           # 分区表（是否含 assets 分区）
├── scripts/                     # build.py、资源打包、CI 变体选择、测试
├── docs/                        # 专题文档
└── CMakeLists.txt               # 工程入口，PROJECT_VER
```

## 3. 总体分层

```mermaid
flowchart TB
    subgraph Entry[启动层]
        MAIN[main.cc / app_main]
    end

    subgraph Orchestration[应用编排层]
        APP[Application]
        SM[DeviceStateMachine]
        EV[FreeRTOS EventGroup + Schedule 队列]
    end

    subgraph Domain[领域服务层]
        AUDIO[AudioService / AudioEngine]
        PROTO[Protocol / Websocket / MqttProtocol]
        MCP[McpServer]
        DISP[Display / LVGL / LCD / OLED / Emote]
        LED[Led]
        NOTIFY[NotifyPlayer]
        OTA[Ota / Assets]
    end

    subgraph HAL[硬件抽象层]
        BOARD[Board]
        NET[NetworkInterface / WifiBoard / Ml307Board / ...]
        CODEC[AudioCodec]
        PERIPH[Button / Backlight / Camera / PMIC / ...]
    end

    subgraph Platform[平台层]
        IDF[ESP-IDF / FreeRTOS / LVGL / ESP-SR / 组件]
    end

    MAIN --> APP
    APP --> SM
    APP --> EV
    APP --> AUDIO
    APP --> PROTO
    APP --> MCP
    APP --> DISP
    APP --> LED
    APP --> NOTIFY
    APP --> OTA
    AUDIO --> CODEC
    PROTO --> NET
    DISP --> BOARD
    APP --> BOARD
    BOARD --> NET
    BOARD --> PERIPH
    HAL --> IDF
```

设计原则：

- **核心代码只依赖 `Board` 接口**，不依赖具体板卡类或板卡的 `config.h`。
- 显示、LED、摄像头、电池、背光等能力均为**可选**，通过空实现（`NoDisplay`、`NoLed`）或 `nullptr` 降级。
- 所有运行时状态变化统一经过 `Application::SetDeviceState()` 与 `DeviceStateMachine`。
- 跨任务回调不直接改状态，而是通过 `Application::Schedule()` 或事件位切回主任务执行。

## 4. 启动与运行时生命周期

### 4.1 启动流程

```mermaid
sequenceDiagram
    participant M as app_main
    participant A as Application
    participant B as Board
    participant D as Display
    participant S as AudioService
    participant N as Board.StartNetwork()
    participant O as Ota/ActivationTask

    M->>M: nvs_flash_init()
    M->>A: GetInstance().Initialize()
    A->>A: SetDeviceState(Starting)
    A->>B: GetDisplay()/SetupUI()
    A->>S: Initialize(codec) + Start()
    A->>A: 注册音频/状态机/网络回调
    A->>A: McpServer.AddCommonTools()
    A->>B: SetNetworkEventCallback()
    A->>N: StartNetwork()（异步）
    A->>M: Run() 主事件循环
    N-->>A: NetworkEvent::Connected
    A->>A: SetDeviceState(Activating)
    A->>O: 启动 activation 任务
    O->>O: CheckAssetsVersion()
    O->>O: CheckNewVersion()（OTA/激活）
    O->>O: InitializeProtocol()
    O-->>A: MAIN_EVENT_ACTIVATION_DONE
    A->>A: SetDeviceState(Idle)
```

关键点：

1. `main.cc` 只负责 NVS 初始化，然后调用 `Application::Initialize()` 和 `Run()`；`Run()` 永不返回。
2. 网络连接是异步的，通过 `NetworkEventCallback` 上报 `NetworkEvent`，主任务据此更新 UI 与状态。
3. 激活任务（`ActivationTask`，低优先级后台任务）依次完成：
   - 资源版本检查/下载/应用；
   - OTA 版本检查、设备激活（激活码/质询）；
   - 根据 OTA 下发的配置选择并初始化 WebSocket 或 MQTT 协议。
4. 激活完成后进入 `Idle`，播放成功提示音，并开始离线唤醒词检测。

### 4.2 主事件循环

`Application::Run()` 在 main task 中以优先级 10 运行，使用 FreeRTOS `EventGroup` 等待事件位：

| 事件位 | 含义 | 典型处理 |
| --- | --- | --- |
| `MAIN_EVENT_SCHEDULE` | 有跨任务回调待执行 | 取出 `main_tasks_` 并执行 |
| `MAIN_EVENT_SEND_AUDIO` | 发送队列有 Opus 包 | 从 send queue 取包并 `protocol_->SendAudio()` |
| `MAIN_EVENT_WAKE_WORD_DETECTED` | 检测到唤醒词 | 打开音频通道/开始监听 |
| `MAIN_EVENT_VAD_CHANGE` | VAD 状态变化 | 更新 LED 等 |
| `MAIN_EVENT_ERROR` | 协议/网络错误 | 回 Idle 并弹错 |
| `MAIN_EVENT_ACTIVATION_DONE` | 激活任务完成 | 进入 Idle、释放 OTA |
| `MAIN_EVENT_CLOCK_TICK` | 1 秒周期定时器 | 更新状态栏、打印堆信息 |
| `MAIN_EVENT_NETWORK_CONNECTED/DISCONNECTED` | 网络变化 | 启动激活/关闭会话 |
| `MAIN_EVENT_TOGGLE_CHAT` | 按键切换对话 | 开/关音频通道 |
| `MAIN_EVENT_START/STOP_LISTENING` | 开始/停止监听 | 状态机迁移 |
| `MAIN_EVENT_STATE_CHANGED` | 状态机通知 | 刷新 UI/LED |
| `MAIN_EVENT_PLAYBACK_DRAINED` | 播放队列排空 | 通知播放完成/延迟开始监听 |
| `MAIN_EVENT_STARTUP_HINT_TIMEOUT` | 启动提示超时 | 隐藏唤醒词提示 |

主循环**不得阻塞**：耗时操作（HTTP、OTA、资源下载、通知拉流）都放在独立任务中，完成后通过事件位或 `Schedule()` 回到主任务。

### 4.3 设备状态机

状态定义见 `main/device_state.h`：

```text
Unknown → Starting → WifiConfiguring / Activating
WifiConfiguring ↔ AudioTesting
Activating → Upgrading / Idle / WifiConfiguring
Upgrading → Idle / Activating
Idle → Connecting / Listening / Speaking / Notifying / Activating / Upgrading / WifiConfiguring
Connecting → Idle / Listening
Listening → Speaking / Idle
Speaking → Listening / Idle
Notifying → Idle
FatalError → （不可离开）
```

`DeviceStateMachine` 负责：

- 校验迁移是否合法（非法迁移只告警并返回 `false`）；
- 原子保存当前状态；
- 通过观察者回调通知监听者（`Application` 再转为 `MAIN_EVENT_STATE_CHANGED`）。

UI、LED、提示音、音频处理开关等都集中在 `Application::HandleStateChangedEvent()` / `OnStateChanged()` 中按状态统一处理。

## 5. 主要模块详解

### 5.1 Application（应用编排层）

文件：`main/application.{h,cc}`

职责：

- 初始化显示、音频、MCP、网络回调；
- 维护主事件循环与跨任务调度队列 `main_tasks_`；
- 持有 `Protocol`、`Ota`、`AudioService`、`NotifyPlayer`、`DeviceStateMachine`；
- 处理网络连接/断开、激活、唤醒词、按键、VAD、播放排空等事件；
- 统一实现 `Alert()`、`DismissAlert()`、`PlaySound()`、`ToggleChatState()`、`StartListening()`、`StopListening()`、`Reboot()`、`UpgradeFirmware()` 等入口；
- 解析服务端 JSON 消息（`tts` / `stt` / `llm` / `mcp` / `notify` / `system` / `alert` / `custom`）。

线程安全约定：

- 其他任务不能直接调用修改状态的私有方法；
- 使用 `Schedule(std::function<void()>&&)` 把闭包投递到主任务；
- 或设置事件位，由 `Run()` 统一处理；
- `Application` 是单例（`GetInstance()`），构造/析构私有。

### 5.2 Board（硬件抽象层）

文件：`main/boards/common/board.h`、`main/boards/common/board.cc`

`Board` 是对板卡的唯一抽象入口：

```cpp
class Board {
public:
    static Board& GetInstance();                 // 懒加载 create_board()
    virtual std::string GetBoardType() = 0;      // 上报的板卡类型
    virtual AudioCodec* GetAudioCodec() = 0;
    virtual NetworkInterface* GetNetwork() = 0;
    virtual void StartNetwork() = 0;
    virtual void SetNetworkEventCallback(...);
    virtual Display* GetDisplay();               // 默认 NoDisplay
    virtual Led* GetLed();                       // 默认 NoLed
    virtual Backlight* GetBacklight();           // 默认 nullptr
    virtual Camera* GetCamera();                 // 默认 nullptr
    virtual bool GetBatteryLevel(...);           // 默认 false
    virtual std::string GetBoardJson() = 0;
    virtual std::string GetDeviceStatusJson() = 0;
    ...
};
```

- 每个构建只允许一个 `DECLARE_BOARD(ClassName)`，它导出 `create_board()`；`Board::GetInstance()` 首次调用时创建具体板卡单例。
- 板卡负责初始化 I2C/SPI/I2S、显示屏、音频编解码器、按键、背光、电池检测、摄像头等，并组合通用组件。
- `Board::GetSystemInfoJson()` 汇总芯片、Flash、PSRAM、MAC、UUID、分区表、OTA 分区、显示信息、板卡信息，供 MCP `self.get_device_status` 使用。
- `Board` 构造函数生成并持久化 UUID（NVS namespace `board`），它是软件设备唯一标识，擦除 NVS 或整片重刷会重置。

常见网络基类（`main/boards/common/`）：

| 类 | 说明 |
| --- | --- |
| `WifiBoard` | Wi-Fi 连接、配网模式、连接超时、DHCP hostname |
| `Ml307Board` | ML307 Cat.1 4G 模组 |
| `Nt26Board` | NT26 Cat.1 4G 模组 |
| `DualNetworkBoard` | 在 Wi-Fi 与 ML307 之间切换，网络类型持久化到 NVS |
| `RndisBoard` | USB RNDIS 网络 |
| `EthernetBoard` | 有线以太网（按 Kconfig 启用） |

### 5.3 Audio（音频子系统）

文件：`main/audio/`

音频服务是独立于板卡和芯片语音管线的核心服务，负责采集、播放、Opus 编解码、唤醒词、VAD/AEC 以及音频电源管理。

#### 5.3.1 数据流

```mermaid
flowchart LR
    Mic[麦克风] --> Codec[AudioCodec]
    Codec --> Input[AudioInputTask]
    Input --> Engine[AudioEngine]
    Engine --> Wake[唤醒词事件]
    Engine --> PCM[16 kHz 单声道 PCM]
    PCM --> EncodeQ[audio_encode_queue_]
    EncodeQ --> OpusEnc[OpusCodecTask 编码]
    OpusEnc --> SendQ[audio_send_queue_]
    SendQ --> App[Application / Protocol]

    App --> DecodeQ[audio_decode_queue_]
    DecodeQ --> OpusDec[OpusCodecTask 解码]
    OpusDec --> PlayQ[audio_playback_queue_]
    PlayQ --> Output[AudioOutputTask]
    Output --> Codec2[AudioCodec]
    Codec2 --> Speaker[扬声器]
```

#### 5.3.2 输入引擎

| 目标平台 | 引擎 | 唤醒词 | 上行处理 |
| --- | --- | --- | --- |
| ESP32-S3 / P4 / S31 | `AfeAudioEngine` | AFE 内 WakeNet，或 AFE 输出接 MultiNet | 开启音频处理时提供 FD AEC + VAD |
| ESP32 / C3 / C5 / C6 | `LiteAudioEngine` | 配置后使用独立 WakeNet | 原始单声道 PCM |

- `AfeAudioEngine` 内部只创建一个 FD AFE 实例，WakeNet 与上行语音处理共享它，避免重复管线。
- 自定义 MultiNet 唤醒词通过 `CustomWakeWord` 处理；小内存目标不创建 MultiNet。
- AFE 配置使用 `FD_LOW_COST` AEC 与 `AEC_NLP_LEVEL_VERYAGGR`；由于项目不附带 NSNet 模型，噪声抑制被有意关闭。
- 唤醒词音频上传开启时，最近约 2 秒 PCM 存入 64 KB PSRAM 环形缓冲（`WakeWordAudioCache`），按 Opus 帧读取，避免每块分配内部 SRAM。

#### 5.3.3 任务与队列

| 任务 | 职责 |
| --- | --- |
| `AudioInputTask` | 读取 codec 输入，送入唯一选定的 `AudioEngine` |
| `AudioOutputTask` | 将解码后的 PCM 写入 codec 输出 |
| `OpusCodecTask` | 上行 PCM→Opus 编码、下行 Opus→PCM 解码 |
| AFE fetch task | 仅 S3/P4/S31，由 `AfeAudioEngine` 创建 |

- 队列使用编译期固定容量 `FixedQueue`，避免运行时 deque 节点分配：
  - `audio_encode_queue_`：最多 2 个编码任务；
  - `audio_playback_queue_`：最多 2 个播放任务；
  - `audio_decode_queue_`：按 1200 ms / 60 ms 计算容量；
  - `audio_send_queue_`：按 2400 ms / 60 ms 计算容量；
  - `audio_testing_queue_`：10 秒录音自测容量。
- Opus 帧长由 `OPUS_FRAME_DURATION_MS`（默认 60 ms）决定，编码配置为 16 kHz、单声道、16 bit、VBR、DTX。
- 播放排空通过 `on_playback_drained` 回调通知应用，用于自动模式下延迟开启监听，避免把设备自身播放声当成用户输入。

#### 5.3.4 AEC 模式

`AecMode`：

- `kAecOff`：关闭；
- `kAecOnDeviceSide`：设备侧 AEC（需要干净的回采参考和声学隔离，由 Kconfig/板卡决定）；
- `kAecOnServerSide`：服务端 AEC（需要服务器支持）。

服务端 AEC 场景下，发送队列会携带时间戳（`BinaryProtocol2.timestamp` / 音频包元数据），供服务端对齐参考信号。

#### 5.3.5 音频编解码器

`AudioCodec` 抽象了 I2S 输入/输出、采样率、通道数、音量、增益、使能状态：

- `Es8311AudioCodec`（最常见）
- `Es8374AudioCodec` / `Es8388AudioCodec` / `Es8389AudioCodec`
- `BoxAudioCodec`（ES7210 麦克风阵列 + 编解码器组合）
- `NoAudioCodec`（无外部 codec，直接 I2S）
- `DummyAudioCodec`（占位）

板卡通过 `GetAudioCodec()` 返回静态实例；核心代码不感知具体 codec 型号。

### 5.4 Protocol（通信协议层）

文件：`main/protocols/`

`Protocol` 是传输无关抽象，定义在 `protocol.h`：

- 生命周期：`Start()`、`OpenAudioChannel()`、`CloseAudioChannel()`、`IsAudioChannelOpened()`；
- 发送：`SendAudio()`、`SendText()`、`SendWakeWordDetected()`、`SendStartListening()`、`SendStopListening()`、`SendAbortSpeaking()`、`SendMcpMessage()`；
- 回调：`OnIncomingAudio`、`OnIncomingJson`、`OnAudioChannelOpened/Closed`、`OnNetworkError`、`OnConnected/Disconnected`。

两种实现：

| 实现 | 控制通道 | 音频通道 | 特点 |
| --- | --- | --- | --- |
| `WebsocketProtocol` | WebSocket | WebSocket 二进制帧 | 实现简单、防火墙友好；支持二进制协议 v1/v2/v3 |
| `MqttProtocol` | MQTT | UDP（AES-CTR 加密） | 低延迟、适合蜂窝网络；需要 UDP 可达 |

协议选择由 OTA 返回的配置决定：有 `mqtt` 配置用 MQTT，否则有 `websocket` 配置用 WebSocket；两者都没有时默认 MQTT。

#### 5.4.1 握手与音频参数

设备连接后发送 `hello`：

```json
{
  "type": "hello",
  "version": 1,
  "features": { "mcp": true, "aec": true, "glyph_push": true },
  "text_font": { "bundle": "noto-v1", "charset": "common", "size": 20, "bpp": 4 },
  "transport": "websocket",
  "audio_params": { "format": "opus", "sample_rate": 16000, "channels": 1, "frame_duration": 60 }
}
```

服务端回复 `hello`，携带 `session_id`、服务端采样率/帧长；MQTT 还会下发 UDP 地址、端口、AES key/nonce。

`features.aec` 在启用服务端 AEC 时置位；`features.mcp` 表示支持设备侧 MCP；`glyph_push` 与 `text_font` 是可选的动态字形推送扩展。

#### 5.4.2 服务端 JSON 消息

`Application::InitializeProtocol()` 中按 `type` 分发：

| type | 含义 |
| --- | --- |
| `tts` | TTS 开始/停止/句子开始（可携带动态字形） |
| `stt` | 语音识别文本 |
| `llm` | 情感/表情 |
| `mcp` | MCP 请求（JSON-RPC） |
| `notify` | 通知音频 URL + 字幕时间轴 |
| `system` | 系统命令（如 `reboot`） |
| `alert` | 弹窗/提示（status/message/emotion） |
| `custom` | 自定义消息（需 `CONFIG_RECEIVE_CUSTOM_MESSAGE`） |

`tts` / `stt` / `llm` / `notify` 等消息引发的 UI 更新通过 `Schedule()` 切回主任务执行；`mcp` 请求则在协议回调上下文中直接进入 `McpServer` 分发。

### 5.5 MCP Server（设备能力暴露）

文件：`main/mcp_server.{h,cc}`

- `McpServer` 是单例，维护 `McpTool` 列表，实现 JSON-RPC 风格的 `initialize`、`tools/list`、`tools/call`。
- 工具通过 `AddTool(name, description, PropertyList, callback)` 注册；`Property` 支持 bool/int/string、默认值、范围、最大长度校验。
- 返回值支持 `bool`、`int`、`std::string`、`cJSON*`、`ImageContent*`，统一封装为 MCP `content` 数组。
- `user_only` 工具带 `annotations.audience = ["user"]`，对 AI 不可见，仅供用户侧调用。
- 常用工具在 `AddCommonTools()` 中注册，并特意放在列表前面以利用 prompt cache：
  - `self.get_device_status`
  - `self.audio_speaker.set_volume`
  - `self.screen.set_brightness`（有背光时）
  - `self.screen.set_theme`（LVGL 且主题可用时）
  - `self.camera.take_photo`（有摄像头时）
- 板卡可在自己的初始化中注册自定义工具（舵机、GPIO、灯效等）；`PressToTalkMcpTool` 是通用按下说话工具。
- 服务端通过 `{"type":"mcp","payload":{...}}` 下发请求；设备通过 `SendMcpMessage()` 发送响应。

### 5.6 Display / UI（显示层）

文件：`main/display/`

`Display` 是显示抽象：

- 基础能力：`SetStatus`、`ShowNotification`、`SetEmotion`、`SetChatMessage`、`SetTheme`、`UpdateStatusBar`、`SetPowerSaveMode`；
- 扩展能力（默认空实现）：动态字形 `AddTextGlyphs`、资源挂载 `MountAssets`、截图 `SnapshotToJpeg`、预览图、GUI 操作判断等；
- `NoDisplay` 用于无屏板卡；
- `DisplayLockGuard` 统一加锁，避免 LVGL 跨任务访问竞争。

实现层次：

```text
Display
├── NoDisplay
└── LvglDisplay
    ├── LcdDisplay（SpiLcdDisplay / RgbLcdDisplay / MipiLcdDisplay）
    └── OledDisplay（128x32 / 128x64，单色）
└── emote::EmoteDisplay（表情/动画风格，独立资源格式）
```

- `LvglDisplay` 负责 LVGL 显示设备、状态栏、通知、电量、静音、主题、动态字形缓存、截图。
- `LcdDisplay` 负责 LCD 面板初始化后的 UI 布局（顶栏/状态栏/内容/侧栏/底栏）、GIF 表情、聊天字幕、预览图。
- `OledDisplay` 针对单色小屏，支持 128x32/128x64 两套布局。
- `EmoteDisplay` 使用 `esp_emote_expression` / `image_player` 资源包，支持动画弹窗、资源挂载；由 `CONFIG_USE_EMOTE_MESSAGE_STYLE` 选择。
- 字体通过 `LvglFont`、`LvglTheme`、`DynamicGlyphCache` 管理；内置字体由 `main/CMakeLists.txt` 按板卡选择（`font_noto_sans_basic_*`、`font_material_symbols_*`）。
- 语言由 `CONFIG_LANGUAGE_*` 选择，运行时字符串来自 `main/assets/locales/<lang>/`，生成的 `lang_config.h` 不手工修改。

### 5.7 LED

文件：`main/led/`

- `Led` 只有一个接口 `OnStateChanged()`，由 `Application` 在状态变化或 VAD 变化时调用。
- `NoLed`：无灯板卡的空实现。
- `GpioLed`：GPIO + LEDC 调光，支持闪烁、呼吸、渐变。
- `SingleLed`：单颗可寻址 RGB LED（`led_strip`），支持颜色和闪烁。
- `CircularStrip`：环形/条形灯带，支持常亮、单点、多色、闪烁、呼吸、滚动、彩虹、渐隐。
- LED 相关配置常存入 NVS namespace（如 `led_strip`、`display`），用于保存亮度/灯效偏好。

### 5.8 NotifyPlayer（服务端通知播放）

文件：`main/notify/notify_player.{h,cc}`

- 服务端下发 `notify` 消息（`audio_url` + `subtitles`）后，`NotifyPlayer` 在独立任务中：
  1. 通过 `Board::GetNetwork()->CreateHttp()` 建立 HTTP 流；
  2. 用 `OggDemuxer` 解封装 Opus 包；
  3. 将包推入 `AudioService` 的解码队列；
  4. 根据播放进度 `on_playback_progress` 更新字幕；
  5. 播放排空或 HTTP 结束后回调 `finished`。
- 通知播放期间设备进入 `Notifying` 状态；停止/失败/网络断开时回到 `Idle`。
- 通过 `playback_id` 区分不同通知，避免旧任务回调影响新通知。

### 5.9 OTA、Assets、Settings、SystemInfo

#### OTA（`main/ota.{h,cc}`）

- `CheckVersion()`：向 OTA URL 上报设备信息（板卡类型/名称、UUID、MAC、版本、分区等），解析服务端返回：
  - `firmware`：新版本号、下载 URL、是否强制升级；
  - `mqtt` / `websocket`：协议配置（写入 NVS）；
  - `activation`：激活码/质询；
  - 服务器时间。
- `Activate()`：完成激活流程（激活码或质询签名）。
- `StartUpgrade()` / `Upgrade()`：通过 HTTP 流式写入 OTA 分区，回调进度/速度；成功后重启。
- `MarkCurrentVersionValid()`：标记当前固件有效，避免回滚。

#### Assets（`main/assets.{h,cc}`）

- Assets 分区（v2 分区表）存放唤醒词模型、字体、主题、提示音、表情、语言配置等；v1 分区表使用固定 `model` 分区。
- 两种策略：
  - `LvglStrategy`：解析自定义资源索引，`mmap` 资源分区，带校验和验证；
  - `EmoteStrategy`：适配 Emote 资源包格式。
- `Download(url, callback)`：HTTP 下载资源并写入 assets 分区；`Apply()` 挂载并应用主题/模型。
- 服务端可通过 OTA/设置下发 `assets.download_url`，设备在激活阶段检查并更新资源。
- 资源下载/应用期间设备进入 `Upgrading` 状态，并提升功耗等级以保证性能。

#### Settings（`main/settings.{h,cc}`）

- 对 NVS 的轻量封装，支持 string/int/bool 读写、删除键/删除全部。
- 常见 namespace：`board`、`wifi`、`mqtt`、`websocket`、`display`、`audio`、`aec`、`assets`、`led_strip`、`network` 等。
- **NVS key 属于持久化 API**，修改 key 或 namespace 需要考虑迁移。

#### SystemInfo（`main/system_info.{h,cc}`）

- 提供 Flash 大小、最小空闲堆、MAC、芯片型号、User-Agent；
- 打印堆统计、任务列表、CPU 占用、PM lock；
- 用于 OTA 上报、MCP 状态查询和调试。

### 5.10 编译期资源与本地化

- `main/CMakeLists.txt` 负责：
  - 选择 `BOARD_DIR` 与源文件；
  - 选择内置字体、图标字体、默认 emoji 集合；
  - 选择语言 `CONFIG_LANGUAGE_*`；
  - 生成/打包默认或自定义 assets，并 flash 到 `assets` 分区。
- 生成文件（`main/assets/lang_config.h`、mmap 头等）**不要手工修改**。
- 自定义资源可通过 `CONFIG_FLASH_CUSTOM_ASSETS` + `CONFIG_CUSTOM_ASSETS_FILE` 指定本地文件或 URL。

## 6. 板卡与构建配置链

板卡选择是一条强耦合链路，新增板卡必须同时更新相关环节：

```mermaid
flowchart LR
    A[main/boards/<vendor>/<board>/config.json] --> B[scripts/build.py]
    B --> C[main/Kconfig.projbuild<br/>CONFIG_BOARD_TYPE_*]
    C --> D[main/CMakeLists.txt<br/>BOARD_DIR / 字体 / 源文件]
    D --> E[板卡源码 + config.h]
    E --> F[DECLARE_BOARD]
```

各环节职责：

1. **`config.json`**（每个板卡/变体）：
   - `manufacturer`（厂商子目录时必填）
   - `type`（OTA 上报的板卡类型，兼容性敏感）
   - `target`（芯片目标）
   - `builds[]`：`name`（OTA 上报的变体名）、`sdkconfig_append`、可选的 `idf_version`/构建选项。
2. **`scripts/build.py`**：
   - 遍历所有 `config.json`，校验类型/名称/厂商唯一性；
   - 解析变体，生成/更新 `sdkconfig`（`IDF_TARGET`、`CONFIG_BOARD_TYPE_*`、追加选项）；
   - 调用 `idf.py build`/`merge-bin`/打包发布；
   - `--list-boards`、`--select-changed` 供本地与 CI 使用。
3. **`main/Kconfig.projbuild`**：
   - `choice BOARD_TYPE` 的 `CONFIG_BOARD_TYPE_*` 与 `depends on IDF_TARGET_*`；
   - 功能开关：AEC、音频处理、唤醒词、显示风格、网络类型、BluFi、摄像头、调试等。
4. **`main/CMakeLists.txt`**：
   - 根据 `CONFIG_BOARD_TYPE_*` 设置 `BOARD_DIR`、字体、emoji、资源；
   - 追加板卡目录下所有 `.cc/.c`；
   - 定义 `BOARD_TYPE` / `BOARD_NAME` 编译宏（供 OTA 上报）。
5. **板卡源码 + `config.h`**：
   - 引脚、I2C/SPI/I2S 配置、屏幕/音频/按键/电源初始化；
   - 通过 `DECLARE_BOARD(ClassName)` 导出唯一工厂。

构建命令：

```sh
source /path/to/esp-idf/export.sh
python3 scripts/build.py --list-boards
python3 scripts/build.py <board-directory> --name <variant-name>
python3 -m unittest discover -s scripts/tests -v
```

> `build.py` 会改写本地 `sdkconfig` 和构建状态；不要假设 `build/` 仍代表上一次的目标。

## 7. 分区与资源

- `partitions/v1/`：无独立 assets 分区，使用 `model` 分区存放语音模型；部分版本有 `assets_A`。
- `partitions/v2/`：新增 `assets` 分区，支持网络下发/更新唤醒词、字体、主题、提示音、表情等；应用分区相应缩小。
- 分区表按 Flash 容量分为 4M/8M/16M/32M；C3 因 MMU 映射页限制使用更小的 assets 分区。
- assets 分区通常以 `spiffs` subtype 标记，运行时通过 `esp_partition_mmap` 映射，带校验和；下载时按扇区擦写。
- v1 → v2 迁移需要重刷分区表，并让设备重新下载/烧录资源。

## 8. 并发、内存与实时性

### 8.1 任务与执行上下文

| 上下文 | 运行内容 |
| --- | --- |
| main task | `Application::Initialize()`、`Run()` 主事件循环、主任务调度队列 |
| `audio_input` | codec 读取 + `AudioEngine::Feed` |
| `audio_output` | 解码 PCM 写 codec |
| `opus_codec` | Opus 编码/解码 |
| AFE fetch（S3/P4/S31） | AFE 处理、唤醒词/VAD 输出 |
| `activation` | 资源检查、OTA、协议初始化 |
| `notify_http` | 通知音频 HTTP 拉流 + Ogg 解封装 |
| LED 定时器/任务 | 闪烁、呼吸、渐变 |
| 网络/事件回调 | Wi-Fi/4G/协议回调，通常只设置事件位或 `Schedule()` |

### 8.2 并发规则

- 回调可能不在主任务上下文：**不要直接修改应用状态或 UI**。
- 使用 `Application::Schedule()` 或 `xEventGroupSetBits()` 切回主任务。
- 音频路径避免阻塞、避免无界队列、避免重复大块分配。
- 队列容量编译期固定；Opus 编码直接写入包 payload，减少临时缓冲。
- LVGL 访问必须通过 `DisplayLockGuard`。
- `cJSON` 注意所有权：解析出的对象由调用方管理，传递指针时明确生命周期。

### 8.3 内存

- 小内存目标（ESP32/C3/C5/C6）使用 `LiteAudioEngine`，不创建 AFE/MultiNet。
- S3/P4/S31 可利用 PSRAM：LVGL 缓冲、唤醒词环形缓冲、图像/表情资源等。
- assets 通过 mmap 按需读取，避免整包复制到 RAM。
- 代码中通过 `SystemInfo::PrintHeapStats()` 周期性观察堆使用。

## 9. 扩展点

### 9.1 新增板卡

按 `docs/custom-board.md`：

1. 在 `main/boards/<vendor>/<board>/` 创建 `config.h`、`config.json`、板卡 `.cc`、`README.md`；
2. 在 `main/Kconfig.projbuild` 添加 `CONFIG_BOARD_TYPE_*`（带正确的 `IDF_TARGET` 依赖）；
3. 在 `main/CMakeLists.txt` 添加 `elseif(CONFIG_BOARD_TYPE_*)` 分支，设置 `BOARD_DIR`、字体、emoji；
4. 板卡类继承合适的网络基类（`WifiBoard`/`Ml307Board`/`DualNetworkBoard`/...），实现 `GetAudioCodec()`、`GetDisplay()` 等；
5. 确保**恰好一个** `DECLARE_BOARD`；
6. 使用 `build.py` 构建并做硬件冒烟测试。

禁止为了适配新硬件修改已有板卡的引脚；应新增唯一命名的板卡或发布变体（板卡身份影响 OTA 兼容性）。

### 9.2 新增音频编解码器

- 继承 `AudioCodec`，实现 `Read()` / `Write()` 及初始化；
- 在 `main/CMakeLists.txt` 的 `SOURCES` 中加入实现；
- 板卡 `GetAudioCodec()` 返回实例；
- 验证采样率、通道、增益、PA 使能、AEC 回采参考。

### 9.3 新增显示实现

- 继承 `Display` 或 `LvglDisplay`；
- 实现 `Lock/Unlock`、`SetupUI`、状态/表情/聊天消息等；
- 如果使用 LVGL，注意 PSRAM 缓冲、刷新任务、主题与字体；
- 无屏板卡使用 `NoDisplay`。

### 9.4 新增协议

- 继承 `Protocol`，实现生命周期、发送与回调；
- 复用 `AudioStreamPacket`、`ListeningMode`、`AbortReason` 等共享语义；
- 修改共享消息语义时，必须同时验证 WebSocket 与 MQTT/UDP；
- 在 `Application::InitializeProtocol()` 中根据 OTA 配置选择实现。

### 9.5 新增 MCP 工具

- 在板卡初始化或 `AddCommonTools()` 中调用 `McpServer::GetInstance().AddTool(...)`；
- 使用 `Property` 声明参数类型、范围、默认值、最大长度；
- 工具回调应快速返回；耗时操作（拍照、网络）注意任务优先级与超时；
- 用户专属工具使用 `AddUserOnlyTool`，避免暴露给 AI。

## 10. 构建与验证

### 10.1 构建矩阵

- CI：`.github/workflows/build.yml`，使用 `espressif/idf:release-v6.1` 容器；
- `scripts/ci/representative-variants.json` 定义代表性变体；
- `build.py --select-changed` 根据改动文件选择受影响的板卡/变体；
- 每个变体产出 `build/merged-binary.bin` 并上传 artifact。

### 10.2 验证建议

| 改动类型 | 建议验证 |
| --- | --- |
| 仅板卡 | 构建受影响变体，冒烟测试改动硬件 |
| 核心/通用板卡/音频/协议/显示/依赖/Kconfig/CMake | 运行主机测试，构建代表性芯片/网络路径 |
| 协议共享语义 | 同时验证 WebSocket 与 MQTT/UDP |
| 音频 | 采集、播放、唤醒/VAD、打断、重连、适用 AEC 模式 |
| UI/资源 | 无屏/OLED/LVGL 路径、分区大小 |
| 发布 | 检查 `releases/`、OTA 兼容性、板卡身份 |

> 构建成功不等于硬件验证；涉及音频、显示、网络、电源的改动必须在目标板卡上实测。

## 11. 关键约束（来自 AGENTS.md）

- 保持工作区无关改动不被破坏，补丁聚焦。
- 一个构建必须导出恰好一个 `DECLARE_BOARD(...)`。
- 不得为适配新硬件修改已有板卡引脚；新增唯一命名的板卡/变体。
- 核心代码只依赖 `Board` 接口，不依赖具体板卡类或板卡 `config.h`。
- 摄像头、背光、显示、LED、电池等能力按可选处理。
- 状态变化必须经过 `SetDeviceState()` 和状态机。
- 回调可能不在主任务，应用状态修改必须 `Schedule()` 或事件位。
- 不阻塞主事件循环/音频任务；避免无界队列和音频路径重复大分配。
- 共享消息语义放在 `Protocol`；修改时验证两种传输。
- 网络输入需校验，`cJSON` 所有权要正确；NVS key 是持久化 API，变更需迁移。
- 目标相关功能用 Kconfig/组件规则保护；不要假设所有目标都有 PSRAM 或 S3/P4 资源。
- 不手工编辑生成/厂商输出：`build/`、`releases/`、`managed_components/`、`components/`、`sdkconfig*`、`main/assets/lang_config.h`、生成的 mmap 头。
- 只对改动的 C/C++ 文件使用仓库 `.clang-format` 格式化。

## 12. 关键文件索引

| 关注点 | 文件 |
| --- | --- |
| 启动 | `main/main.cc` |
| 应用编排/事件循环 | `main/application.{h,cc}` |
| 状态机 | `main/device_state*.{h,cc}` |
| 板卡抽象 | `main/boards/common/board.h` |
| 网络基类 | `main/boards/common/{wifi,ml307,nt26,dual_network,rndis,ethernet}_board.*` |
| 音频服务 | `main/audio/audio_service.{h,cc}` |
| 音频引擎 | `main/audio/engines/*`、`main/audio/wake_words/*` |
| 音频编解码器 | `main/audio/codecs/*` |
| 协议抽象 | `main/protocols/protocol.h` |
| WebSocket | `main/protocols/websocket_protocol.*` |
| MQTT + UDP | `main/protocols/mqtt_protocol.*` |
| MCP | `main/mcp_server.{h,cc}` |
| 显示抽象 | `main/display/display.h` |
| LCD/OLED/LVGL | `main/display/lcd_display.*`、`oled_display.*`、`lvgl_display/*` |
| Emote | `main/display/emote_display.*` |
| LED | `main/led/*` |
| 通知播放 | `main/notify/notify_player.*` |
| OTA | `main/ota.{h,cc}` |
| 资源 | `main/assets.{h,cc}`、`main/assets/` |
| 设置/NVS | `main/settings.{h,cc}` |
| 系统信息 | `main/system_info.{h,cc}` |
| 构建入口 | `scripts/build.py`、`main/CMakeLists.txt`、`main/Kconfig.projbuild` |
| 分区 | `partitions/v1/`、`partitions/v2/` |
| 专题文档 | `docs/websocket.md`、`docs/mqtt-udp.md`、`docs/mcp-protocol.md`、`docs/custom-board.md`、`main/audio/README.md` |

---

如需继续深入某个子系统，建议从对应的专题文档和头文件开始：协议看 `docs/websocket.md` / `docs/mqtt-udp.md`，音频看 `main/audio/README.md`，板卡看 `docs/custom-board.md`。
