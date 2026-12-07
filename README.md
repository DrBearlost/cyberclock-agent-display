# Cyber Clock → Agent Status Display

把一台"厂商跑路"的淘宝行情时钟，改造成桌边的 **DeepSeek Harness / AI Agent 状态屏**：满宽大号时钟 + 右侧一列呼吸像素点，用颜色告诉你"有任务在跑 / 在等你拍板 / 干完了"。

> A discontinued Taobao "crypto ticker clock" rescued and repurposed as a desk status display for an AI coding agent. ESP8266 + 8×32 WS2812B, plain HTTP API, pluggable host bridge.

![显示效果](docs/preview.png)

---

## 一、这台表是怎么来的（以及它为什么会变成一块砖）

2022 年 5 月，我在淘宝花 399 元买了一台叫 **"Cyber clock 元宇宙最酷的 clock 随时看行情 交易快人一步"** 的桌面摆件，店铺名 **RouterA 智能生活**。

它的卖点很朴素：桌上一块小屏，滚动显示比特币价格，"交易快人一步"。

后来发生的事情：

1. **店铺关了**，售后入口变成摆设。
2. 屏幕上的数字**永远停在 `Host`**。
3. 想找说明书——网上根本没有。这类白牌产品从来没有电子版手册。

拆开一看，谜底揭开了：

| 拆开看到的 | 实际是什么 |
|---|---|
| 蓝色小板，丝印 `ESP8266MOD` / `Wi-Fi` | **Wemos D1 mini**（ESP8266EX，4MB Flash） |
| 载板丝印 `LED MATRIX 2.1` + `DFPLAYER MINI` + `BME280` | **AWTRIX 2.x 兼容载板**（开源像素钟的万能底板） |
| 屏幕背面印 `LED MATRIX 8.32 PXBOOM.COM` | **8×32 = 256 颗 WS2812B** 全彩灯板 |
| 配网页显示 `AWTRIX Controller v0.43` | 原厂刷的就是开源项目 **AWTRIX 2.0** |

也就是说：**卖家不是厂商，是把开源项目 AWTRIX 的硬件拼起来，刷了一套自己写的极简固件，套个亚克力壳卖 399。**

而 AWTRIX 2.0 的架构是"哑屏 + 主机"：

```
ESP8266（只负责点灯）  ←──MQTT/二进制帧──  Host（跑在服务器上，负责所有渲染）
```

卖家把 Host 架在 `b.ihave.money:7001`。**域名没了，服务器没了，这块表就成了一块只会显示 `Host` 的砖。**

屏幕没坏、主控没坏、WiFi 也没坏——它只是**没人给它发画面了**。

---

## 二、于是我把它改成了什么

既然硬件是开源的、协议是公开的，那就自己当"Host"。不过我没有去仿 AWTRIX 的二进制帧协议，而是**直接重写了固件**，让它变成一个说 HTTP 的小显示器：

```
┌──────────────────────────────┐
│ DSH 会话日志（所有会话）      │
│   turn/start · tool/call      │
│   turn/end · user/message     │
└──────────────┬───────────────┘
               │  watch_sessions.py（1.5s 轮询，多会话）
               ▼
┌──────────────────────────────┐
│ statusd.py  127.0.0.1:7878    │  状态机：颜色 / 节奏 / 槽位 / 熄灭
└──────────────┬───────────────┘
               │  GET /dot?color=..&speed=..&idx=..
               ▼
┌──────────────────────────────┐
│ ESP8266  192.168.x.x          │  8×32 WS2812B
│ 满宽时钟 + 右侧一列状态点      │
└──────────────────────────────┘
```

屏幕上只有两样东西，但信息量够用：

