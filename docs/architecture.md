# XiaoZhi Firmware Architecture

> Code version: `PROJECT_VER = 2.5.3` (see the root `CMakeLists.txt`).
> This document describes the **current implementation**, not an aspirational design. For fast-changing details such as protocol fields and board lists, the dedicated documents and source code remain authoritative.

## 1. What the Project Is

XiaoZhi is an ESP-IDF voice-assistant firmware:

- Voice-first interaction over Wi-Fi, Ethernet, USB RNDIS, or Cat.1 cellular.
- Offline wake words (ESP-SR), Opus audio streaming, AEC, VAD, streaming ASR/LLM/TTS, and Realtime end-to-end voice models.
- **MCP (Model Context Protocol)** lets a cloud model call device-side tools (volume, screen, camera, GPIO, servos, ...).
- One core codebase adapts to many chips and boards through a **Board abstraction + Kconfig + CMake**; each build selects exactly one board implementation.

### 1.1 SDK and targets

- ESP-IDF v6.1 is recommended; the minimum supported SDK is v6.0.1. IDF 5.x is not supported.
- Supported targets: `esp32`, `esp32c3`, `esp32c5`, `esp32c6`, `esp32s3`, `esp32p4`, `esp32s31`.
- The repository currently contains about **156 board directories and 189 build entries** under `main/boards/**/config.json`. The actual buildable set is further filtered by IDF version and target.

### 1.2 Main third-party components

| Area | Components |
| --- | --- |
| Wake word / audio front end | `espressif/esp-sr` (WakeNet, MultiNet, AFE) |
| Audio codec | `espressif/esp_audio_codec`, `esp_audio_effects`, Opus |
| Display | `lvgl/lvgl`, `esp_lvgl_port`, LCD panel drivers |
| Image / emote | `esp_image_effects`, `image_player`, `esp_emote_expression` |
| Networking | `78/esp-wifi-connect`, `78/esp-ml307`, `iot_usbh_rndis`, `esp_hosted` |
| Peripherals | `led_strip`, `button`, `knob`, touch/PMIC drivers |
| Assets | `78/xiaozhi-fonts`, `esp_mmap_assets` |

See `main/idf_component.yml` for the full manifest.

## 2. Repository Layout

```text
xiaozhi-esp32/
├── main/
│   ├── main.cc                  # app_main: NVS init + Application start
│   ├── application.{h,cc}       # orchestration, main event loop, protocol lifecycle
│   ├── device_state*.{h,cc}     # device states and legal transitions
│   ├── audio/                   # audio service, engines, codecs, wake words, Opus
│   ├── protocols/               # Protocol abstraction + WebSocket / MQTT+UDP
│   ├── mcp_server.{h,cc}        # device-side MCP tools and dispatch
│   ├── display/                 # Display abstraction, LVGL, LCD/OLED, Emote
│   ├── led/                     # GPIO/single-LED/strip implementations
│   ├── notify/                  # server notification audio (HTTP + Ogg)
│   ├── assets/                  # built-in locales, fonts, sounds
│   ├── boards/
│   │   ├── common/              # Board base, network bases, shared peripherals
│   │   └── <vendor>/<board>/    # pins, init code, config.json
│   ├── assets.{h,cc}            # assets partition mapping/download/apply
│   ├── ota.{h,cc}               # version check, activation, firmware upgrade
│   ├── settings.{h,cc}          # NVS key/value wrapper
│   ├── system_info.{h,cc}       # chip/memory/task information
│   ├── CMakeLists.txt           # sources, board, locale, font, asset selection
│   └── Kconfig.projbuild        # board and feature switches
├── partitions/v1, v2/           # partition tables (with/without an assets partition)
├── scripts/                     # build.py, asset packing, CI selection, tests
├── docs/                        # topic-specific documentation
└── CMakeLists.txt               # project entry, PROJECT_VER
```

## 3. Layered Architecture

