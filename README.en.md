# 雀研 · Queyan (`v0.3.0`)

[Four reviewers · Miai A/B/C + PxR](PXR.md) · Choose any combination or PxR alone in reviews and stats. Run `setup.cmd` on install or upgrade and choose Y for local PxR (non-commercial weights, no WSL required). Saved games can be backfilled.

**Download & Upgrade**: Prefer the latest portable zip from **[Releases](https://github.com/QSshuyunmu/Queyan/releases)** or pull `main`. Check the version badge in Home or Settings; after updating the web edition, hard-refresh with `Ctrl+F5`.

[简体中文](README.md) · **English** · [日本語](README.ja.md)

Play a full four-player riichi mahjong match against three Miai opponents on Windows. After the match, compare your choices with up to four policies, replay a decision and track your progress. Choose **English**, **日本語** or **简体中文** at the top left of the home screen or table. Queyan starts in your browser language and remembers your selection on this device. Notes and raw game records stay unchanged. The phone connection utility follows the Windows display language. The table below also lists the original Chinese shortcuts.

![Queyan table at the start of a match](preview.png)

## Desktop app

Extract the full portable archive and run Queyan.exe. WebView2 Runtime is required. No browser window or listening port is needed. To build from source, run setup.cmd followed by `py -3.11 build_desktop.py`. Launch `build/app/Queyan.exe`. Use the web version for phone access. See [Desktop notes](DESKTOP.md).

## Live Coach, External Log Import/Export & MCP

- **External log import & `tenhou/6` JSON export**: Import 4-player Tenhou URLs (`tenhou.net/0/?log=...` / `tenhou.net/6/#json=...`), `tenhou/6` JSON (including Majsoul exported logs), Tenhou `.mjlog` XML, and MJAI JSONL, pick any seat for full Miai A/B/C + PxR review, kept separate from Queyan career stats with source filters. Export or copy any Queyan match as standard **`tenhou/6` JSON**.
- **Live Coach**: An isolated study table separate from official matches and career stats. Nothing is saved, and all enabled AIs (Miai A / B / C and PxR) show live recommendations on every decision.
- **Opponent presets & 4-step speed**: Switch between Mixed (A/B/C), Top-1 focus (3× A), Balanced (3× B), and Avoid-4th (3× C) tables, plus a 4-tier speed selector (Slow / Medium / Fast / Turbo). End-of-game rules remain RiichiEnv Tenhou rules.
- **Local MCP Server**: Stdlib-only `queyan_mcp.py` lets MCP-compatible AI tools read saved records and user flags (read-only), run counterfactual mutations, and synthesize custom positions for instant evaluation. See [MCP guide](MCP.md).

## Quick start

1. Install 64-bit Python 3.11 for Windows with the Python Launcher, pip and Tk. Check with `py -3.11 --version`. Use a browser with WebGL enabled.
2. Choose **Code → Download ZIP** on GitHub and extract to a writable folder. Run `setup.cmd`. The first installation needs internet access for Python packages, the Mikiri v2612 runtime, configuration, Python binding, licenses and roughly 51 MB of model weights. The installer checks the SHA-256 hashes of the Mikiri downloads.
3. Run `play.cmd` to open http://127.0.0.1:18687/ . Inference runs locally. Keep the terminal open while playing. Do not forward this port.
4. Optional check from the project folder in PowerShell: `.\.venv\Scripts\python.exe -B smoke.py`. This uses a fixed seed and does not read personal records.

## Play and review

| Control | What it does |
| --- | --- |
| 首页 · 对战 | Start or resume a match. Click to discard. Right-click to discard the drawn tile or pass. |
| 鸣无 · 自动和牌 · 自动摸切 | Skip calls, win automatically or automatically discard the drawn tile. |
| 标记此手 · 暂停 | Press F to flag a decision or Space to pause. |
| 复盘 · 全部牌谱 | Open completed matches. Compare A/B/C, step through discards, reveal concealed hands or inspect the wall. |
| 从此重打 · 撤回 | Replay from a decision or undo. Older records without a complete wall use a simulated remainder. |
| 生涯统计 · 成长趋势 | Filter completed matches by all time or the last 20, 50 or 100. Track performance over time. |
| 牌桌外观 | Mix themes or import a PNG, JPEG or WebP tablecloth. The browser stores it locally. |

A, B and C share one model with different placement incentives. Treat their recommendations as related opinions. Estimated point losses do not guarantee a particular result. The wall break is illustrative. Queyan is for local practice and post-game review and has no integration with online matches.

## Data and optional phone access

Back up `%LOCALAPPDATA%\Queyan\records` and browser site data before upgrades. Logs live in the parent directory. Clearing site data removes local preferences and custom cloths and may remove notes. Only restore trusted backups. Folder sync requires a supported browser and a folder you select.

On a trusted home network, open `play.cmd` and then `mobile.cmd`. Select the computer address on the phone's network and enable the temporary connection. Scan the QR code. Tap a tile twice to confirm. The computer must stay on. Both devices control the same match, so refresh when switching and use one at a time. HTTP port 18668 is **unencrypted**. Anyone with the link can view records and control play. Keep it private, avoid public networks and port forwarding, and close the connection window when done.

## Development and licensing

`serve.py` handles HTTP and saves. `core.py` runs RiichiEnv and Miai. `handlab.py` handles review and replay. `vault.py` and `review_edits.py` handle imports and notes. `live.html` contains the UI and WebGL renderer. Override `DOJO_SAVE`, `DOJO_PORT` or `DOJO_MIKIRI` for isolated testing. Report issues with versions and reproduction steps. Remove private paths, game records and notes from screenshots.

Original code uses the [MIT License](LICENSE). Independent project. **Miai Mahjong by nanomena** · https://riichi.miai.moe/ . Weights are downloaded separately under the [Miai Model License 1.0](https://github.com/nanomena/mikiri/releases/download/v2612/MODEL-LICENSE.txt). [Mikiri](https://github.com/nanomena/mikiri/releases/tag/v2612) uses MIT. Python dependencies retain their own licenses. See [artwork and Three.js credits](CREDITS.txt).