| 你看到的 | 意思 |
|---|---|
| `20:31` 满宽大字 | 没事发生，就是块钟 |
| 第 1 行 **红点呼吸** | 有任务在跑：**`turn/start` 到 `turn/end` 之间**（等同边栏的"进行中"），另外未收尾的后台任务也算 |
| 某行 **橙点硬闪**（0.2s 亮/灭） | 那个会话**在等你**：等你选、等你答、等你批准（你答完立刻复位） |
| 某行 **绿点缓慢呼吸** | 那个会话这一轮**做完了**：`turn/end` 到达即转绿（和边栏未读标记一样及时），保持 5 分钟 |
| 点熄灭 | **你正打开着那个会话**（读窗口标题判断）／你在这个会话里回话了／安静超过 5 分钟 |

> 判定顺序（从硬到软）：
> 1. **挂着提问** → 橙点
> 2. **有未收尾的 job / 未返回的 tool call** → 红点（最可靠的"真在跑"信号）
> 3. `turn/end` 之后 20 秒内又出现动作 → 继续红
> 4. `turn/end` 之后安静满 20 秒 → 绿点（保持 5 分钟）
> 5. 其它 → 熄灭
>
> 为什么不能只看 `turn/end`：这套 DSH **每次工具调用收尾都会发一次 `turn/end`**，
> 而 agent 在两次工具之间会停下来思考十几秒。只看 `turn/end` 就会在工作期间反复闪绿，
> 看起来像"任务结束了"，其实是"模型在想下一步"。

**补位规则**：槽位永远从第 1 行开始连续分配。上面那颗熄灭后，下面的自动往上顶，不留空档。
每轮还会拿设备的 `/status` 点阵做一次对账：多出来的点熄掉、该亮没亮的重推，所以设备重启或丢包也能自愈。

**多个会话 = 多颗点**，按会话在 DSH 边栏里的顺序从上往下排，最多 8 个。边栏第几个，屏上就第几行——抬眼一扫就知道是哪个窗口在等你。

---

## 三、你需要准备什么

| 东西 | 说明 |
|---|---|
| **同款或类似的机器** | AWTRIX 2 系硬件：`D1 mini` + `8×32 WS2812B` + 载板。闲鱼上还能淘到同款（搜`行情时钟`/`币价时钟`/`AWTRIX`） |
| **一根能传数据的 Micro USB 线** | ⚠️ **这是最容易踩的坑**。一拖三线、充电宝短线绝大多数只有电源线芯，插上去设备能亮灯但电脑完全不认。必须找**能连电脑传文件**的那根（手机原装线、硬盘线、相机线都行） |
| USB 转串口驱动 | D1 mini 多半是 **CH340**。macOS 11+ 需要 DriverKit 版：<https://www.wch-ic.com/downloads/CH34XSER_MAC_ZIP.html>（装完要在「系统设置 → 通用 → 登录项与扩展」里允许，再重启） |
| 一台常开的电脑 | 跑中继服务（Mac / Linux / 树莓派都行，本文以 macOS 为例） |
| 螺丝刀 / 拆机片 | 只需要打开后盖，不用拆板子 |

> **没有同款硬件？** 任何 ESP8266/ESP32 + WS2812B 8×32 灯板都能用，改一下 `firmware/src/main.cpp` 里的引脚和布局参数即可（见第六节）。

---

## 四、快速开始

### 1. 拆机，确认型号

打开后盖，看主控丝印：

- `ESP8266MOD` / `ESP-12F` → 本文固件直接可用
- `ESP32-*` → 需要把 `platformio.ini` 的 `platform` 换成 `espressif32`、`board` 换成对应板子

顺手看一眼灯板背面：`LED MATRIX 8.32` 就是 8 行 × 32 列。

### 2. 插线，确认电脑能认到

```bash
# macOS：确认 USB 总线上出现 CH340（VID 0x1A86 / PID 0x7523）
system_profiler SPUSBHostDataType | grep -A6 -i "CH34\|Serial"

# 出现 /dev/cu.usbserial-* 或 /dev/cu.wchusbserial* 就说明通了
ls /dev/cu.*
```