```mermaid
flowchart TB
    subgraph Entry[Entry layer]
        MAIN[main.cc / app_main]
    end

    subgraph Orchestration[Orchestration layer]
        APP[Application]
        SM[DeviceStateMachine]
        EV[FreeRTOS EventGroup + Schedule queue]
    end

    subgraph Domain[Domain services]
        AUDIO[AudioService / AudioEngine]
        PROTO[Protocol / Websocket / MqttProtocol]
        MCP[McpServer]
        DISP[Display / LVGL / LCD / OLED / Emote]
        LED[Led]
        NOTIFY[NotifyPlayer]
        OTA[Ota / Assets]
    end

    subgraph HAL[Hardware abstraction]
        BOARD[Board]
        NET[NetworkInterface / WifiBoard / Ml307Board / ...]
        CODEC[AudioCodec]
        PERIPH[Button / Backlight / Camera / PMIC / ...]
    end

    subgraph Platform[Platform]
        IDF[ESP-IDF / FreeRTOS / LVGL / ESP-SR / components]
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

Design rules:

- Core code depends only on the `Board` interface, never on a concrete board class or a board `config.h`.
- Display, LED, camera, battery, backlight, and similar capabilities are optional and degrade to `NoDisplay`, `NoLed`, or `nullptr`.
- Every runtime state change goes through `Application::SetDeviceState()` and `DeviceStateMachine`.
- Callbacks that may run outside the main task never mutate application state directly; they use `Application::Schedule()` or event bits.

## 4. Startup and Runtime Lifecycle

### 4.1 Startup sequence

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
    A->>A: register audio/state/network callbacks
    A->>A: McpServer.AddCommonTools()
    A->>B: SetNetworkEventCallback()
    A->>N: StartNetwork() (async)
    A->>M: Run() main event loop
    N-->>A: NetworkEvent::Connected
    A->>A: SetDeviceState(Activating)
    A->>O: spawn activation task
    O->>O: CheckAssetsVersion()
    O->>O: CheckNewVersion() (OTA/activation)
    O->>O: InitializeProtocol()
    O-->>A: MAIN_EVENT_ACTIVATION_DONE
    A->>A: SetDeviceState(Idle)
```

Key points:

1. `main.cc` only initializes NVS and calls `Application::Initialize()` and `Run()`; `Run()` never returns.
2. Networking starts asynchronously. `NetworkEventCallback` reports `NetworkEvent` values; the main task handles them and updates the UI.
3. The activation task (`ActivationTask`, low-priority background task) performs:
   - assets version check/download/apply;
   - OTA version check and device activation (activation code or challenge);
   - protocol selection and initialization (WebSocket or MQTT according to the OTA response).
4. On completion the device enters `Idle`, plays the success sound, and enables offline wake-word detection.

### 4.2 Main event loop

`Application::Run()` runs in the main task at priority 10 and waits on FreeRTOS event bits:

| Event bit | Meaning | Typical handling |
| --- | --- | --- |
| `MAIN_EVENT_SCHEDULE` | Cross-task callbacks pending | Drain `main_tasks_` |
| `MAIN_EVENT_SEND_AUDIO` | Opus packets ready | Pop from send queue and `protocol_->SendAudio()` |
| `MAIN_EVENT_WAKE_WORD_DETECTED` | Wake word detected | Open channel / start listening |
| `MAIN_EVENT_VAD_CHANGE` | VAD state changed | Update LED, etc. |
| `MAIN_EVENT_ERROR` | Protocol/network error | Return to idle and show alert |
| `MAIN_EVENT_ACTIVATION_DONE` | Activation finished | Enter idle, release OTA |
| `MAIN_EVENT_CLOCK_TICK` | 1-second periodic timer | Update status bar, print heap stats |
| `MAIN_EVENT_NETWORK_CONNECTED/DISCONNECTED` | Network change | Start activation / close session |
| `MAIN_EVENT_TOGGLE_CHAT` | Button toggles chat | Open/close audio channel |
| `MAIN_EVENT_START/STOP_LISTENING` | Start/stop listening | State transition |
| `MAIN_EVENT_STATE_CHANGED` | State-machine notification | Refresh UI/LED |
| `MAIN_EVENT_PLAYBACK_DRAINED` | Playback queues drained | Finish notification / defer listening |
| `MAIN_EVENT_STARTUP_HINT_TIMEOUT` | Startup hint timeout | Hide wake-word hint |

The main loop **must not block**. Slow work (HTTP, OTA, asset download, notification streaming) runs in dedicated tasks and returns via event bits or `Schedule()`.

### 4.3 Device state machine

