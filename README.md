# GTA V AI Copilot

支持 **GTA V Legacy (`GTA5.exe`)** 与 **GTA V Enhanced (`GTA5_Enhanced.exe`)** 单机故事模式的中文悬浮战术助手：本地毫秒级阶段/消星提示 + 后台按需 AI 补充 + 仅限游戏窗口的截图分析与玩家纠偏。

## 启动、后台显隐与完全退出（请区分）

- **完全退出状态下冷启动软件**：
  - 进程内热键无法唤醒已完全退出的软件。
  - 双击根目录 `start_copilot.bat` 或 `scripts\start_copilot.bat` 一键启动；或运行一次 `powershell -ExecutionPolicy Bypass -File .\scripts\install_desktop_shortcut.ps1` 在桌面创建快捷方式（可选绑定如 `Ctrl+Alt+G` 全局启动，**不会修改开机启动项**）。
  - 命令行手动启动（推荐使用项目内置 `.venv`）：
    ```powershell
    .\.venv\Scripts\python.exe .\copilot_app\overlay_ui.py
    ```
- **后台驻留（隐藏 HUD）与唤出**：
  - 点击右上角 `—` 按钮，或按全局热键 `F10`（可自定义），可将悬浮窗隐藏到后台继续驻留；再按 `F10` 或重复运行启动脚本即可秒级重新唤出。
  - 隐藏后不会被后台置顶定时器强行拉回。
- **完全退出**：点击右上角 `×` 按钮彻底注销热键并退出程序。

## 默认快捷键（支持 `⚙` 设置面板自定义与冲突自动降级）

| 快捷键 | 作用域 | 功能 | 说明 |
| --- | --- | --- | --- |
| `F10` | 全局 | 显示 / 隐藏 HUD | 隐藏后进程仍驻留内存，按 `F10` 唤回 |
| `Alt+G` | 全局 | 渐进指导 `L1 → L2 → L3` | 0ms 出本地 L1；后台 AI 补充就绪时若正在读 L1 则静默缓存不跳屏 |
| `Num 1` / `F8` | 前台单键 / 全局 | 截取 GTA 窗口分析画面 | 严格区分物理小键盘 `Num 1` 与独立 `End` 键 |
| 上排 `2` / 小键盘 `2` / `F9` | 前台单键 / 全局 | 打开 / 聚焦 / 关闭提问与纠偏窗 | 弹窗可正常获焦与切换输入法，关闭后自动归还焦点回 GTA |

> 若 `RegisterHotKey` 被显卡驱动或录屏软件占用，程序会自动降级为边沿轮询并在设置面板和状态栏明确标出，不静默失效。

## AI 分析与直接调用 API

- 无通缉时，按 `Num 1` / `F8` 或点击「分析」，面板会逐段显示模型返回的「当前任务」「下一步」「按键」。按 `2` / `F9` 可直接问引路人，并选择是否附带游戏截图。
- 面板和命令行均读取项目根目录的 `.env`。配置了 `PARATERA_API_KEY` 时使用 `PARATERA_MODEL`，否则使用 `DEEPSEEK_API_KEY` 和 `DEEPSEEK_MODEL`。截图分析需要所配置的模型支持图片输入。
- 面板从 `data_kb/missions_kb.json` 和 `data_kb/story_walkthroughs.json` 检索当前任务的攻略，随请求发给模型。也可以直接输入「Repossession 怎么过？」查询指定任务，游戏未运行时也能查。抢劫任务保留各路线的步骤。
- 在仓库根目录用 PowerShell 直接调用，无需启动 GTA 或面板。需要附图时追加 `--image .\capture.png`。

  ```powershell
  .\.venv\Scripts\python.exe -m copilot_app.deepseek_client "GTA V 的默认上车键是什么？"
  ```

## 显示模式限制说明