> macOS 26 上 `system_profiler SPUSBDataType` 已失效，要用 `SPUSBHostDataType`。
> 认到设备但没出现串口 → 装驱动；连 USB 设备都不出现 → **换线**，不要怀疑软件。

### 3. 刷固件

```bash
pip install platformio esptool
cd firmware
pio run                       # 编译
cd ..
./tools/flash-serial.sh       # 自动找串口 → esptool 写 0x0 → 校验
```

`flash-serial.sh` 会打印 `Hash of data verified.`，看到这行就成了。

> 也可以走 OTA（`tools/flash-clock.sh`），但**不推荐**：这类设备的 HTTP 上传口单连接、丢包严重，
> 本项目实测 8 次握手只成功 1 次，而且写坏后只能靠串口救回来。

### 4. 首次配网

刷完第一次启动，如果它进不了你家 WiFi，会自己开一个热点：

```
SSID: CyberClock-Setup      （无密码）
网址: http://192.168.4.1    （手机连上热点后打开）
```

在页面里填 **2.4GHz** 的 WiFi 名和密码（**5GHz 连不上**），保存后自动重启入网。

网页里还能改：数据引脚、亮度、走线方式、色序、城市代码（留着以后加天气用）。

### 5. 装中继服务（电脑侧）

```bash
cd host
python3 statusd.py --daemon        # 状态中继，监听 127.0.0.1:7878
python3 watch_sessions.py --daemon # 会话监听（所有会话）
```

macOS 想开机自启，用 `host/run.sh` + 一个 LaunchAgent（见 `host/com.mike.agent-clock.plist`，把路径改成你自己的）。

> ⚠️ **launchd 的坑**：它没有权限读 `~/Documents`，脚本要放到 `~/.dsh/` 之类不受 TCC 保护的位置，
> 否则报 `Operation not permitted`。

改配置：设备地址通过环境变量给中继，**推荐直接用 mDNS 主机名**（固件会把
`cyberclock.local` 注册出去，IP 变了也不用改）：

```bash
CLOCK_HOST=cyberclock.local CLOCK_FALLBACK=192.168.1.98 python3 statusd.py --daemon
```

也可以写进 `~/.dsh/agent-clock/env`（`run.sh` 会自动 source，并把里面所有变量导出给两个服务）：

```bash
# ~/.dsh/agent-clock/env
CLOCK_HOST=cyberclock.local        # 优先：mDNS 名，IP 变了也不用改
CLOCK_FALLBACK=192.168.1.72        # 兜底：可以写多个，逗号分隔
MCODE_SLOTS=4,5,6,7               # MCode 会话用的槽位（第 5–8 颗）
MCODE_SLOTS_STRICT=1              # 这几颗点只归会话分配：旧版本插件发来的
                                   # "带槽位、不带会话"事件不再占点（不留幽灵点）
```

设备 DHCP 换了地址时，先改这里的 `CLOCK_FALLBACK`；`CLOCK_HOST` 的 mDNS 解析不到时，
中继会依次退到 fallback 上，都不通就自己扫本机 LAN 找设备（认领 `/status` 里带 `dots` 的那台），找到后缓存下来。

