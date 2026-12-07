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

**槽位由中继（statusd）统一分配**，插件只上报"我这个会话现在什么状态"。
原因：插件自己算槽位的话，多个会话（甚至同一插件的多个版本）会各算各的、互相抢点，灯就乱了。
中继还会直接读插件写的会话表兜底 —— MCode 的 Hook 派发偶尔会失败（运行时日志里能看到
`HOOK_INVALID_INPUT` / `HOOK_ABORTED`），事件丢了灯也不会少一颗。

## 配置（环境变量）

- `STATUS_LIGHT_URL`：中继地址，默认 `http://127.0.0.1:7878`
- （用哪几颗点在中继那边配：环境变量 `MCODE_SLOTS`，默认 `4,5,6,7`）
- `STATUS_LIGHT_WORKING_TTL`：红灯最长保持秒数，默认 `600`（每次有动作会续上）
- `STATUS_LIGHT_DONE_TTL`：绿灯最长保持秒数，默认 `300`（与 DSH 的 5 分钟一致）

状态写在 `${PLUGIN_DATA}/pending.json`；每次 Hook 都把全部会话的状态报一遍，
所以中继丢过状态（重启、清空文件）时，下一次 Hook 就自动补上。

事件发给中继时带上 `session` 与 `at`：`session` 是"这颗点属于谁"，
`at` 是"这个会话最后有动静的时间"（不是"现在"）——中继据此算 TTL，
安静下来的会话会自己熄灭，不会被别人有动静就续命。设备掉线、重启、IP 变化时，
中继会**自动重新点亮**，不用等下一次 Hook 事件。

> 改完插件脚本，已经开着的旧会话可能还在跑旧版本（MCode 按插件内容哈希缓存 hook 脚本）。
> 想让所有会话都用上新脚本，重启一次 MCode 即可。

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