States are defined in `main/device_state.h`:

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
FatalError → (cannot leave)
```

`DeviceStateMachine`:

- validates transitions (invalid transitions log a warning and return `false`);
- stores the current state atomically;
- notifies listeners via observer callbacks (`Application` turns this into `MAIN_EVENT_STATE_CHANGED`).

UI, LED, sounds, and audio-processing enable/disable are all handled centrally by `Application::HandleStateChangedEvent()` / `OnStateChanged()` based on the new state.

## 5. Main Modules

### 5.1 Application (orchestration)

Files: `main/application.{h,cc}`

Responsibilities:

- initialize display, audio, MCP, and network callbacks;
- own the main event loop and the cross-task queue `main_tasks_`;
- own `Protocol`, `Ota`, `AudioService`, `NotifyPlayer`, and `DeviceStateMachine`;
- handle network connect/disconnect, activation, wake word, buttons, VAD, and playback-drained events;
- provide `Alert()`, `DismissAlert()`, `PlaySound()`, `ToggleChatState()`, `StartListening()`, `StopListening()`, `Reboot()`, and `UpgradeFirmware()`;
- parse server JSON messages (`tts`, `stt`, `llm`, `mcp`, `notify`, `system`, `alert`, `custom`).

Threading rules:

- Other tasks must not call private state-mutating methods directly.
- Use `Schedule(std::function<void()>&&)` to post a closure to the main task.
- Or set an event bit and let `Run()` handle it.
- `Application` is a singleton (`GetInstance()`) with a private constructor/destructor.

### 5.2 Board (hardware abstraction)

Files: `main/boards/common/board.h`, `main/boards/common/board.cc`

`Board` is the single entry point for hardware:

```cpp
class Board {
public:
    static Board& GetInstance();                 // lazy create_board()
    virtual std::string GetBoardType() = 0;      // reported board type
    virtual AudioCodec* GetAudioCodec() = 0;
    virtual NetworkInterface* GetNetwork() = 0;
    virtual void StartNetwork() = 0;
    virtual void SetNetworkEventCallback(...);
    virtual Display* GetDisplay();               // defaults to NoDisplay
    virtual Led* GetLed();                       // defaults to NoLed
    virtual Backlight* GetBacklight();           // defaults to nullptr
    virtual Camera* GetCamera();                 // defaults to nullptr
    virtual bool GetBatteryLevel(...);           // defaults to false
    virtual std::string GetBoardJson() = 0;
    virtual std::string GetDeviceStatusJson() = 0;
    ...
};
```

- Exactly one `DECLARE_BOARD(ClassName)` per build exports `create_board()`. `Board::GetInstance()` creates the concrete board singleton on first use.
- A board initializes I2C/SPI/I2S, display, audio codec, buttons, backlight, battery monitor, camera, etc., and composes shared components.
- `Board::GetSystemInfoJson()` aggregates chip, flash, PSRAM, MAC, UUID, partition table, running OTA partition, display info, and board info for MCP `self.get_device_status`.
- The `Board` constructor generates and persists a UUID in the NVS namespace `board`. It is a software device identity; erasing NVS or reflashing the whole chip resets it.

Common network bases (`main/boards/common/`):

| Class | Description |
| --- | --- |
| `WifiBoard` | Wi-Fi connection, provisioning mode, connect timeout, DHCP hostname |
| `Ml307Board` | ML307 Cat.1 4G modem |
| `Nt26Board` | NT26 Cat.1 4G modem |
| `DualNetworkBoard` | Switches between Wi-Fi and ML307; persists the network type in NVS |
| `RndisBoard` | RNDIS-over-USB networking |
| `EthernetBoard` | Wired Ethernet (enabled by Kconfig) |

### 5.3 Audio

Files: `main/audio/`

The audio service is independent of the board and the chip-specific speech pipeline. It handles capture, playback, Opus encode/decode, wake words, VAD/AEC, and audio power management.

#### 5.3.1 Data flow

```mermaid
flowchart LR
    Mic[Microphone] --> Codec[AudioCodec]
    Codec --> Input[AudioInputTask]
    Input --> Engine[AudioEngine]
    Engine --> Wake[Wake-word event]
    Engine --> PCM[16 kHz mono PCM]
    PCM --> EncodeQ[audio_encode_queue_]
    EncodeQ --> OpusEnc[OpusCodecTask encode]
    OpusEnc --> SendQ[audio_send_queue_]
    SendQ --> App[Application / Protocol]

    App --> DecodeQ[audio_decode_queue_]
    DecodeQ --> OpusDec[OpusCodecTask decode]
    OpusDec --> PlayQ[audio_playback_queue_]
    PlayQ --> Output[AudioOutputTask]
    Output --> Codec2[AudioCodec]
    Codec2 --> Speaker[Speaker]