> **架构（设备只有 statusd 碰）**
>
> `statusd` 是**唯一直接访问设备**的进程，职责有三块：
>
> 1. **中继** —— 把事件映射成状态点。事件接口**只记期望状态、立即返回**，
>    点灯交给对账线程：设备忙或掉线时不会把发送方拖到超时，事件也就不会丢；
> 2. **自愈对账** —— 每 2 秒读一次设备实际点阵，和"应该亮的"逐槽比对，不一致就补推。
>    设备重启、WiFi 抖动、某次推送失败，都能自己恢复，不用等下一次事件；
> 3. **找设备** —— 连不上就扫本机 LAN，并把找到的地址缓存住；
> 4. **状态落盘** —— "应该亮什么"写在 `~/.dsh/agent-clock/state.json`，
>    中继自己重启（launchd 拉起、系统更新、崩溃）后能接着上一轮继续亮，不会因为重启而灭灯；
> 5. **崩溃自恢复** —— launchd 的 KeepAlive 只管 `run.sh` 本身，
>    `run.sh` 每 5 秒检查一次 statusd / watcher，掉了就重新拉起来；
> 6. **槽位统一分配** —— MCode 的会话状态由中继分配槽位（默认第 5–8 颗），
>    一个会话一颗点、位置粘住不乱跳；中继还会直接读插件写的会话表兜底，
>    MCode 的 Hook 派发偶尔失败时，灯也不会少一颗。
>
> `watch_sessions.py`（DSH 侧）和 `mcode/` 插件（MCode 侧）都只跟 `statusd` 说话，不再自己连设备。
> 这顺带解决了一个老毛病：ESP8266 的 HTTP 服务是单连接的，watcher 每秒轮询 + 中继推送同时抢它，
> 会出现 `Connection refused` 把灯搞灭；现在只有中继一个客户端。

**想确认这套东西还活着？跑一下自检（不碰真灯）**

```bash
python3 host/selftest_statusd.py
```

它拉起一个假设备 + 一个临时中继（都在 127.0.0.1 的临时端口上），把整条链路跑一遍：
事件立即返回 → 2 秒内点亮 → **设备"重启"后自动补亮** → idle 熄灭 → 过期事件不亮 →
无 session 的事件不受 TTL 影响 → 期望状态确实落盘。全绿才算通过。

### 6.（可选）接 DSH 的审批事件

`plugin/` 是一个 DeepSeek Harness 插件包，把**审批 / 提问**事件也推给中继：

```bash
# 在 DSH 里安装（插件管理 → Add plugin → 指向 plugin/ 目录）
```

它分两半：

- `index.js`（Host 半体）：能加载，但**订阅不到**审批/提问事件
- `client.js`（Client 半体）：按 UI 自己的方式 `ctx.remote.$on(...)` 订阅，**需要页面重载**才注册

**已知限制**：DSH 的审批是浏览器侧的内存事件，不进会话日志；而且默认策略 `never`
（全自动批准）时压根不会弹审批。要真正看到"等你点允许"，需要：

1. 把插件装好并**重载 App**（桌面版 webview 里 ⌘R 常被禁用，退出再开最稳）
2. 把权限策略从 `never` 改成 `ask`

**提问**（`ask_user_question`）不需要插件——它在会话日志里，`watch_sessions.py` 直接能抓到。

### 审批这条路目前没走通（如实记录）

为了让"等你点允许"也能点亮屏幕，尝试过下面这些，**都没成功**，写在这里省得后来人重复实验：

| 尝试 | 结果 |
|---|---|
| Host 插件 `ctx.on('approval/request', …)` | 不触发（事件不走根上下文） |
| Host 插件 `ctx.inject(['remote']).remote.$on(…)` | 不触发 |
| 从会话日志读 | 日志里只有 `approval/policy` 配置项，没有逐次请求 |
| Client 插件 `ctx.remote.$on(…)`（照 UI 自己的写法） | **client 半体根本没被加载**，屏幕只有 Host 半体的标记 |
| 给 `dsh.client` 加 `immediately: true` | 无效 |
| 修掉不存在的注入包（`@deepseek-ai/dsh-client-runtime` 实际不存在） | 无效 |
| 去掉 `export const inject=[...]` 改为软获取（避免"等待服务"不激活） | 无效 |

**结论**：在这套 DSH 的桌面版里，第三方 bundle 的 client 半体没被组合进 `window.__DSH_BOOT__` 图（对照 `matrix-theme` 的声明方式完全一致，仍然不加载）。看 `dsh-client-modules` 的源码，组合是按 Loader entry 增量协调的，可能还有未文档化的前提（例如必须经 `pnpm run build` 产出、或只在某个内部白名单里）。

