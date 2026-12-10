# Otto 机器人（otto-robot）使用与实现文档

> 适用代码版本：`PROJECT_VER = 2.5.3`
> 对应板卡目录：`main/boards/otto-robot/`
> 本文整合了 Otto 的构建、烧录、云端语音控制、微信小程序控制、MCP、动作系统和表情系统。快速变化的实现细节以源码为准。

## 总结（先看这里）

Otto 在本项目中对应 **`otto-robot`** 板卡，目标芯片为 **ESP32-S3**，通过 `WifiBoard` 联网，既可以由云端小智 AI 通过 MCP 控制，也可以由同一局域网内的微信小程序通过本地 WebSocket 控制。

| 项目 | 结论 |
| --- | --- |
| 板卡类型 | `otto-robot` |
| 构建变体 | `otto-robot` |
| 芯片目标 | `esp32s3` |
| 构建命令 | `python scripts/build.py otto-robot --name otto-robot` |
| 烧录命令 | `idf.py -p COMx flash monitor` |
| 云端控制 | 语音 → ASR → LLM → 云端 MCP Client → 设备 MCP Server |
| 小程序控制 | `ws://设备IP:8080/ws` + JSON-RPC 2.0 / MCP |
| 动作调度 | `main/boards/otto-robot/otto_controller.cc` |
| 动作实现 | `main/boards/otto-robot/otto_movements.cc` |
| 舵机底层 | `main/boards/otto-robot/oscillator.cc` |
| 表情显示 | `main/boards/otto-robot/otto_emoji_display.cc` |
| 表情查找 | `main/display/lcd_display.cc` + `emoji_collection.cc` |
| GIF 资源 | `main/boards/otto-robot/emoji/`（彩色，`scripts/colorize_otto_emoji.py` 生成） |
| 动作入口 | MCP 工具 `self.otto.action`、`self.otto.servo_sequences` |
| 表情入口 | 云端 `llm` 消息中的 `emotion` 字段 |
| 注意 | 仓库没有名为“闪猫1号”的独立板卡；若硬件与 Otto DIY 一致，使用 `otto-robot` |

---

## 1. 板卡与硬件

### 1.1 板卡定义

Otto 的板卡配置位于：

```text
main/boards/otto-robot/
├── config.json          # 板卡类型、target、构建选项
├── config.h             # 引脚、屏幕、音频、硬件版本配置
├── otto_robot.cc        # 板卡初始化、Wi-Fi、WebSocket 服务
├── otto_controller.cc   # MCP 工具、动作队列、动作调度
├── otto_movements.cc    # 行走/转身/跳跃等动作实现
├── oscillator.cc        # 舵机角度控制与插值
├── otto_emoji_display.cc# Otto 屏幕表情显示
├── websocket_control_server.cc # 局域网 WebSocket 控制服务
└── README.md            # 动作、参数、WebSocket 调试说明
```

`config.json` 主要内容：

```json
{
  "type": "otto-robot",
  "target": "esp32s3",
  "builds": [{
    "name": "otto-robot",
    "build_options": {
      "camera_hmirror": true,
      "camera_vflip": true
    },
    "sdkconfig_append": [
      "CONFIG_HTTPD_WS_SUPPORT=y",
      "CONFIG_CAMERA_OV2640=y",
      "CONFIG_CAMERA_OV3660=y"
    ]
  }]
}
```

- `CONFIG_HTTPD_WS_SUPPORT=y`：启用 `esp_http_server` 的 WebSocket 能力，小程序控制依赖它。
- `CONFIG_CAMERA_OV2640=y` / `OV3660=y`：支持两种摄像头。
- `camera_hmirror` / `camera_vflip`：摄像头镜像/翻转。

### 1.2 硬件版本自动识别

Otto 有两种硬件版本：

- **摄像头版**
- **无摄像头版**

启动时固件检测 `GPIO15`、`GPIO16`：

- 两脚连续采样稳定为高 → 摄像头版
- 否则 → 无摄像头版

对应代码：

```text
main/boards/otto-robot/otto_robot.cc: DetectHardwareVersion()
```

因此同一份固件可以兼容两种硬件版本，不需要分别编译。

### 1.3 摄像头自动识别

摄像头版会继续通过 I2C 检测摄像头：

