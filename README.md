# 雀研 · Queyan (`v0.4.0`)

[默认四轨复盘 · Miai A/B/C + PxR 7M v1.2](PXR.md) · 在复盘或成长记录里自由组合，也可只看 PxR。新老用户运行 `setup.cmd`，按 `Y` 安装本地 PxR（`pxr_7M_v1.2`，权重仅限非商业用途，无需 WSL）。历史牌谱支持补算。详见 [更新日志](CHANGELOG.md)。

**下载与升级提示**：请优先从右侧 **[Releases](https://github.com/QSshuyunmu/Queyan/releases)** 下载最新 Windows 便携压缩包，或通过 `git pull` / `Code → Download ZIP` 获取最新源码。**请勿使用群聊中流传的早期测试包**（2026-12-22 之前的旧版在部分显卡上存在 `8m / 6p / 4s / 西` 牌面花屏及黑边问题，已在 `4468213` 修复）。可在软件「首页」或「设置」标题栏核对当前版本号；网页版更新后请按 `Ctrl+F5` 强制刷新缓存，桌面版升级后自动清缓存刷新（也可按 `Ctrl+Shift+R` 手动强刷）。

**简体中文** · [English](README.en.md) · [日本語](README.ja.md)

在 Windows 本地练习日式四人麻将。和三位 Miai 对手打半庄，结束后逐手比较最多四个模型的策略，从任意决策点重打并持续追踪成长。

![雀研空历史环境下的新对局](preview.png)

## 界面语言

支持简体中文、English、日本語。首次打开跟随浏览器语言，其他语言默认英文。可在首页或牌桌左上角随时切换，选择保存在当前浏览器。切换语言不会翻译笔记或修改原始牌谱。手机连接助手跟随 Windows 显示语言。

## Windows 桌面版

已有便携压缩包时，完整解压后双击 `Queyan.exe`。无需启动器、外部浏览器或监听端口，仅需系统安装 Microsoft Edge WebView2 Runtime。窗口大小与位置自动记忆（外接显示器断开时自动归位），支持 `F11` 全屏、`Ctrl+Shift+R` 强制清缓存刷新，版本升级自动刷新界面缓存且保留本地偏好与自定义桌布；关闭窗口时通过 Windows Job Object 自动清理后台引擎与 PxR 子进程，零孤儿进程残留。源码构建请先运行 `setup.cmd`，再执行 `py -3.11 build_desktop.py`，启动 `build/app/Queyan.exe`。同一存档目录一次只能运行一个客户端；手机连接请使用下方网页版。详见 [桌面版说明](DESKTOP.md)。

## 核心功能（`v0.4.0`）

- **外部牌谱导入与 `tenhou/6` JSON 导出**：支持拖拽文件或直接粘贴自动解析四人天凤链接（`tenhou.net/0/?log=...` / `tenhou.net/6/#json=...`）、`tenhou/6` JSON（兼容雀魂牌谱屋及导出插件生成的四麻牌谱）、天凤 `.mjlog` XML 与 MJAI JSONL；解析与分析过程带实时进度条并支持随时取消。任选四家视角自动运行 Miai A/B/C（及后台 PxR）四轨复盘；外部牌谱默认与雀研官方对战生涯隔离，并支持按来源筛选（全部 / 仅雀研 / 外部牌谱）。任意雀研复盘均支持一键导出/复制标准 **`tenhou/6` JSON** 及直达天凤/6 预览链接。
- **局内学习（Live Coach）**：独立于正式半庄与生涯统计，不保存牌谱，每一手实时显示所有已启用 AI（Miai A / B / C 与 PxR 7M v1.2）的推荐分布，并在落子后保留「上一手反馈」摘要卡片（命中数、均损或恶手提示），支持在正式半庄进行中随时切入练习并返回。
- **模型分歧筛选与高效复盘**：复盘面板自动高亮 Miai A/B/C 与 PxR 的共识/分歧并新增 `分歧` 筛选器、四级损失色阶与排名徽章、一键复制 Markdown 学习笔记，以及按 `?` 呼出的场景自适应快捷键速查表（支持 `[ / ]` 跳恶手、`{ / }` 跳标记、`1-4 / 0 / P` 切模型轨、`D` 筛分歧等）。
- **对手阵容与四档节奏**：可在设置或局内学习中切换混合桌（`A · B · C`）、争一桌（三家 A · `45/0/-15/-30`）、平衡桌（三家 B · `45/15/-15/-45`）、避四桌（三家 C · `30/15/0/-45`），并提供四档下拉节奏：**录像 (慢) / 中速 / 快练 / 极速**。终局规则仍为 RiichiEnv 天凤规则（含连庄、击飞与西入）。
- **可选第四模型 PxR 7M v1.2**：独立于 Miai 的第四轨开源模型（`pxr_7M_v1.2`，Windows 原生 CPU PyTorch，无需 WSL），可在复盘、成长趋势与复习夹中自由开关或单独查看。详见 [PxR 说明](PXR.md)。
- **本地 MCP Server（9 个只读分析工具）**：内置零第三方依赖的 stdio 服务 `queyan_mcp.py`，支持外部 AI 工具只读查询牌谱与标记、汇总生涯分项统计、跨牌谱检索恶手/模型分歧/对立直攻防、执行单点或批量敏感度改谱（`mutate_and_eval` / `batch_mutate_and_eval`）、从零构造自定义局面即时评估，以及导出整场或单局 `tenhou/6` JSON。详见 [MCP 说明](MCP.md)。

## 开始使用（网页 / 源码版）

在仓库上方点击 **Code → Download ZIP**，解压后进入含有 `setup.cmd` 的文件夹（或 `git clone` / `git pull`）。

1. 安装 Windows x64 版 Python 3.11（勾选 Python Launcher、pip 与 Tk）。在终端运行 `py -3.11 --version` 确认。需要支持 WebGL 的现代浏览器。
2. 在可写目录中运行 `setup.cmd`。首次安装需联网，从 PyPI 安装 Python 依赖，并从上游下载 Mikiri v2612 运行库、配置、许可证、Python 绑定及约 51 MB 的四麻权重（自动校验 SHA-256）；安装过程中可按 `Y` 一并安装本地 PxR 7M v1.2。
3. 双击 `play.cmd`，浏览器会打开 `http://127.0.0.1:18687/`。之后本地运行无需云端推理。默认仅本机回环访问，请勿转发服务端口。
4. 若需验证安装，在源码目录运行 `.venv\Scripts\python.exe -B smoke.py`（快速冒烟），或运行 `.venv\Scripts\python.exe -m unittest discover -s tests -v` 执行完整自动化回归测试套件。测试均采用固定合成数据，不读取个人历史。

## 练习流程与复盘指标

打开首页后可开启新半庄、续打未完成对局、进入「局内学习」或导入外部牌谱。本工具仅用于离线练习与赛后复盘，未接入任何在线对局平台。

- **对局操作**：左键点击手牌出牌，右键（或双击空白桌面，可在设置中调整）摸切或跳过；`M` 切换理牌，`F` 标记当前决策，`Space` 暂停，`Esc` 取消选择，`?` 打开快捷键说明；中盘悬停看四家点差。
- **赛后复盘与重打**：从「成长记录」或「全部牌谱」进入已完成半庄。可对比 Miai A/B/C 与 PxR 的候选分布，按恶手/分歧/标记快速跳转，逐动作回放牌河，揭示暗手与牌山，从任意决策点单局重打或撤回，或一键复制 Markdown 学习笔记。没有完整牌山的旧谱使用模拟余山；牌桌开门位置为示意。
- **一致率与恶手计算口径**：
  - **一致率（Agreement）**：取每一步 `实打概率 ÷ 首选最高概率` 的算术平均；并列首选均计为「首选命中」。
  - **恶手率（Error Rates）**：实打概率严格低于 `1%` 计为恶手；成长记录与复盘同时提供 `1%`、`5%`、`10%` 三档累计恶手率（严格小于各自阈值，彼此重叠，不可相加）。
  - **评分范围与模型差异**：立直宣言与立直宣言切牌分步统计；强制动作、被他家鸣牌/和牌截断的响应及缺失模型数据的步骤不计分。Miai A/B/C 共享同一份 `riichi-4p-2612` 四麻权重但采用不同顺位偏好，同时给出 pt 损失估计（模型意见相互关联，估计值不保证等于实际收益）；PxR 7M v1.2 不提供 pt 估计，按实打概率升序排列复习。

## 首页、生涯与自定义桌布

- 可从首页续打未完成半庄、直接进入局内学习、导入外部牌谱或复盘最近对局。
- 生涯统计仅纳入雀研本地已完成的正式半庄（不含外部牌谱、重打与局内学习），支持全部及近 20 / 50 / 100 场筛选。
- 外观支持整套主题切换或混搭；在首页「牌桌外观」可导入本地 PNG、JPEG 或 WebP 图片并调整裁切与亮度作为自定义桌布。自定义桌布仅保存在当前浏览器的本地站点数据中，清除站点数据会一并移除。

## 数据、隐私与可选手机连接

默认数据目录为 `%LOCALAPPDATA%\Queyan\records`，运行日志位于上一级目录（桌面版写入轮转日志 `desktop.log`）。未完成对局、已完成牌谱及批注会落盘，部分界面偏好、桌布与批注也保存在浏览器本地存储。升级前请备份整个数据目录和浏览器站点数据。仅导入可信来源的备份；目录同步依赖支持 File System Access API 的浏览器并需用户手动选择目录。

**可选的手机连接（网页版）**：在可信家庭网络内，先启动 `play.cmd`，再双击 `mobile.cmd`。选择电脑与手机同网段的局域网地址，点击开启后用手机浏览器扫码。手机需支持 WebGL，电脑需保持运行。竖屏可使用下方大手牌（先点选中，再点同一张确认），横屏可直接点击桌面手牌。电脑和手机共用同一对局，请勿同时操作，切换设备时请刷新页面。临时服务使用**未加密的 HTTP 18668 端口**，持有二维码或链接的人可读取牌谱及操作对局——请勿在公共网络使用、转发端口或分享链接，结束时关闭连接窗口即停止服务（主服务仍仅监听本机回环地址）。

## 反馈问题

请附上 Windows、Python 和浏览器版本、软件版本号、复现步骤、预期表现及实际表现。请勿在公开 issue 或截图中暴露个人牌谱、本机路径或私人笔记。

## 开发与测试

本仓库仅包含程序源码与公共素材，不含任何个人牌谱或隐私配置。

- `serve.py`：本地 HTTP 服务与存档管理；`core.py`：驱动 RiichiEnv 与 Miai A/B/C。
- `handlab.py`：复盘还原、单局重打、向听与牌山计算；`tenhou6.py`：外部牌谱解析（天凤 / 雀魂 / MJAI）与 `tenhou/6` JSON 导出。
- `pxr_review.py` / `pxr_worker.py` / `setup_pxr.py`：本地第四模型 PxR 7M v1.2 安装与后台推理。
- `vault.py` / `review_edits.py`：牌谱索引缓存、导入校验、备份合并与批注同步。
- `queyan_mcp.py`：零依赖本地 stdio MCP Server（9 工具）；`build_desktop.py` / `desktop_worker.py` / `Queyan.cs` / `desktop.js`：Windows WebView2 桌面版构建与打包前隐私自检。
- `live.html`：前端界面、中英日三语词典、主题与 Three.js WebGL 按需渲染；图标源文件为 `jade.svg`。
- `tests/`：自动化回归测试套件（覆盖核心对战与评分口径、外部牌谱编解码、HandLab/PxR、存档与 HTTP 安全边界、MCP 工具及仓库隐私检查），运行 `py -3.11 -m unittest discover -s tests -v`（或使用 `.venv\Scripts\python.exe`）。
- 环境变量：`DOJO_SAVE` 指定独立记录目录，`DOJO_PORT` 指定本机端口，`DOJO_MIKIRI` 指向与安装器布局一致的运行库目录。

## 依赖和权利说明

Miai Mahjong by nanomena · https://riichi.miai.moe/ 。本项目为独立工具，与官方无隶属关系。A/B/C 使用相同的 `riichi-4p-2612` 权重，适用 [Miai Model License 1.0](https://github.com/nanomena/mikiri/releases/download/v2612/MODEL-LICENSE.txt)（下载后见 `.runtime/weights/MODEL-LICENSE.txt`），不随源码分发。

- [Mikiri v2612](https://github.com/nanomena/mikiri/releases/tag/v2612) 引擎与绑定适用 MIT（下载后见 `.runtime/bin/LICENSE`）。
- 可选第四模型 PxR (`pxr_7M_v1.2`) 权重适用 CC BY-NC 4.0，详见 [PXR.md](PXR.md)。
- [RiichiEnv 0.4.12](https://pypi.org/project/riichienv/0.4.12/)、NumPy 与 qrcode 由 pip 安装，各自沿用上游许可。
- Three.js r160 与 FluffyStuff 麻将牌图的来源和声明见 [CREDITS.txt](CREDITS.txt)。

雀研原创代码采用 [MIT License](LICENSE)。第三方组件和模型权重各自沿用上游许可。