**所以现状**：审批这一格留空。`approval` 的显示分支（橙点硬闪）已经实现并验证过——用 `curl` 推一条 `{"kind":"approval"}` 就能看到效果，只差"真实事件接入"这一环。

> 顺带发现：`dsh-plugin-notify-sound` 也注入了同一个不存在的包 `@deepseek-ai/dsh-client-runtime`，
> 它的客户端半体大概同样从未生效。

### 7. 接入 MCode（MiniMax Code）

`mcode/` 是 **MiniMax Code** 的本地插件，把同一套状态机搬到了 MCode 上：

```bash
cp -R mcode ~/.minimax/plugins/desk-status-light-bridge   # 目录名 = 插件名
```

MCode 会自动扫描并默认启用。DSH 侧靠订阅运行时事件，MCode 没有事件总线，所以这里用 **Hook 事件**
把状态机重建了一遍：

| 灯 | MCode Hook | 含义 |
| --- | --- | --- |
| 红（呼吸） | `UserPromptSubmit` / `PreToolUse` / `PostToolUse` / `SubagentStart` / `SubagentStop` | 会话在跑任务 |
| 橙（硬闪） | `PermissionRequest` / `PreToolUse`（`tool_name=ask_user`） | 需要你介入 |
| 绿（常亮） | `Stop` | 任务结束，等你查看 |
| 熄灭 | `SessionStart(source=resume)` / `SessionEnd` | 已查看或会话结束 |

> 槽位由中继统一分配（插件只上报"这个会话什么状态"）：一个会话一颗点、位置粘住不乱跳。
> 中继还会直接读插件写的会话表兜底 —— MCode 的 Hook 派发偶尔失败时，灯也不会少一颗。

**两边怎么共存**：设备一共 8 颗点，这块屏上的 8 颗点被切成两半——DSH 用 0–3，MCode 用 4–7。
`host/watch_sessions.py` 里新增了 `RESERVED_SLOTS`（默认 `4,5,6,7`）：DSH 最多用 4 颗点，
对账和启动清理都跳过预留槽位，否则 MCode 的点会被 watcher 当成"多出来的亮点"清掉。

MCode 侧每个会话占一颗点，点不够时按 **橙 > 绿 > 红** 保留最需要你注意的会话。
细节见 [`mcode/README.md`](mcode/README.md)。

---

## 五、API（给想自己接的人）

固件自带一个小 HTTP 服务，任何语言都能驱动：

| 接口 | 作用 |
|---|---|
| `GET /dot?color=RRGGBB&speed=8&blink=1&idx=0&dur=0` | 点亮第 idx 行状态点（idx 0=最上），`speed` 是呼吸周期(×100ms)，`blink=1` 硬闪，`dur=0` 常驻 |
| `GET /ack?idx=0` | 熄灭某个点；不带 idx 清全部 |
| `GET /say?text=HELLO&color=00C8FF&dur=5` | 临时显示一行文字（>32px 自动滚动） |
| `GET /clear` | 回默认时钟画面 |
| `GET /status` | 状态 JSON（IP / 模式 / 点状态 / WiFi / 内存） |
| `GET /test?p=N` | 校准图案（1=顶行 2=左列 3=四角 4=文字 7=对角线） |
| `GET/POST /save` | 改配置：`pin / bri / zig / flip / ord / map / clk / coin` |
| `POST /update` | 固件上传（免密 OTA） |

手动玩一下：

```bash
export CLOCK=192.168.1.98
curl "http://$CLOCK/dot?color=00FF60&speed=26&idx=0"   # 绿点，慢慢呼吸
curl "http://$CLOCK/dot?color=FF8000&speed=4&blink=1&idx=1"  # 橙点，硬闪
curl "http://$CLOCK/say?text=COFFEE&color=FF8800&dur=5"
curl "http://$CLOCK/ack"                              # 全灭
```

