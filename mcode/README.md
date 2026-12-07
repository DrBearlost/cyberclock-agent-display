# 桌面状态灯桥接（desk-status-light-bridge）

把 MCode 的会话状态映射到桌面状态灯（8×32 LED 点阵）上预留给 MCode 的 4 颗点（第 5–8 颗），行为对齐 DSH 的 `agent-clock`：

| 灯 | 含义 | 触发 |
| --- | --- | --- |
| 红（呼吸） | 会话正在跑任务 | `UserPromptSubmit` / `PreToolUse` / `PostToolUse` / `SubagentStart` / `SubagentStop` |
| 橙（硬闪） | 需要你介入 | `PermissionRequest`（工具待审批）、`PreToolUse` 且 `tool_name=ask_user`（agent 提问） |
| 绿（常亮） | 任务结束，等你查看 | `Stop` |
| 熄灭 | 已查看或会话结束 | `SessionStart(source=resume)`、`SessionEnd`、或该会话再次有动作 |

适配自本机 DSH 插件 `@local/agent-clock-bridge` 1.0.0。DSH 版订阅 DSH 运行时事件，状态机在 `watch_sessions.py` 里；
MCode 没有对应的事件总线，所以这里用 Hook 事件把整条状态机重建了一遍。

脚本只做旁路观察：不写 stdout、恒以 0 退出，不会放行、拒绝或改写任何审批与工具调用。

## 多会话

每个 MCode 会话占一颗点，槽位固定不乱跳；4 颗点不够时按 **橙 > 绿 > 红** 保留最需要你注意的会话，被挤掉的会话不亮灯。

## 配置（环境变量）

- `STATUS_LIGHT_URL`：中继地址，默认 `http://127.0.0.1:7878`
- `STATUS_LIGHT_SLOTS`：用哪几颗点，逗号分隔，默认 `4,5,6,7`（只给一颗时也可以用 `STATUS_LIGHT_SLOT`）
- `STATUS_LIGHT_WORKING_TTL`：红灯最长保持秒数，默认 `600`（每次有动作会续上）
- `STATUS_LIGHT_DONE_TTL`：绿灯最长保持秒数，默认 `300`（与 DSH 的 5 分钟一致）

状态写在 `${PLUGIN_DATA}/pending.json`；橙 / 红每 30 秒补推一次，防止设备重启或漏推。

事件发给中继时带上 `session` 与 `at`：中继据此判断状态是否过期，并在设备掉线、重启、
IP 变化时**自动重新点亮**，不用等下一次 Hook 事件——设备相关的收尾都由中继负责。

## 与 DSH 状态灯共存

DSH 的 `watch_sessions.py` 会每轮把"不在它名单里的亮点"熄灭，所以 MCode 用的点已在 watcher 里预留出来：

- `~/.dsh/agent-clock/bin/watch_sessions.py`（运行副本）与 `~/Documents/deepseek-harness/default-workspace/agent-clock/watch_sessions.py`（源文件）已同步修改；
- 改动：新增 `RESERVED_SLOTS`（默认 `4,5,6,7`，可用同名环境变量覆盖），DSH 最多使用 `DSH_SLOTS` 颗点，对账与启动清理都跳过预留槽位；
- 备份：同目录 `*.bak-20261206`；把 `RESERVED_SLOTS` 设为空（`RESERVED_SLOTS=` 启动）并重启 `com.mike.agent-clock` 即可恢复原行为。

## 已知限制

- **"看过就灭"只能近似**：MCode 的 Hook 在侧边栏切换会话时不触发，所以插件只在"你回到这个会话并继续（`UserPromptSubmit`）"或"恢复会话（`SessionStart source=resume`）"时熄绿灯；否则绿灯按 `STATUS_LIGHT_DONE_TTL`（默认 5 分钟）自己熄灭。
- 审批 / 提问的橙点不会自己过期：会话在等你的时候被弃用，橙点会一直亮到别的 MCode 事件发生。
- 回合被取消时不会触发 `Stop`，红灯最多再亮 `STATUS_LIGHT_WORKING_TTL`。
- `wrap_up` 结尾的选项卡不算提问，不点亮。
- Hook 在会话启动时激活：插件是在会话中途安装的话，新会话里才会生效。
- 会话处于"绕过权限"模式时不会产生 `PermissionRequest`，也就没有审批橙点。