```

#### 5.3.2 Input engines

| Target | Engine | Wake word | Uplink processing |
| --- | --- | --- | --- |
| ESP32-S3 / P4 / S31 | `AfeAudioEngine` | WakeNet inside AFE, or MultiNet fed from AFE output | FD AEC + VAD when audio processing is enabled |
| ESP32 / C3 / C5 / C6 | `LiteAudioEngine` | Standalone WakeNet when configured | Raw mono PCM |

- `AfeAudioEngine` owns a single FD AFE instance. WakeNet and uplink voice processing share it, avoiding duplicate pipelines.
- Custom MultiNet wake words go through `CustomWakeWord`; MultiNet is not created on smaller targets.
- AFE uses `FD_LOW_COST` AEC with `AEC_NLP_LEVEL_VERYAGGR`. Noise suppression is intentionally disabled because the project does not ship an NSNet model.
- When wake-word audio upload is enabled, the most recent ~2 seconds of PCM are stored in a 64 KB PSRAM ring buffer (`WakeWordAudioCache`) and read one Opus frame at a time, avoiding per-chunk internal-SRAM allocations.

#### 5.3.3 Tasks and queues

| Task | Responsibility |
| --- | --- |
| `AudioInputTask` | Read codec input and feed the selected `AudioEngine` |
| `AudioOutputTask` | Write decoded PCM to the codec |
| `OpusCodecTask` | Encode uplink PCM to Opus; decode downlink Opus to PCM |
| AFE fetch task | Only S3/P4/S31; created by `AfeAudioEngine` |

- Queues use compile-time fixed capacity (`FixedQueue`) to avoid runtime deque-node allocation:
  - `audio_encode_queue_`: up to 2 encode tasks;
  - `audio_playback_queue_`: up to 2 playback tasks;
  - `audio_decode_queue_`: capacity based on 1200 ms / 60 ms;
  - `audio_send_queue_`: capacity based on 2400 ms / 60 ms;
  - `audio_testing_queue_`: 10 seconds of loopback test audio.
- Opus frame duration is `OPUS_FRAME_DURATION_MS` (60 ms by default). The encoder is configured for 16 kHz, mono, 16-bit, VBR, and DTX.
- Playback drain is reported through `on_playback_drained`. In auto mode this defers enabling listening so the device does not mistake its own playback for user speech.

#### 5.3.4 AEC modes

`AecMode`:

- `kAecOff`: disabled;
- `kAecOnDeviceSide`: device-side AEC (requires a clean output reference and acoustic isolation; enabled per board via Kconfig);
- `kAecOnServerSide`: server-side AEC (requires server support).

With server-side AEC, outgoing packets carry timestamps (`BinaryProtocol2.timestamp` or audio-packet metadata) so the server can align the reference signal.

#### 5.3.5 Audio codecs

`AudioCodec` abstracts I2S input/output, sample rates, channels, volume, gain, and enable state:

- `Es8311AudioCodec` (most common)
- `Es8374AudioCodec` / `Es8388AudioCodec` / `Es8389AudioCodec`
- `BoxAudioCodec` (ES7210 microphone array + codec combo)
- `NoAudioCodec` (direct I2S without an external codec)
- `DummyAudioCodec` (placeholder)

Boards return a static instance from `GetAudioCodec()`; core code never knows the concrete codec model.

### 5.4 Protocol

Files: `main/protocols/`

`Protocol` is a transport-neutral abstraction defined in `protocol.h`:

- lifecycle: `Start()`, `OpenAudioChannel()`, `CloseAudioChannel()`, `IsAudioChannelOpened()`;
- sending: `SendAudio()`, `SendText()`, `SendWakeWordDetected()`, `SendStartListening()`, `SendStopListening()`, `SendAbortSpeaking()`, `SendMcpMessage()`;
- callbacks: `OnIncomingAudio`, `OnIncomingJson`, `OnAudioChannelOpened/Closed`, `OnNetworkError`, `OnConnected/Disconnected`.

Two implementations:

| Implementation | Control channel | Audio channel | Characteristics |
| --- | --- | --- | --- |
| `WebsocketProtocol` | WebSocket | WebSocket binary frames | Simple, firewall-friendly; supports binary protocols v1/v2/v3 |
| `MqttProtocol` | MQTT | UDP (AES-CTR encrypted) | Low latency, suited to cellular; requires reachable UDP |

The OTA response selects the transport: MQTT if an `mqtt` section exists, otherwise WebSocket if a `websocket` section exists; if neither exists, MQTT is the default.

#### 5.4.1 Handshake and audio parameters

After connecting, the device sends `hello`:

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

The server replies with `hello`, carrying `session_id`, server sample rate, and frame duration. For MQTT, it also provides the UDP address, port, and AES key/nonce.

`features.aec` is set when server-side AEC is enabled; `features.mcp` reports device-side MCP support; `glyph_push` and `text_font` advertise the optional dynamic text-glyph extension.

#### 5.4.2 Server JSON messages

Dispatched by `type` in `Application::InitializeProtocol()`:

| type | Meaning |
| --- | --- |
| `tts` | TTS start/stop/sentence start (may carry dynamic glyphs) |
| `stt` | Speech-recognition text |
| `llm` | Emotion/expression |
| `mcp` | MCP request (JSON-RPC) |
| `notify` | Notification audio URL + subtitle timeline |
| `system` | System command (e.g. `reboot`) |
| `alert` | Alert popup (status/message/emotion) |
| `custom` | Custom message (requires `CONFIG_RECEIVE_CUSTOM_MESSAGE`) |

UI updates triggered by `tts` / `stt` / `llm` / `notify` are marshalled back to the main task via `Schedule()`. `mcp` requests are dispatched to `McpServer` directly in the protocol callback context.

### 5.5 MCP Server (device capabilities)

Files: `main/mcp_server.{h,cc}`

- `McpServer` is a singleton that owns a list of `McpTool` objects and implements JSON-RPC-style `initialize`, `tools/list`, and `tools/call`.
- Tools are registered with `AddTool(name, description, PropertyList, callback)`. `Property` supports bool/int/string, defaults, ranges, and maximum lengths.
- Return values may be `bool`, `int`, `std::string`, `cJSON*`, or `ImageContent*`; they are normalized into MCP `content` arrays.
- `user_only` tools carry `annotations.audience = ["user"]` and are invisible to the AI; only user-side clients see them.
- `AddCommonTools()` registers common tools at the front of the list to take advantage of prompt caching:
  - `self.get_device_status`
  - `self.audio_speaker.set_volume`
  - `self.screen.set_brightness` (when a backlight exists)
  - `self.screen.set_theme` (LVGL with an available theme)
  - `self.camera.take_photo` (when a camera exists)
- Boards may register custom tools (servos, GPIO, LED effects, etc.) during their own initialization. `PressToTalkMcpTool` is a reusable push-to-talk tool.
- The server sends `{"type":"mcp","payload":{...}}`; the device responds through `SendMcpMessage()`.

### 5.6 Display / UI

Files: `main/display/`

`Display` is the display abstraction:

- core capabilities: `SetStatus`, `ShowNotification`, `SetEmotion`, `SetChatMessage`, `SetTheme`, `UpdateStatusBar`, `SetPowerSaveMode`;
- optional capabilities (default no-ops): dynamic glyphs `AddTextGlyphs`, asset mounting `MountAssets`, screenshot `SnapshotToJpeg`, preview images, GUI-operation checks;
- `NoDisplay` for headless boards;
- `DisplayLockGuard` centralizes locking so LVGL is not accessed concurrently from multiple tasks.

Implementation hierarchy:

```text
Display
├── NoDisplay
└── LvglDisplay
    ├── LcdDisplay (SpiLcdDisplay / RgbLcdDisplay / MipiLcdDisplay)
    └── OledDisplay (128x32 / 128x64, monochrome)