---

## 六、硬件/协议细节（重要，别改错）

这块面板的参数是**试出来的**，记录在此，改固件时不要动：

```
数据引脚  D2 = GPIO4
布局      逐列（每 8 颗一列）：idx = x*8 + y
走线      蛇形（奇数列 y 反向）
色序      GRB
尺寸      32 列 × 8 行 = 256 颗 WS2812B
```

判断方法（`/test` 校准图案）：

- 整列竖条 / 文字转 90° → 布局或走线错了
- 红绿互换 / 出现洋红 → 色序错了
- 一切正常时，`/test?p=7`（对角线）会显示**整齐的阶梯**，每 8 列循环一次

---

## 七、踩坑清单（照这个顺序排查能省一晚上）

| 现象 | 原因 | 解决 |
|---|---|---|
| 插 USB 电脑毫无反应，板上灯亮着 | **一拖三线只有电源线芯** | 换真数据线，别怀疑驱动 |
| 出现串口但 `esptool` 连不上 | 驱动装的是 kext 老版本（macOS 11+ 已不支持） | 装 WCH 的 **DriverKit** 版驱动 |
| 刷完掉 WiFi / 开热点不认密码 | 配置结构体写在了 EEPROM 偏移 0，覆盖了 WiFiManager 的凭据 | 配置存到**偏移 1024**，改结构就换 `CFG_MAGIC` |
| OTA 传到一半卡住，屏幕停在 `FLASHING` | 单连接 + 丢包，传输中断 | 断电重启，改用 **USB 串口**刷 |
| 文字糊成一团 | 用渐变衰减做拖尾 | 滚动必须**整帧清屏** |
| 屏上只有一颗亮点 / 全黑 | 数据脚不对 | 网页里把引脚从 `D2` 换 `D4` 试 |
| 字形被斜切成阶梯 / 红绿互换 | 配置被重置（改结构升 `CFG_MAGIC` 后默认值不对） | 出厂默认必须是 `zig=1 / ord=0(GRB) / map=1`；本项目已修正默认值 |
| launchd 拉不起来服务 | 没有 `~/Documents` 的 TCC 权限 | 脚本移到 `~/.dsh/` 下 |
| 明明在干活，屏上却不亮红点 | 推送失败（中继没起好/设备丢包）也被记成"已推送"，之后不再重试 | 已在代码里修：成功才记状态，并每 30 秒重推一次 |
| 工作时间长却显示绿点 | 这个 DSH 每个工具调用后都发 `turn/end` | 状态按活跃度判定 + `turn/end` 后 6 秒观察期 |
| **任务早结束了，红点还一直亮** | 某些会话最后一条是 `job/*` 之类、没有 `turn/end` 收尾，`act > end` 判定没有时间上限 | 加 150 秒上限：超过就转绿，再超过 5 分钟熄灭 |
| **明明在跑却显示绿点** | 曾以为每个工具后都有 `turn/end`，加了观察期 | 实测 `turn/end` 每轮一次；现在用"turn 是否进行中"判定，与边栏一致 |
| **橙点一直闪，答完也不消失** | 在界面里点选答案后，答案走 `agent/inbox/spliced`（不是 `tool/result`），未解除提问态 | 把 `agent/inbox/spliced` 也当作"已回答"信号 |
| 熄灭失败后点仍亮着 | `/ack` 超时但本地记成"已熄灭"，不再重试 | 熄灭也重试 3 次，只有确认成功才更新记录 |
| **灯突然全灭，中继日志一片 `dot FAILED`** | 设备 DHCP 换了地址（`192.168.1.98` → `192.168.1.72`），中继还拿着老地址 | `~/.dsh/agent-clock/env` 里改 `CLOCK_FALLBACK`；`cyberclock.local` 也要能解析（`python3 -c "import socket;print(socket.gethostbyname('cyberclock.local'))"`） |
| 改了 `env` 里的地址却不生效 | `run.sh` 只 `export` 了 `CLOCK_HOST`，`CLOCK_FALLBACK` 没进子进程 | `run.sh` 用 `set -a` 把 env 里的变量全部导出 |
| 换了个 WiFi 后连不上灯 | 电脑不在灯所在的网段（灯只连 `DrBearlost`），且 FlClash 的 TUN 会把 `192.168.x` 吞进隧道 | 切回 `DrBearlost`；代理里给 `192.168.0.0/16` 加直连/排除路由 |
| 设备改了 IP，watcher 也不认新地址 | watcher 只用 `CLOCK_HOST`，没有 fallback | 现在只有 statusd 碰设备：它按 `CLOCK_HOST` → `CLOCK_FALLBACK` → 扫 LAN 依次尝试并缓存 |
| **灯突然全灭，之后自己也不亮** | 设备重启 / WiFi 抖动后没人补推（纯事件驱动，只在有事件时点灯） | 中继每 2 秒跟设备对账，不一致就补推；MCode 侧同样受益 |
| **偶尔 `Connection refused`，灯随机灭** | ESP8266 的 HTTP 服务是单连接的，watcher 轮询和中继推送同时抢它 | 只留 statusd 一个客户端；watcher 和插件都走中继 |
| **watcher 报 `event 失败 … timed out`，状态点不更新** | 中继收到事件后同步等设备推送，设备忙时请求超时，事件直接丢了 | 中继改成"事件只记期望状态、点灯交给对账线程"，事件接口立即返回 |
| **重启中继后灯全灭** | 期望状态只在内存里，重启后对账把现有点当成"多余的"清掉 | 期望状态落盘到 `~/.dsh/agent-clock/state.json`，启动时恢复 |
| `slot=0` 的事件把 8 颗点全清了 | 用真值判断，把 0 当成"没传槽位" | 改成按槽位精确删除（`_desired.pop(slot, None)`），statusd v2 已修 |