- 悬浮窗优先显示引路人的提示。长回复可用滚轮或滚动条阅读，点击右上角「遥测」可展开或收起游戏状态和诊断。
- 悬浮窗会按内容调整高度，并跟随游戏窗口。拖动标题可固定到手动位置，在设置中重置位置可恢复跟随。
- 截图或录屏时选「屏幕／区域截图」或「显示器采集」，即可同时拍到 GTA 和引路人。OBS 如使用「游戏采集」，可再添加一个「窗口采集」来源并选中「引路人 - GTA V AI 战术助手」。
- **请使用「无边框窗口化 (Borderless Windowed)」或「窗口化」**：在 Windows **独占全屏 (Exclusive Fullscreen)** 模式下，普通桌面覆盖层窗口无法穿透 D3D 独占交换链显示，且部分抓图方式可能返回黑帧。

## 实时消星与任务阶段设计

- `data_kb/wanted_escapes.json` 提供故事模式消星资料。提问时可查喷漆、警车或掩体等策略及其前提。面板中的本地提示会按实时星级、警方视线和任务约束选择可用的补充建议。
- 遥测确认警星达到 **1 星** 时，面板每 200 毫秒刷新本地消星提示。优先给出附近可用掩体的方位，找不到合适掩体时按可见警力计算远离方向。安全搜索阶段显示隐蔽提示。
- 通缉期间，`Num 1 / F8` 显示实时消星提示，`Alt+G` 使用本地指导。警星归零后恢复正常画面分析和任务导航。游戏内箭头由更新后的遥测 DLL 绘制。
- 区分 10 个消星状态（直视追踪、脱离视线、警方搜索、单轮受损仍可开、严重受损控车、减速评估下车、步行撤离、再次暴露、通缉解除、遥测不足/过期），并受任务指定载具约束。
- 任务层按 12 类阶段与 `missions_kb.json` 清洗审计结果协调输出：无足够证据时明确标注「阶段待确认」，并优先采信玩家纠偏。
- 覆盖清单审计：`.\.venv\Scripts\python.exe .\scripts\audit_mission_coverage.py`。

## 本机增强版插件独立限制说明与遥测排查

- 详见上游工作区 `gta-mod-downloads/enhanced-2026-12-06/迁移说明.txt`：当前本机 `GTA5_Enhanced.exe` 为 `1.0.1158.16`，而当前准备的 `ScriptHookV` 声明支持 `1.0.1158.13`，因此游戏目录中的加载器默认以 `.disabled` 后缀禁用。
- **当前现象**：「显示遥测不可用」是因为游戏目录里的 `dinput8.dll.disabled`、`ScriptHookVDotNet.asi.disabled` 尚未启用，且原 `scripts\GTAVTelemetryServer.dll` 需同步更新。
- **未启用遥测插件时**：Python 客户端会自动运行在「离线画面/问答模式」，并会在 HUD 直接指出具体原因（如 `.disabled` 未启用、版本不匹配或等待进故事模式）；HUD、显隐热键、提问/纠偏与 GTA 窗口截图分析仍可正常使用。
- **手动排查、编译与安全启用/回滚命令**：
  - 仅检查状态（只读）：`powershell -ExecutionPolicy Bypass -File .\scripts\manage_telemetry_mod.ps1 -Action Status` 或 `.\.venv\Scripts\python.exe .\scripts\verify_telemetry.py`
  - 仅编译遥测 DLL 到本仓库 `build\`：`powershell -ExecutionPolicy Bypass -File .\scripts\manage_telemetry_mod.ps1 -Action Build`
  - 部署新版遥测 DLL 并尝试启用加载器（同时开启 `-nobattleye` 参数可选 `-CopyArgsTxt`）：
    `powershell -ExecutionPolicy Bypass -File .\scripts\manage_telemetry_mod.ps1 -Action Enable -CopyArgsTxt`
  - 若因 `1.0.1158.16` 弹出 `ScriptHookV Unknown Game Version` 报错或无法启动，一键安全回滚：
    `powershell -ExecutionPolicy Bypass -File .\scripts\manage_telemetry_mod.ps1 -Action Disable`