└── emote::EmoteDisplay (emote/animation style with its own asset format)
```

- `LvglDisplay` manages the LVGL display device, status bar, notifications, battery, mute, themes, dynamic glyph cache, and screenshots.
- `LcdDisplay` builds the LCD UI layout (top/status/content/side/bottom bars), GIF emotions, chat subtitles, and preview images after panel initialization.
- `OledDisplay` targets small monochrome panels with separate 128x32 and 128x64 layouts.
- `EmoteDisplay` uses `esp_emote_expression` / `image_player` asset packs and supports animated dialogs and asset mounting; selected by `CONFIG_USE_EMOTE_MESSAGE_STYLE`.
- Fonts are managed by `LvglFont`, `LvglTheme`, and `DynamicGlyphCache`. Built-in fonts are selected per board in `main/CMakeLists.txt` (`font_noto_sans_basic_*`, `font_material_symbols_*`).
- The language is selected by `CONFIG_LANGUAGE_*`; runtime strings come from `main/assets/locales/<lang>/`. The generated `lang_config.h` is not edited manually.

### 5.7 LED

Files: `main/led/`

- `Led` exposes a single `OnStateChanged()` method, called by `Application` on state or VAD changes.
- `NoLed`: no-op for boards without LEDs.
- `GpioLed`: GPIO + LEDC dimming, with blink, breathe, and fade effects.
- `SingleLed`: single addressable RGB LED (`led_strip`), with color and blink support.
- `CircularStrip`: ring/strip LED effects: solid, single pixel, multi-color, blink, breathe, scroll, rainbow, and fade-out.
- LED preferences are often persisted in NVS namespaces (e.g. `led_strip`, `display`).

### 5.8 NotifyPlayer (server notifications)

Files: `main/notify/notify_player.{h,cc}`

- After a server `notify` message (`audio_url` + `subtitles`), `NotifyPlayer` runs in a dedicated task:
  1. opens an HTTP stream through `Board::GetNetwork()->CreateHttp()`;
  2. demuxes Opus packets with `OggDemuxer`;
  3. pushes packets into the `AudioService` decode queue;
  4. updates subtitles from `on_playback_progress`;
  5. reports completion when playback drains or HTTP finishes.
- The device enters `Notifying` while a notification is active; stop/failure/network loss returns it to `Idle`.
- A `playback_id` isolates notifications so stale worker callbacks cannot affect a newer notification.

### 5.9 OTA, Assets, Settings, SystemInfo

#### OTA (`main/ota.{h,cc}`)

- `CheckVersion()` posts device information (board type/name, UUID, MAC, version, partitions, etc.) to the OTA URL and parses:
  - `firmware`: new version, download URL, force flag;
  - `mqtt` / `websocket`: protocol configuration (stored in NVS);
  - `activation`: activation code/challenge;
  - server time.
- `Activate()` completes activation (activation code or challenge signature).
- `StartUpgrade()` / `Upgrade()` stream an HTTP firmware image into the OTA partition, reporting progress/speed, then reboot.
- `MarkCurrentVersionValid()` marks the running image valid to avoid rollback.

#### Assets (`main/assets.{h,cc}`)

- The assets partition (v2 partition table) stores wake-word models, fonts, themes, sounds, emoji packs, and locale data. The v1 table uses a fixed `model` partition instead.
- Two strategies:
  - `LvglStrategy`: parses a custom asset index, memory-maps the partition, and validates a checksum;
  - `EmoteStrategy`: supports the emote asset-pack format.
- `Download(url, callback)` streams assets into the partition; `Apply()` mounts and applies themes/models.
- The server can provide an `assets.download_url`; the device checks and updates assets during activation.
- Download/apply runs in the `Upgrading` state with a higher power-save level for performance.

#### Settings (`main/settings.{h,cc}`)

- Thin NVS wrapper with string/int/bool read/write, key deletion, and erase-all.
- Common namespaces: `board`, `wifi`, `mqtt`, `websocket`, `display`, `audio`, `aec`, `assets`, `led_strip`, `network`, etc.
- **NVS keys are a persistent API.** Changing keys or namespaces requires migration.

#### SystemInfo (`main/system_info.{h,cc}`)

- Flash size, minimum free heap, MAC address, chip model, User-Agent;
- heap stats, task list, CPU usage, PM locks;
- used by OTA reporting, MCP status queries, and debugging.

### 5.10 Build-time assets and localization

- `main/CMakeLists.txt`:
  - selects `BOARD_DIR` and sources;
  - selects built-in text/icon fonts and the default emoji collection;
  - selects the language `CONFIG_LANGUAGE_*`;
  - generates/packs default or custom assets and flashes them to the `assets` partition.
- Generated files (`main/assets/lang_config.h`, mmap headers, etc.) are **not edited manually**.
- Custom assets can be supplied via `CONFIG_FLASH_CUSTOM_ASSETS` + `CONFIG_CUSTOM_ASSETS_FILE` as a local file or URL.

## 6. Board and Build Configuration Chain

Board selection is a tightly coupled chain. Adding a board requires updating every relevant link:

```mermaid
flowchart LR
    A[main/boards/<vendor>/<board>/config.json] --> B[scripts/build.py]
    B --> C[main/Kconfig.projbuild<br/>CONFIG_BOARD_TYPE_*]
    C --> D[main/CMakeLists.txt<br/>BOARD_DIR / fonts / sources]
    D --> E[board sources + config.h]
    E --> F[DECLARE_BOARD]