---

## 八、目录结构

```
.
├── firmware/                 ESP8266 固件（PlatformIO）
│   ├── platformio.ini
│   └── src/main.cpp          时钟 + 状态点 + HTTP API + 配网
├── host/                     电脑侧服务
│   ├── statusd.py            状态中继（127.0.0.1:7878，唯一直接碰设备的进程：
│   │                         中继 + 自愈对账 + 自动找设备 + 状态落盘）
│   ├── watch_sessions.py     多会话监听 → 槽位
│   ├── selftest_statusd.py   回归自检（假设备，不碰真灯）
│   ├── run.sh                一起拉起 + 守护（掉了自动重拉）
│   └── com.mike.agent-clock.plist   LaunchAgent 模板
├── plugin/                   DSH 插件（Host + Client 两半，可选）
├── mcode/                    MCode 插件（Hook 事件 → 状态点，每个会话一颗）
├── tools/
│   ├── flash-serial.sh       USB 串口刷写（推荐）
│   ├── flash-clock.sh        OTA 刷写（备用，会卡）
│   └── locate-clock.sh       在局域网里找设备
└── docs/preview.png          效果图
```

---

---

## 九、设计复盘：几个关键决定和它们的理由

这不是一次性拼出来的东西，几处设计都是被坑出来的，记在这里给后来人省时间。

**1. 为什么重写固件，而不是仿 AWTRIX 的帧协议**
AWTRIX 2.0 的 Host 端要自己渲染像素，再用二进制帧（`DrawBMP` 等）推给设备。仿它意味着要在电脑上做一套绘图管线，还得逆推坐标偏移和字节序。重写固件后，设备只暴露几个 HTTP 接口（`/dot`、`/say`、`/ack`），任何语言、一行 `curl` 就能驱动——**把复杂度留给电脑，把设备做成哑终端**。

