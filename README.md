# 雀研 · Queyan (`v0.3.0`)

[默认四轨复盘 · Miai A/B/C + PxR](PXR.md) · 在复盘或成长记录里自由组合，也可只看 PxR。新老用户运行 `setup.cmd`，按 Y 安装本地 PxR（权重仅限非商业用途，无需 WSL）。历史牌谱支持补算。

**下载与升级提示**：请优先从右侧 **[Releases](https://github.com/QSshuyunmu/Queyan/releases)** 下载最新 Windows 便携压缩包，或通过 `git pull` / `Code → Download ZIP` 获取最新源码。**请勿使用群聊中流传的早期测试包**（2026-12-22 之前的旧版在部分显卡上存在 `8m / 6p / 4s / 西` 牌面花屏及黑边问题，已在 `4468213` 修复）。可在软件「首页」或「设置」标题栏核对当前版本号；网页版更新后请按 `Ctrl+F5` 强制刷新缓存。

**简体中文** · [English](README.en.md) · [日本語](README.ja.md)

在 Windows 本地练习日式四人麻将。和三位 Miai 对手打半庄，结束后逐手比较不同策略，把值得再想一次的局面留下来。

![雀研空历史环境下的新对局](preview.png)

## 界面语言

支持简体中文、English、日本語。首次打开跟随浏览器，其他语言默认英文。可在首页或牌桌左上角随时切换，选择保存在当前浏览器。切换语言不会翻译笔记或修改原始牌谱。手机连接助手跟随 Windows 显示语言。

## Windows 桌面版

已有便携压缩包时，完整解压后双击 Queyan.exe。无需启动器、外部浏览器或监听端口。需要系统安装 WebView2 Runtime。源码构建请先运行 setup.cmd，再执行 `py -3.11 build_desktop.py`，启动 `build/app/Queyan.exe`。同一存档目录一次只能用一个客户端。手机连接请使用下方网页版。详见 [桌面版说明](DESKTOP.md)。

## 局内学习、外部牌谱导入/导出与 MCP

- **外部牌谱导入与 `tenhou/6` JSON 导出**：支持导入天凤链接（`tenhou.net/0/?log=...` / `tenhou.net/6/#json=...`）、`Tenhou/6` JSON（兼容雀魂牌谱屋/导出插件生成的四麻牌谱）、天凤 `.mjlog` XML 与 MJAI JSONL，任选四家视角自动运行 Miai A/B/C（及后台 PxR）四轨复盘；外部牌谱与雀研对战生涯默认隔离并支持按来源筛选。任意雀研复盘均支持一键导出/复制标准 **`tenhou/6` JSON**。
- **局内学习**：独立于正式半庄和生涯成长记录，不保存牌谱，每一手实时显示所有已启用 AI（Miai A / B / C 与 PxR）的推荐分布，支持在正式半庄进行中随时切入练习。
- **对手阵容与四档节奏**：可在设置或局内学习中切换混合桌（A·B·C）、争一桌（三家 A）、平衡桌（三家 B）、避四桌（三家 C），并提供录像(慢) / 中速 / 快练 / 极速四档下拉节奏。终局规则仍为 RiichiEnv 天凤规（含击飞与西入）。
- **本地 MCP Server**：内置零依赖 stdio 服务 `queyan_mcp.py`，支持外部 AI 只读查询牌谱与本人标记、做反事实改谱验证，或直接构造自定义局面并调用本地模型评估。详见 [MCP 说明](MCP.md)。

## 开始使用

在仓库上方点击 **Code → Download ZIP**，解压后进入含有 `setup.cmd` 的文件夹。

1. 安装 Windows x64 版 Python 3.11，包含 Python Launcher 和 pip。用终端运行 `py -3.11 --version` 确认。需要支持 WebGL 的现代浏览器。
2. 在可写目录中运行 `setup.cmd`。首次安装需联网，从 PyPI 安装 Python 依赖，并从上游下载 Mikiri v2612 运行库、配置、许可证、Python 绑定及约 51 MB 的四麻权重。安装器校验上游引擎与权重的 SHA-256。
3. 双击 `play.cmd`，浏览器会打开 http://127.0.0.1:18687/ 。之后本地运行无需云端推理。默认仅本机访问，请勿转发服务端口。
4. 若需检测安装，在源码目录运行 `.venv\Scripts\python.exe -B smoke.py`。测试以固定种子开局，检查三种策略的候选动作，不读取个人历史。

## 练习流程

打开首页后选择新半庄，或继续上次未完成的对局。仅用于离线练习与赛后复盘。

- 点击手牌出牌，右键摸切或跳过。F 标记当前决策，空格暂停。先完成整场，再看模型意见。
- 从成长记录选择已完成的半庄。可以比较 A、B、C 的候选，逐动作查看牌河，揭示暗手与牌山，从决策点重打或撤回。
- Miai A/B/C 三种策略共享同一份四麻权重，采用不同的顺位偏好。模型意见相互关联，分差估计不保证等于实际收益。没有完整牌山的旧谱使用模拟余山。
- 外观可整套切换或混搭。开门位置为示意。项目是独立练习工具，未接入任何在线对局平台。

## 数据与隐私

默认数据目录为 `%LOCALAPPDATA%\Queyan\records`。日志位于上一级。未完成对局、已完成牌谱及批注会落盘，部分偏好与批注也使用浏览器本地存储。升级前备份整个数据目录和浏览器数据。仅导入可信来源的雀研备份。请勿在公开 issue 中贴出个人牌谱、路径或笔记。

本仓库不包含私人牌谱、个人 SSH 配置或后台跨机任务。成长记录可手动备份和恢复。目录同步依赖浏览器支持并需要用户选择目录。

## 反馈问题

请附上 Windows、Python 和浏览器版本、复现步骤、预期表现及实际表现。截图请遮挡私人信息。

## 开发

- `serve.py` 提供本地 HTTP 服务和存档管理，`core.py` 驱动 RiichiEnv 和 Miai。
- `handlab.py` 处理复盘、重打和牌山，`vault.py` 与 `review_edits.py` 管理导入及批注。
- `live.html` 包含界面、主题与 WebGL 渲染。图标源文件为 `jade.svg`。
- 可用 `DOJO_SAVE` 指定独立记录目录，`DOJO_PORT` 指定本机端口，`DOJO_MIKIRI` 指向与安装器布局一致的运行库目录。

## 依赖和权利说明

Miai Mahjong by nanomena · https://riichi.miai.moe/ 。本项目与官方无隶属关系。A/B/C 使用相同的 riichi-4p-2612 权重。权重适用 [Miai Model License 1.0](https://github.com/nanomena/mikiri/releases/download/v2612/MODEL-LICENSE.txt)，下载后见 `.runtime/weights/MODEL-LICENSE.txt`。不随源码分发权重。

- [Mikiri v2612](https://github.com/nanomena/mikiri/releases/tag/v2612) 的引擎和绑定适用 MIT，下载后见 `.runtime/bin/LICENSE`。
- [RiichiEnv 0.4.12](https://pypi.org/project/riichienv/0.4.12/) 与 NumPy 由 pip 安装，适用各自许可证及第三方声明。
- Three.js r160 和 FluffyStuff 麻将牌图的来源和声明见 [CREDITS.txt](CREDITS.txt)。

雀研原创代码采用 [MIT License](LICENSE)。第三方组件和 Miai 权重各自沿用上游许可。

## 首页与生涯
可从首页续打未完成的半庄或复盘最近对局。生涯统计只纳入已完成半庄，支持全部及近 20、50、100 场。早期测试牌谱也会计入。
在首页的「牌桌外观」选择本地 PNG、JPEG、WebP 图片，调整裁切和亮度后应用。自定义桌布只保存在当前浏览器的本地站点数据中，清除站点数据会移除桌布。

## 可选的手机连接
在可信家庭网络内，先启动 play.cmd，再双击 mobile.cmd。选择电脑与手机同网段的局域网地址，点击开启后用手机浏览器扫码。手机需要 WebGL，电脑保持运行。竖屏可用下方大手牌，先选再点同一张确认。横屏直接点桌上的牌。电脑和手机共用一局，请勿同时操作，换端时刷新页面。
临时服务使用 HTTP 18668，未加密，持有二维码或链接的人可读取牌谱及操作对局。请勿在公共网络使用、转发端口或分享二维码。关闭连接窗口即停止服务。电脑主服务仍仅监听回环地址。桌布使用设备本地存储。
