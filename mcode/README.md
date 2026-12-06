# MCode 桌面状态灯桥接（MiniMax Code 插件）

把 **MiniMax Code（MCode）** 里的会话状态映射到这块屏的状态点上，行为与 DSH 侧对齐：

| 灯 | 含义 | 触发 |
| --- | --- | --- |
| 红（呼吸） | 会话正在跑任务 | `UserPromptSubmit` / `PreToolUse` / `PostToolUse` / `SubagentStart` / `SubagentStop` |
| 橙（硬闪） | 需要你介入 | `PermissionRequest`（工具待审批）、`PreToolUse` 且 `tool_name=ask_user`（agent 提问） |
| 绿（常亮） | 任务结束，等你查看 | `Stop` |
| 熄灭 | 已查看或会话结束 | `SessionStart(source=resume)`、`SessionEnd`、或该会话再次有动作 |

它是本仓库 `plugin/`（DSH 插件）的移植版：DSH 版订阅 DSH 的运行时事件，MCode 没有对应的事件总线，
所以这里改用 MCode 的 **Hook 事件** 把整条状态机重建了一遍，脚本仍然只做旁路观察——不写 stdout、恒以 0 退出，
不会放行、拒绝或改写任何审批与工具调用。

## 安装

把整个目录放进 MCode 的本地插件目录即可（目录名 = 插件名）：

```bash
cp -R mcode ~/.minimax/plugins/desk-status-light-bridge
```

MCode 会自动扫描并默认启用。插件详情页在 `插件管理 → 桌面状态灯桥接`。

## 槽位

MCode 用第 5–8 颗点（slot 4–7），DSH 侧保留 0–3：

- 每个 MCode 会话占一颗点，槽位固定不乱跳；
- 点不够时按 **橙 > 绿 > 红** 保留最需要你注意的会话，被挤掉的会话不亮灯；
- 可用环境变量 `STATUS_LIGHT_SLOTS` 改（逗号分隔，默认 `4,5,6,7`）。

DSH 侧的 `host/watch_sessions.py` 已经把预留槽位写死了（见文件里的 `RESERVED_SLOTS`），
对账和启动清理都会跳过它们，否则 MCode 的点会被 watcher 当成"多出来的亮点"清掉。

## 其它环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `STATUS_LIGHT_URL` | `http://127.0.0.1:7878` | 中继地址 |
| `STATUS_LIGHT_SLOTS` | `4,5,6,7` | 用哪几颗点 |
| `STATUS_LIGHT_WORKING_TTL` | `600` | 红灯最长保持秒数（每次有动作会续上） |
| `STATUS_LIGHT_DONE_TTL` | `300` | 绿灯最长保持秒数（与 DSH 的 5 分钟一致） |

状态写在 `${PLUGIN_DATA}/pending.json`；橙 / 红每 30 秒补推一次，防止设备重启或漏推。

## 已知限制

- **"看过就灭"只能近似**：MCode 的 Hook 在侧边栏切换会话时不触发，所以插件只在"你回到该会话并继续"
  或"恢复会话"时熄绿灯，否则绿灯按 `STATUS_LIGHT_DONE_TTL`（默认 5 分钟）自己熄灭。
  DSH 那边是靠 watcher 读窗口标题判断"你正看着哪个会话"，MCode 侧要同款效果得另写一个常驻进程。
- 审批 / 提问的橙点不会自己过期：会话被弃用时，橙点会一直亮到别的 MCode 事件发生。
- 回合被取消时不会触发 `Stop`，红灯最多再亮 `STATUS_LIGHT_WORKING_TTL`。
- Hook 在会话启动时激活：插件是在会话中途安装的话，新会话里才会生效。
- 会话处于"绕过权限"模式时不会产生 `PermissionRequest`，也就没有审批橙点。