```

Responsibilities:

1. **`config.json`** (per board/variant):
   - `manufacturer` (required for vendor subdirectories);
   - `type` (OTA-reported board type; compatibility-sensitive);
   - `target` (chip target);
   - `builds[]`: `name` (OTA-reported variant name), `sdkconfig_append`, optional `idf_version`/build options.
2. **`scripts/build.py`**:
   - traverses all `config.json` files and validates unique types/names/manufacturers;
   - resolves variants and generates/updates `sdkconfig` (`IDF_TARGET`, `CONFIG_BOARD_TYPE_*`, appended options);
   - invokes `idf.py build` / `merge-bin` / release packaging;
   - provides `--list-boards` and `--select-changed` for local and CI use.
3. **`main/Kconfig.projbuild`**:
   - `choice BOARD_TYPE` entries with `depends on IDF_TARGET_*`;
   - feature switches: AEC, audio processing, wake word, display style, network type, BluFi, camera, debug, etc.
4. **`main/CMakeLists.txt`**:
   - maps `CONFIG_BOARD_TYPE_*` to `BOARD_DIR`, fonts, emoji, and assets;
   - appends all `.cc/.c` under the board directory;
   - defines `BOARD_TYPE` / `BOARD_NAME` compile macros for OTA reporting.
5. **Board sources + `config.h`**:
   - pins, I2C/SPI/I2S configuration, display/audio/button/power initialization;
   - exports exactly one factory with `DECLARE_BOARD(ClassName)`.

Commands:

```sh
source /path/to/esp-idf/export.sh
python3 scripts/build.py --list-boards
python3 scripts/build.py <board-directory> --name <variant-name>
python3 -m unittest discover -s scripts/tests -v
```

> `build.py` rewrites the local `sdkconfig` and build state. Do not assume `build/` still represents a previous target.

## 7. Partitions and Assets

- `partitions/v1/`: no dedicated assets partition; a `model` partition holds speech models. Some variants have `assets_A`.
- `partitions/v2/`: adds an `assets` partition for network-updatable wake-word models, fonts, themes, sounds, and emoji packs; application partitions shrink accordingly.
- Partition tables cover 4M/8M/16M/32M flash. ESP32-C3 uses a smaller assets partition because of MMU mapping-page limits.
- The assets partition typically uses the `spiffs` subtype but is accessed at runtime via `esp_partition_mmap` with checksum validation. Downloads erase/write by sector.
- Migrating from v1 to v2 requires flashing the new partition table and re-downloading/reflashing assets.

## 8. Concurrency, Memory, and Real-Time Behavior

### 8.1 Tasks and execution contexts

| Context | Runs |
| --- | --- |
| main task | `Application::Initialize()`, `Run()` main loop, scheduled tasks |
| `audio_input` | codec reads + `AudioEngine::Feed` |
| `audio_output` | decoded PCM to codec |
| `opus_codec` | Opus encode/decode |
| AFE fetch (S3/P4/S31) | AFE processing, wake-word/VAD output |
| `activation` | asset check, OTA, protocol initialization |
| `notify_http` | notification HTTP streaming + Ogg demuxing |
| LED timer/task | blink, breathe, fade |
| Network/event callbacks | Wi-Fi/4G/protocol callbacks; usually only set event bits or call `Schedule()` |

### 8.2 Concurrency rules

- Callbacks may not run on the main task: **never mutate application state or UI directly**.
- Use `Application::Schedule()` or `xEventGroupSetBits()` to return to the main task.
- Avoid blocking, unbounded queues, and repeated large allocations on audio paths.
- Queue capacities are fixed at compile time; Opus encoding writes directly into packet payloads to reduce temporary buffers.
- LVGL access must go through `DisplayLockGuard`.
- Respect `cJSON` ownership: parsed objects belong to the caller; pointer transfers must have a clear lifetime.

### 8.3 Memory

- Small targets (ESP32/C3/C5/C6) use `LiteAudioEngine` and do not create AFE/MultiNet.
- S3/P4/S31 can use PSRAM for LVGL buffers, the wake-word ring buffer, images, and emote assets.
- Assets are memory-mapped and read on demand instead of copying the whole pack into RAM.
- `SystemInfo::PrintHeapStats()` periodically reports heap usage.

## 9. Extension Points

### 9.1 Adding a board

Follow `docs/custom-board.md`:

1. Create `config.h`, `config.json`, board `.cc`, and `README.md` under `main/boards/<vendor>/<board>/`.
2. Add `CONFIG_BOARD_TYPE_*` with the correct `IDF_TARGET` dependency in `main/Kconfig.projbuild`.
3. Add an `elseif(CONFIG_BOARD_TYPE_*)` branch in `main/CMakeLists.txt` that sets `BOARD_DIR`, fonts, and emoji.
4. Derive the board class from an appropriate network base (`WifiBoard`/`Ml307Board`/`DualNetworkBoard`/...) and implement `GetAudioCodec()`, `GetDisplay()`, etc.
5. Ensure **exactly one** `DECLARE_BOARD`.
6. Build with `build.py` and smoke-test the hardware.

Never change an existing board's pins to support different hardware. Add a uniquely named board or release variant instead; board identity affects OTA compatibility.

### 9.2 Adding an audio codec

- Derive from `AudioCodec`, implement `Read()` / `Write()` and initialization.
- Add the implementation to `SOURCES` in `main/CMakeLists.txt`.
- Return an instance from the board's `GetAudioCodec()`.
- Validate sample rate, channels, gain, PA enable, and AEC reference.

### 9.3 Adding a display

- Derive from `Display` or `LvglDisplay`.
- Implement `Lock/Unlock`, `SetupUI`, status/emotion/chat-message handling.
- When using LVGL, account for PSRAM buffers, the refresh task, themes, and fonts.
- Use `NoDisplay` for headless boards.

### 9.4 Adding a protocol

- Derive from `Protocol`, implement lifecycle, send, and callback behavior.
- Reuse shared semantics such as `AudioStreamPacket`, `ListeningMode`, and `AbortReason`.
- When changing shared message semantics, verify both WebSocket and MQTT/UDP.
- Select the implementation from `Application::InitializeProtocol()` based on the OTA configuration.

### 9.5 Adding an MCP tool

- Call `McpServer::GetInstance().AddTool(...)` during board initialization or in `AddCommonTools()`.
- Declare parameter types, ranges, defaults, and maximum lengths with `Property`.
- Keep callbacks fast; long operations (camera, network) need attention to task priority and timeouts.
- Use `AddUserOnlyTool` for user-only tools that should not be exposed to the AI.

## 10. Build and Validation

### 10.1 Build matrix

- CI: `.github/workflows/build.yml`, using the `espressif/idf:release-v6.1` container.
- `scripts/ci/representative-variants.json` defines representative variants.
- `build.py --select-changed` selects affected boards/variants from changed files.
- Each variant produces `build/merged-binary.bin` and uploads it as an artifact.

### 10.2 Validation guidance

| Change type | Recommended validation |
| --- | --- |
| Board-only | Build affected variants and smoke-test changed hardware |
| Core/common-board/audio/protocol/display/dependency/Kconfig/CMake | Run host tests and build representative chip/network paths |
| Shared protocol semantics | Verify both WebSocket and MQTT/UDP |
| Audio | Capture, playback, wake/VAD, interruption, reconnect, applicable AEC modes |
| UI/assets | No-display/OLED/LVGL paths and partition size |
| Release | Check `releases/`, OTA compatibility, and board identity |

> A successful build is not hardware validation. Audio, display, network, and power changes must be tested on the target board.

## 11. Key Constraints (from AGENTS.md)

- Preserve unrelated worktree changes and keep patches focused.
- A build must export exactly one `DECLARE_BOARD(...)`.
- Never alter an existing board's pins to support different hardware; add a uniquely named board or variant.
- Core code depends on `Board` interfaces, never a concrete board class or a board `config.h`.
- Treat camera, backlight, display, LED, battery, and similar capabilities as optional.
- Change runtime state through `SetDeviceState()` and the state machine.
- Callbacks may run outside the main task; schedule application mutations with `Schedule()` or event bits.
- Do not block the main event loop or audio tasks; avoid unbounded queues and repeated large allocations in audio paths.
- Keep shared message semantics in `Protocol`; verify both transports when changing its contract.
- Validate network input and preserve `cJSON` ownership. NVS keys are persistent API and require migration when changed.
- Guard target-specific features with Kconfig/component rules. Do not assume every target has PSRAM or S3/P4 resources.
- Do not manually edit generated/vendor output: `build/`, `releases/`, `managed_components/`, `components/`, `sdkconfig*`, `main/assets/lang_config.h`, or generated mmap headers.
- Format only touched C/C++ files with the repository `.clang-format`.

## 12. Key File Index

| Concern | Files |
| --- | --- |
| Startup | `main/main.cc` |
| Orchestration / event loop | `main/application.{h,cc}` |
| State machine | `main/device_state*.{h,cc}` |
| Board abstraction | `main/boards/common/board.h` |
| Network bases | `main/boards/common/{wifi,ml307,nt26,dual_network,rndis,ethernet}_board.*` |
| Audio service | `main/audio/audio_service.{h,cc}` |
| Audio engines | `main/audio/engines/*`, `main/audio/wake_words/*` |
| Audio codecs | `main/audio/codecs/*` |
| Protocol abstraction | `main/protocols/protocol.h` |
| WebSocket | `main/protocols/websocket_protocol.*` |
| MQTT + UDP | `main/protocols/mqtt_protocol.*` |
| MCP | `main/mcp_server.{h,cc}` |
| Display abstraction | `main/display/display.h` |
| LCD/OLED/LVGL | `main/display/lcd_display.*`, `oled_display.*`, `lvgl_display/*` |
| Emote | `main/display/emote_display.*` |
| LED | `main/led/*` |
| Notification playback | `main/notify/notify_player.*` |
| OTA | `main/ota.{h,cc}` |
| Assets | `main/assets.{h,cc}`, `main/assets/` |
| Settings / NVS | `main/settings.{h,cc}` |
| System info | `main/system_info.{h,cc}` |
| Build entry | `scripts/build.py`, `main/CMakeLists.txt`, `main/Kconfig.projbuild` |
| Partitions | `partitions/v1/`, `partitions/v2/` |
| Topic docs | `docs/websocket.md`, `docs/mqtt-udp.md`, `docs/mcp-protocol.md`, `docs/custom-board.md`, `main/audio/README.md` |

---

For deeper work on a subsystem, start from its dedicated document and headers: protocols in `docs/websocket.md` / `docs/mqtt-udp.md`, audio in `main/audio/README.md`, and boards in `docs/custom-board.md`.