| 型号 | PID |
| --- | --- |
| OV2640 | `0x2640` / `0x2626` |
| OV3660 | `0x3660` |

检测不到摄像头时，会跳过摄像头初始化，其他功能继续运行。

对应代码：

```text
main/boards/otto-robot/otto_robot.cc: DetectCamera()
```

### 1.4 屏幕与音频

| 项目 | 配置 |
| --- | --- |
| 屏幕 | ST7789，240×240，SPI |
| 字体 | `font_noto_sans_basic_16_4` |
| 图标字体 | `font_material_symbols_16_4` |
| 默认表情集合 | `otto-gif-color`（仓库内彩色 GIF） |
| 音频（摄像头版） | I2S 双工，16 kHz |
| 音频（无摄像头版） | I2S 单工，输入 16 kHz / 输出 24 kHz |

### 1.5 舵机

Otto 使用 6 路舵机（手部可选）：

| 索引 | 名称 | 宏 |
| --- | --- | --- |
| 0 | 左腿 | `LEFT_LEG` |
| 1 | 右腿 | `RIGHT_LEG` |
| 2 | 左脚 | `LEFT_FOOT` |
| 3 | 右脚 | `RIGHT_FOOT` |
| 4 | 左手 | `LEFT_HAND` |
| 5 | 右手 | `RIGHT_HAND` |

引脚定义在 `config.h` 的 `HardwareConfig` 中，分摄像头版和无摄像头版两套。

> “闪猫1号”如果使用不同主控、不同引脚或不同屏幕，不能直接改 Otto 的引脚，应新增板卡配置。仓库中目前只有 `otto-robot` 板卡。

---

## 2. 构建与烧录

### 2.1 环境要求

- ESP-IDF ≥ 6.0.1，推荐 **6.1**
- Windows 上使用 **VS Code ESP-IDF Terminal** 或 **PowerShell**
- 不要在 Git Bash 中运行 `idf.py`，ESP-IDF 6.1 会提示 `MSys/Mingw is no longer supported`

### 2.2 构建

```powershell
cd E:\shepeng\robot\xiaozhi-esp32

python scripts/build.py otto-robot --name otto-robot
```

`build.py` 会：

1. 设置 `IDF_TARGET=esp32s3`
2. 设置 `CONFIG_BOARD_TYPE_OTTO_ROBOT=y`
3. 应用 `config.json` 中的摄像头和 WebSocket 配置
4. 首次构建时下载 `main/idf_component.yml` 中的组件到 `managed_components/`
5. 选择 Otto 字体和 `otto-gif-color` 彩色表情资源
6. 生成固件和资源镜像

产物：

```text
build/xiaozhi.bin
build/generated_assets.bin
build/merged-binary.bin
```

### 2.3 烧录

```powershell
idf.py -p COM3 flash monitor
```

`COM3` 换成实际串口。也可以用 VS Code ESP-IDF 扩展的 **Flash / Monitor** 按钮。

### 2.4 首次启动