**2. 为什么用"一颗呼吸像素"而不是文字**
32×8 = 256 像素，5×7 字体一行只放得下 5 个字符，中文根本放不下。与其在屏幕上挤字，不如把信息压进**颜色 + 节奏**：红=在跑、橙闪=等你、绿=完成。人眼对移动和颜色远比对你挤出来的缩写敏感，而且余光就能读到。

**3. 为什么状态按"最近有没有动作"判定，而不是听 `turn/end`**
这是最坑的一处。实测这套 DSH 在**每次工具调用收尾都会发一次 `turn/end`**，只听它的话，正在连续干活的时候反而会亮绿灯——看起来像"干完了"，其实还在跑。现在改成：最近 90 秒内有任何事件 = 红点；安静 90 秒后才转绿。

**4. 为什么"推送失败"必须重试**
监听器和中继是两个进程，启动有先后。第一次推送常常撞上 `Connection refused`，如果这时仍把"已推送"记上，后面状态不变就再也不会重试——**屏幕上永远不会亮**，而且日志看起来一切正常。现在只有推送成功才记状态，并且每 30 秒重推一次（设备断电重启后能自愈）。

**5. 为什么配置要存在 EEPROM 偏移 1024**
WiFiManager 把 WiFi 凭据存在偏移 0。我第一版把配置结构体也写在 0，直接把人家的 SSID/密码覆盖了，设备当场掉网、只能开热点——用户以为刷成砖了。现在配置放偏移 1024，且**每次改结构体就换 `CFG_MAGIC`**，避免读到旧布局的脏数据。

**6. 为什么优先用 `cyberclock.local` 而不是 IP**
设备是 DHCP 拿地址的，换供电口、路由器重启都可能变。固件把 mDNS 名字注册出去，中继优先按名字找、失败再退回固定 IP——**不用登录路由器做静态绑定，也不用为了改 IP 再刷一次固件**。

**7. 为什么多会话要分槽位，而且按边栏排序**
同时开三个会话时，"有个东西在等我"如果只显示一颗点，你根本不知道是哪个窗口。槽位按会话在 **DSH 边栏里的顺序**从上往下排，最多 8 个——边栏第几行，屏上第几行，余光扫一眼就知道该切哪个窗口。

**8. 怎么判断"你确实看过了"**
宿主侧看不到"用户打开了哪个会话"——打开状态只存在浏览器 localStorage 里，
连 `session_projcache` 的 mtime 都只跟着"有新事件"走（实测打开旧会话不会更新）。

但 **DSH 的窗口标题就是当前会话的标题**（形如 `CyberClock — DeepSeek Harness`）。
于是起一个**常驻 AppleScript**（每 0.5 秒把标题 `log` 到 stderr，Python 逐行读）。
注意：每次单启 `osascript` 要 ~8 秒（System Events 冷启动），常驻后每行仅 ~0.2 秒，
拿标题去和会话标题比对：匹配上的会话标记为"正在看"，它的绿点就不再亮。
没被打开过的会话，绿点会一直留着提醒你。

**9. 为什么"完成"要等你回话才熄**
绿点如果 3 秒就消失，你离开座位回来就什么都不知道了。现在的语义是：绿点一直亮着，**直到你在那个会话里开口**（`user/message` 事件）——因为"你开口"是最可靠的"我已经看到了"信号，不需要你按任何键。

---

## 十、致谢 & 说明

- 硬件与最初的固件来自开源项目 **[AWTRIX 2.0](https://github.com/awtrix/AWTRIX2.0-Controller)**（作者 Blueforcer）。本项目的固件是独立重写，只沿用了"8×32 WS2812B 像素钟"这个硬件形态。
- 感谢那位跑路的淘宝卖家——没有那块显示 `Host` 的砖，就没有这个项目。
- 项目与 AWTRIX、深势科技（DeepSeek Harness）均无隶属关系。

## License

MIT