1. 设备进入 Wi-Fi 配网模式，热点名形如 `Xiaozhi-XXXX`。
2. 手机连接该热点，配置 Wi-Fi。
3. 在 [xiaozhi.me](https://xiaozhi.me) 控制台绑定/激活设备。
4. 设备进入 `Idle`，可以语音唤醒或通过小程序控制。

### 2.5 构建选项

`config.json` 已经为 Otto 设好默认值，通常直接构建即可。

如需覆盖摄像头镜像/翻转：

```powershell
python scripts/build.py otto-robot --name otto-robot --build-options-json "{\"camera_hmirror\":true,\"camera_vflip\":true}"
```

---

## 3. 固件运行结构

### 3.1 启动流程

```mermaid
sequenceDiagram
    participant App as app_main
    participant Board as OttoRobot
    participant Wifi as WifiBoard
    participant WS as WebSocketControlServer
    participant MCP as McpServer

    App->>Board: Board::GetInstance()
    Board->>Board: 检测硬件版本/摄像头
    Board->>Board: 初始化 SPI/屏幕/舵机/音频
    Board->>MCP: RegisterMcpTools()
    App->>App: Application::Initialize()
    App->>Wifi: StartNetwork()
    Wifi-->>Board: 网络连接
    Board->>WS: Start(8080)
    WS->>MCP: 等待小程序 tools/call
```

### 3.2 WebSocket 控制服务

Otto 在 `StartNetwork()` 中启动本地 WebSocket 服务：

```text
main/boards/otto-robot/otto_robot.cc
    StartNetwork()
    InitializeWebSocketControlServer()
```

`WebSocketControlServer::Start(8080)`：

| 项目 | 值 |
| --- | --- |
| 端口 | `8080` |
| URI | `/ws` |
| 最大客户端 | 7 |
| 控制端口 | `32769` |
| 消息类型 | 文本 JSON |
| 单条消息上限 | 约 4 KB |
| 加密/认证 | 无，仅限局域网 |

### 3.3 消息转发到 MCP

`websocket_control_server.cc` 的 `HandleMessage()` 支持两种格式：

```json
// 1. 设备协议包装格式
{"type":"mcp","payload":{"jsonrpc":"2.0","method":"tools/call",...}}

// 2. 直接 JSON-RPC
{"jsonrpc":"2.0","method":"tools/call",...}
```

然后交给：

```cpp
McpServer::GetInstance().ParseMessage(payload, response_sender);
```

- `response_sender` 绑定当前 socket 和 client id，响应只回给该客户端。
- 工具调用会通过 `Application::Schedule()` 投递到主任务执行。
- 响应通过 `httpd_queue_work()` + `httpd_ws_send_frame_async()` 异步发回，避免阻塞 HTTP 服务任务。

---

## 4. 控制方式

### 4.1 云端语音 + MCP

```text
用户语音
  → 云端 ASR
  → LLM 选择工具
  → 云端 MCP Client 发送 tools/call
  → 设备 MCP Server
  → OttoController / 其他工具
  → 返回结果
  → LLM 生成回答
```

设备端注册的主要工具：

| 工具 | 作用 |
| --- | --- |
| `self.otto.action` | 执行预定义动作 |
| `self.otto.servo_sequences` | 自定义舵机序列/振荡动作 |
| `self.otto.stop` | 停止动作并复位 |
| `self.otto.set_trim` | 单舵机微调 |
| `self.otto.get_trims` | 获取微调值 |
| `self.otto.get_status` | `moving` / `idle` |
| `self.battery.get_level` | 电池电量/充电状态 |
| `self.otto.get_ip` | 获取 Wi-Fi IP |
| `self.get_device_status` | 设备综合状态 |
| `self.audio_speaker.set_volume` | 音量 |
| `self.screen.set_brightness` | 屏幕亮度 |
| `self.camera.take_photo` | 拍照（有摄像头时） |

### 4.2 微信小程序控制

小程序源码不在本仓库，二维码只是入口。固件侧只负责提供本地 WebSocket 服务。

小程序连接：

```text
ws://设备IP:8080/ws
```

调用流程：

```json
// 1. 初始化
{"jsonrpc":"2.0","method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{}},"id":1}

// 2. 获取工具
{"jsonrpc":"2.0","method":"tools/list","params":{},"id":2}

// 3. 执行动作
{
  "jsonrpc":"2.0",
  "method":"tools/call",
  "params":{
    "name":"self.otto.action",
    "arguments":{"action":"walk","steps":3,"speed":800}
  },
  "id":3
}
```

响应示例：

```json
{
  "jsonrpc":"2.0",
  "id":3,
  "result":{
    "content":[{"type":"text","text":"true"}],
    "isError":false
  }
}
```

### 4.3 小程序如何获得设备 IP

- 固件端**没有实现 mDNS/UDP 广播发现**，只提供 8080 端口的 WebSocket 服务。
- 可以通过串口日志、路由器后台、或小程序自身的输入/发现逻辑获取 IP。
- `self.otto.get_ip` 是 MCP 工具，必须先建立连接才能调用，不适合作为首次发现的唯一手段。
- 手机和 Otto 必须在同一局域网；路由器不能开启 AP 隔离/客户端隔离。

### 4.4 本地控制的安全限制

- 使用 `ws://` 明文 WebSocket，没有认证和 TLS。
- 任何能访问设备 8080 端口的局域网客户端都可以调用工具。
- 不要把 8080 端口映射到公网。
- 默认 `tools/list` 不列出 user-only 工具，但直接按名称调用仍可能成功，因此不要把端口暴露给不可信网络。

### 4.5 这个 MCP 和大模型的 MCP 是一个意思吗

是同一个 **Model Context Protocol** 概念，但本项目是面向设备的**精简子集 + 自定义传输**。

| 方面 | 标准 MCP | 本项目 |
| --- | --- | --- |
| 消息格式 | JSON-RPC 2.0 | JSON-RPC 2.0 |
| 角色 | Client / Server | 云端或小程序 = Client；设备 = Server |
| 能力 | tools/resources/prompts/sampling 等 | 只实现 `initialize` / `tools/list` / `tools/call` |
| 传输 | stdio、HTTP+SSE、Streamable HTTP | WebSocket / MQTT+UDP |
| 消息包装 | 标准 MCP | 外面可能包一层 `{"type":"mcp","payload":...}` |
| 协议版本 | 多个版本 | `2024-11-05` |

另外，**大模型本身不直接说 MCP**。通常是云端后端作为 MCP Client，把设备工具转换成 LLM 的 function/tool schema，LLM 决定调用哪个工具，后端再发送 `tools/call`。

---

## 5. 动作系统

### 5.1 代码地图

```text
main/boards/otto-robot/
├── otto_controller.cc   # 动作枚举、MCP 工具、动作队列、任务
├── otto_movements.cc    # 具体动作算法
├── otto_movements.h     # 动作函数声明
├── oscillator.cc/.h     # 单个舵机的角度/插值/限速
└── config.h             # 舵机引脚
```

### 5.2 动作调用链

```mermaid
flowchart LR
    A[语音 / LLM / 小程序] --> B[MCP tools/call]
    B --> C[self.otto.action]
    C --> D[otto_controller.cc<br/>RegisterMcpTools]
    D --> E[QueueAction]
    E --> F[ActionTask]
    F --> G[otto_movements.cc<br/>Walk/Turn/Jump...]
    G --> H[oscillator.cc]
    H --> I[舵机 GPIO]
```

### 5.3 `otto_controller.cc` 关键位置

| 内容 | 位置 |
| --- | --- |
| `ActionType` 枚举 | `otto_controller.cc:40` |
| `ActionTask` 动作任务 | `otto_controller.cc:71` |
| 动作 `switch` 分发 | `otto_controller.cc:299` |
| `QueueAction` 入队 | `otto_controller.cc:432` |
| `RegisterMcpTools` | `otto_controller.cc:533` |
| `self.otto.action` 注册 | `otto_controller.cc:533` |
| `self.otto.servo_sequences` | `otto_controller.cc:668` |
| `self.otto.stop` | `otto_controller.cc:708` |
| `self.otto.set_trim` | `otto_controller.cc:722` |
| `self.otto.get_trims` | `otto_controller.cc:782` |
| `self.otto.get_status` | `otto_controller.cc:805` |
| `self.battery.get_level` | `otto_controller.cc:810` |
| `self.otto.get_ip` | `otto_controller.cc:824` |

### 5.4 动作名称 → 实现函数

`self.otto.action` 当前暴露的动作：

| action | 函数 | 实现位置 |
| --- | --- | --- |
| `walk` | `Otto::Walk()` | `otto_movements.cc:301` |
| `turn` | `Otto::Turn()` | `:339` |
| `jump` | `Otto::Jump()` | `:286` |
| `swing` | `Otto::Swing()` | `:495` |
| `moonwalk` | `Otto::Moonwalker()` | `:577` |
| `bend` | `Otto::Bend()` | `:382` |
| `shake_leg` | `Otto::ShakeLeg()` | `:417` |
| `sit` | `Otto::Sit()` | `:462` |
| `showcase` | `Otto::Showcase()` | `:907` |
| `home` | `Otto::Home()` | `:233` |
| `updown` | `Otto::UpDown()` | `:475` |
| `whirlwind_leg` | `Otto::WhirlwindLeg()` | `:642` |
| `hands_up` | `Otto::HandsUp()` | `:664` |
| `hands_down` | `Otto::HandsDown()` | `:691` |
| `hand_wave` | `Otto::HandWave()` | `:712` |
| `windmill` | `Otto::Windmill()` | `:744` |
| `takeoff` | `Otto::Takeoff()` | `:762` |
| `fitness` | `Otto::Fitness()` | `:782` |
| `greeting` | `Otto::Greeting()` | `:805` |
| `shy` | `Otto::Shy()` | `:834` |
| `radio_calisthenics` | `Otto::RadioCalisthenics()` | `:860` |
| `magic_circle` | `Otto::MagicCircle()` | `:892` |

代码里还实现了以下动作，但**当前 `self.otto.action` 字符串映射没有暴露**：

```text
TiptoeSwing, Jitter, AscendingTurn, Crusaito, Flapping
```

它们属于预留动作，需要先在 `RegisterMcpTools()` 里增加字符串映射才能通过 MCP 调用。

### 5.5 动作参数

`self.otto.action` 的通用参数：

| 参数 | 范围 | 默认 | 说明 |
| --- | --- | --- | --- |
| `steps` | 1–100 | 3 | 步数/次数 |
| `speed` | 100–3000 | 700 | 毫秒，数值越小越快 |
| `direction` | -1 / 0 / 1 | 1 | 方向，含义随动作变化 |
| `amount` | 0–170 | 30 | 动作幅度 |
| `arm_swing` | 0–170 | 50 | 手臂摆动幅度 |

手部动作需要硬件配置了手部舵机，否则返回错误。

### 5.6 动作队列与自动复位

- 动作通过 `QueueAction()` 进入队列，由后台任务 `ActionTask` 顺序执行。
- 动作执行不阻塞音频、显示和主事件循环。
- 队列中的动作会依次执行。
- 除 `sit`、`home`、`servo_sequences` 外，动作完成后如果队列已空，通常会调用 `Home()` 复位。
- `self.otto.stop` 会删除动作任务、清空队列并复位。

### 5.7 自定义舵机序列

`self.otto.servo_sequences` 支持两种模式：

1. **普通模式**：直接指定各舵机目标角度和移动速度。
2. **振荡器模式**：指定振幅、中心角、相位差、周期和周期数。

键名：

| 键 | 舵机 |
| --- | --- |
| `ll` | 左腿 |
| `rl` | 右腿 |
| `lf` | 左脚 |
| `rf` | 右脚 |
| `lh` | 左手 |
| `rh` | 右手 |

安全提示（来自代码注释）：

> 左右腿脚振荡时，必须有一只脚保持在 90 度，否则可能损坏机器人。多个序列执行完后，如需复位，应最后单独调用 `self.otto.home`，不要在序列里设置复位参数。

### 5.8 舵机微调

`self.otto.set_trim`：

- 参数：`servo_type`、`trim_value`（-50 到 50 度）
- 微调值保存到 NVS namespace `otto_trims`
- 设置后立即应用到舵机，并执行一个跳跃动作验证
- `self.otto.get_trims` 读取当前值

---

## 6. 表情系统

Otto 的表情是屏幕上的 **GIF 动画**，与驱动舵机的动作是两条独立链路。

### 6.1 代码地图

```text
main/boards/otto-robot/
├── otto_emoji_display.cc/.h   # Otto 专用显示类
└── otto_icon_font.c           # 状态栏图标字体

main/display/
├── lcd_display.cc             # LcdDisplay::SetEmotion()
└── lvgl_display/
    ├── emoji_collection.cc/.h # 表情名 → 图片/GIF
    └── lvgl_theme.cc/.h       # 主题中保存 EmojiCollection

main/boards/otto-robot/emoji/                           # 彩色 GIF 资源（仓库内）
managed_components/txp666__otto-emoji-gif-component/gifs/  # 上游灰度源，仅作生成输入
```

### 6.2 表情调用链

```mermaid
flowchart LR
    A[云端 LLM: type=llm, emotion=happy] --> B[Application]
    B --> C[display->SetEmotion]
    C --> D[LcdDisplay::SetEmotion]
    D --> E[EmojiCollection::GetEmojiImage]
    E --> F{找到 GIF?}
    F -->|是| G[LvglGif 播放]
    F -->|否| H[Noto emoji / Material Symbols 兜底]
```

关键位置：

| 内容 | 位置 |
| --- | --- |
| Otto 表情显示类 | `main/boards/otto-robot/otto_emoji_display.cc` |
| 默认表情 | `otto_emoji_display.cc:45`，`SetEmotion("staticstate")` |
| 表情入口 | `main/display/lcd_display.cc:1178` |
| 表情查找 | `main/display/lvgl_display/emoji_collection.cc:11` |
| 运行时加载资源 | `main/assets.cc:338` |
| 资源打包 | `scripts/build_default_assets.py:860` |
| GIF 选择 | `main/CMakeLists.txt:817`，`DEFAULT_EMOJI_COLLECTION otto-gif-color` |
| 彩色 GIF 生成 | `scripts/colorize_otto_emoji.py` |

### 6.3 GIF 资源

Otto 的表情使用仓库内的**彩色** GIF：

```text
main/boards/otto-robot/emoji/
```

共 21 个：

```text
angry.gif        happy.gif       sad.gif
confident.gif    kissy.gif       shocked.gif
confused.gif     laughing.gif    silly.gif
cool.gif         loving.gif      sleepy.gif
crying.gif       neutral.gif     surprised.gif
delicious.gif    relaxed.gif     thinking.gif
embarrassed.gif  funny.gif       winking.gif
```

文件名去掉 `.gif` 就是表情名，例如 `happy.gif` 对应 `emotion: "happy"`。

这些文件由 `scripts/colorize_otto_emoji.py` 从上游灰度组件生成：

```text
managed_components/txp666__otto-emoji-gif-component/gifs/   # 灰度源（组件管理器下载）
        ↓  只改写 GIF 调色板
main/boards/otto-robot/emoji/                                # 彩色结果
```

脚本只重写**颜色表**（16 级灰度 → 每个表情一条彩色渐变），帧数据、帧时长、处置方式、透明索引全部保持不变，所以文件大小与上游一致（21 个共约 0.96 MB）。

| 项目 | 说明 |
| --- | --- |
| 主题色表 | 脚本里的 `THEMES`（每个表情一组「深色 + 亮色」） |
| 背景 | 默认是主题色的深色调；`--background black` 保持纯黑 |
| 重新生成 | `python scripts/colorize_otto_emoji.py` |
| 查看主题 | `python scripts/colorize_otto_emoji.py --list` |
| 改动后 | 重新构建板卡，刷新 `build/generated_assets.bin` |

不要直接修改 `managed_components/` 里的灰度 GIF（生成物，组件管理器会覆盖）；要改颜色就改脚本里的 `THEMES` 后重新生成。

### 6.4 资源打包流程

```text
main/CMakeLists.txt
  DEFAULT_EMOJI_COLLECTION = otto-gif-color
        ↓
scripts/build_default_assets.py
  get_emoji_collection_path()
  → main/boards/otto-robot/emoji
        ↓
process_emoji_collection()
  → 复制 GIF 到 build/temp_build/assets
  → 生成 index.json:
     {
       "emoji_collection": [
         {"name": "happy", "file": "happy.gif"},
         ...
       ]
     }
        ↓
build/generated_assets.bin
        ↓
烧录到 assets 分区
        ↓
Assets::LvglStrategy::Apply()
  → EmojiCollection::AddEmoji(name, image)
  → 设置到主题和 Display
```

### 6.5 支持的表情名

```text
neutral, happy, laughing, funny, sad, angry, crying,
loving, embarrassed, surprised, shocked, thinking,
winking, cool, relaxed, delicious, kissy, confident,
sleepy, silly, confused
```

如果服务端下发不存在的表情名：

1. 尝试使用 Noto emoji 字体；
2. 再尝试 Material Symbols 图标；
3. 都没有则不显示。

> 注意：`OttoEmojiDisplay::SetupUI()` 默认调用 `SetEmotion("staticstate")`，但彩色集合里也没有 `staticstate.gif`。如果希望待机时有静态表情，可以在 `main/boards/otto-robot/emoji/` 里补一个 `staticstate.gif` 后重新构建，或把默认值改为 `neutral`。

### 6.6 状态栏图标

`otto_icon_font.c` 是状态栏图标字体，用于显示：

- 麦克风（监听中）
- 喇叭（说话中）
- 连接状态

它不是表情系统，和 GIF 表情分开。

---

## 7. 扩展与调试

### 7.1 新增一个动作

1. 在 `otto_controller.cc` 的 `ActionType` 中增加枚举。
2. 在 `ActionTask` 的 `switch` 中增加分支。
3. 在 `RegisterMcpTools()` 的 `self.otto.action` 字符串映射中增加 action 名。
4. 在 `otto_movements.h/.cc` 中实现动作函数。
5. 重新构建并烧录。

### 7.2 自定义表情

1. 准备 GIF，文件名即表情名，例如 `excited.gif`。
2. 通过自定义 assets 包替换/补充 `emoji_collection`，或在组件依赖中提供新的 GIF。
3. 重新生成 assets 并烧录。
4. 让云端下发 `{"type":"llm","emotion":"excited"}` 验证。

### 7.3 本地调试

查看设备 IP：

- 串口日志
- 路由器后台
- 云端 MCP 调用 `self.otto.get_ip`

连接 WebSocket：

```text
ws://设备IP:8080/ws
```

发送 `tools/list` 可以看到所有可用工具；发送 `tools/call` 可以直接测试动作。

### 7.4 常用调试工具

- VS Code ESP-IDF 扩展的 Monitor
- `idf.py -p COMx monitor`
- 任意 WebSocket 调试工具
- 串口日志中的 `OttoRobot`、`WSControl`、`OttoController` TAG

---

## 8. 常见问题

| 现象 | 排查 |
| --- | --- |
| `MSys/Mingw is no longer supported` | 不要在 Git Bash 运行 `idf.py`，改用 PowerShell / ESP-IDF Terminal |
| 找不到 COM 口 | 安装 USB 驱动、换数据线、检查设备管理器 |
| 屏幕白屏/花屏 | 检查屏幕型号、SPI 引脚、镜像/翻转配置 |
| 舵机抖动或设备重启 | 舵机独立供电，共地，不要从 3.3V 取电 |
| 摄像头不工作 | 检查排线、I2C、摄像头型号；无摄像头会自动跳过 |
| 小程序连不上 | 确认同一 Wi-Fi、未开 AP 隔离、IP 正确、8080 端口可达 |
| 动作没有执行 | 检查 `tools/call` 参数、动作名、手部舵机是否存在 |
| 动作后没有复位 | `sit`、`home`、`servo_sequences` 是例外；检查队列是否还有动作 |
| 表情不显示 | 检查 emotion 名是否在 21 个 GIF 中，assets 分区是否正确烧录 |
| 待机无表情 | `staticstate` 当前没有对应 GIF，可改为 `neutral` 或自定义资源 |

---

## 9. 关键文件索引

| 关注点 | 文件 |
| --- | --- |
| 板卡配置 | `main/boards/otto-robot/config.json` |
| 引脚/硬件版本 | `main/boards/otto-robot/config.h` |
| 板卡初始化 | `main/boards/otto-robot/otto_robot.cc` |
| WebSocket 服务 | `main/boards/otto-robot/websocket_control_server.cc` |
| 动作调度/MCP | `main/boards/otto-robot/otto_controller.cc` |
| 动作实现 | `main/boards/otto-robot/otto_movements.cc` |
| 舵机底层 | `main/boards/otto-robot/oscillator.cc` |
| 表情显示 | `main/boards/otto-robot/otto_emoji_display.cc` |
| 状态图标字体 | `main/boards/otto-robot/otto_icon_font.c` |
| 表情入口 | `main/display/lcd_display.cc` |
| 表情集合 | `main/display/lvgl_display/emoji_collection.cc` |
| 资源加载 | `main/assets.cc` |
| GIF 打包 | `scripts/build_default_assets.py` |
| GIF 资源 | `main/boards/otto-robot/emoji/`（彩色，`scripts/colorize_otto_emoji.py` 生成） |
| 动作/协议说明 | `main/boards/otto-robot/README.md` |
| MCP 协议 | `docs/mcp-protocol.md` |
| MCP 使用 | `docs/mcp-usage.md` |

---

## 10. 一句话回顾

- **构建**：`python scripts/build.py otto-robot --name otto-robot`
- **烧录**：`idf.py -p COMx flash monitor`
- **云端控制**：语音 → LLM → MCP → 设备工具
- **小程序控制**：局域网 `ws://设备IP:8080/ws` + JSON-RPC
- **动作**：`otto_controller.cc` 调度，`otto_movements.cc` 实现，`oscillator.cc` 驱动舵机
- **表情**：`lcd_display.cc` 入口，`emoji_collection.cc` 查找，彩色 GIF 在 `main/boards/otto-robot/emoji/`（`scripts/colorize_otto_emoji.py` 生成）
