# 雀研 · Queyan (`v0.4.0`)

[Four-track review · Miai A/B/C + PxR 7M v1.2](PXR.md) · Mix any subset of models or inspect PxR alone across reviews and stats. Run `setup.cmd` on install or upgrade and choose `Y` for local PxR (`pxr_7M_v1.2`, non-commercial weights, native Windows CPU — no WSL required). Saved games can be backfilled. See [CHANGELOG.md](CHANGELOG.md).

**Download & Upgrade**: Prefer the latest Windows portable zip from **[Releases](https://github.com/QSshuyunmu/Queyan/releases)**, or update via `git pull` / `Code → Download ZIP`. **Avoid early pre-2026-12-22 test builds** (which could show striped tile faces on `8m / 6p / 4s / W` on some GPUs — fixed in `4468213`). Check your version badge in Home or Settings; after updating the web edition, hard-refresh with `Ctrl+F5` (the desktop app refreshes its UI cache automatically on upgrade, or press `Ctrl+Shift+R`).

[简体中文](README.md) · **English** · [日本語](README.ja.md)

Play four-player Japanese riichi mahjong offline on Windows against three Miai opponents. After each hanchan, compare every decision against up to four AI policies, replay from any turn, and track long-term progress.

![Queyan table at the start of a match](preview.png)

## Interface languages

Supports **English**, **日本語**, and **简体中文**. Queyan starts in your browser language (defaulting to English for other locales) and lets you switch anytime at the top left of Home or the table. Your choice is saved per browser; switching languages never translates notes or alters raw game records. The phone connection helper follows the Windows display language.

## Windows desktop app

Extract the full portable zip and double-click `Queyan.exe`. Requires Microsoft Edge WebView2 Runtime — no separate Python install, external browser, or listening port is needed. Window size and position are remembered across restarts (safely clamped when monitors change), with `F11` fullscreen toggle, `Ctrl+Shift+R` cache-bypassing reload, automatic WebView2 disk-cache refresh on upgrade (preserving preferences and custom cloths), and a Windows Job Object that cleanly terminates worker and PxR child processes on exit. To build from source, run `setup.cmd` followed by `py -3.11 build_desktop.py`, then launch `build/app/Queyan.exe`. Run only one client per save directory at a time; use the web edition for phone access. See [Desktop notes](DESKTOP.md).

## Key features (`v0.4.0`)

- **External log import & `tenhou/6` JSON export**: Drag-and-drop files or paste to auto-preview 4-player Tenhou URLs (`tenhou.net/0/?log=...` / `tenhou.net/6/#json=...`), `tenhou/6` JSON (including Majsoul logs from log viewers/exporters), Tenhou `.mjlog` XML, and MJAI JSONL, with a live progress bar and working Cancel button. Pick any seat for full Miai A/B/C (+ background PxR) 4-track review. Imported logs are isolated from Queyan career stats by default and filterable by source (`All / Queyan only / External logs`). Export, copy, or open any Queyan review in **`tenhou/6`** in one click.
- **Live Coach (`局内学习`)**: An isolated study table separate from official matches and career stats. Nothing is saved, and all enabled AIs (Miai A / B / C and PxR 7M v1.2) display real-time recommendations on every turn, plus a persistent **Last move feedback** card summarizing top-pick agreement, average pt loss, or blunders after each action. Switch into Live Coach mid-match and return anytime.
- **Model divergence filter & power-user review**: Highlights Miai A/B/C vs PxR consensus/splits with a dedicated **Divergence (`分歧`)** filter, 4-tier pt-loss color coding and rank badges, one-click Markdown **Copy study note**, and a context-aware **`?` Shortcut Cheatsheet** (`[`/`]` blunders, `{`/`}` marked moves, `1-4`/`0`/`P` model tracks, `D` divergence, etc.).
- **Opponent presets & 4-step speed**: Switch in Settings or Live Coach between Mixed (`A · B · C`), Top-1 focus (`3× A · 45/0/-15/-30`), Balanced (`3× B · 45/15/-15/-45`), and Avoid-4th (`3× C · 30/15/0/-45`) tables, plus a 4-tier speed dropdown (**Slow (Replay) / Medium / Fast / Turbo**). End-of-game rules remain RiichiEnv Tenhou rules (dealer repeats, West extension, bankruptcy).
- **Optional 4th reviewer — PxR 7M v1.2**: An independent open-weights reviewer (`pxr_7M_v1.2`, native Windows CPU PyTorch without WSL) that can be freely toggled or viewed solo across reviews, trends, and drills. See [PXR.md](PXR.md).
- **Local MCP Server (9 read-only analysis tools)**: Stdlib-only stdio server `queyan_mcp.py` lets MCP-compatible AI tools list records & flags, aggregate career/category stats (`get_career_stats`), search blunders/splits/push-fold spots (`find_decisions`), run single or batch sensitivity mutations (`mutate_and_eval` / `batch_mutate_and_eval`), evaluate custom positions (`create_custom_position`), and export full or single-hand `tenhou/6` JSON (`export_tenhou6`). See [MCP guide](MCP.md).

## Quick start (Web / Source edition)

Click **Code → Download ZIP** on GitHub and extract to a writable folder (or `git clone` / `git pull`).

1. Install 64-bit Python 3.11 for Windows with the Python Launcher, pip, and Tk. Verify with `py -3.11 --version`. A modern browser with WebGL enabled is required.
2. Run `setup.cmd` in the extracted folder. First-time setup requires internet access to install Python packages and download the Mikiri v2612 runtime, configuration, licenses, Python binding, and ~51 MB of 4-player weights (SHA-256 verified). Choose `Y` when prompted if you also want local PxR 7M v1.2.
3. Run `play.cmd` to open `http://127.0.0.1:18687/`. All inference runs locally with no cloud calls. The server binds to localhost only — do not forward this port.
4. Optional verification in PowerShell from the project folder: run `.\.venv\Scripts\python.exe -B smoke.py` for a quick smoke check, or `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` for the full automated regression suite. All tests use synthetic data and never read personal records.

## Play, review & metrics

Open Home to start or resume a hanchan, jump into Live Coach, or import an external log. Queyan is strictly an offline practice and post-game review tool with no online client integration.

| Control (ZH label) | What it does |
| --- | --- |
| 首页 · 对战 | Start or resume an official match. Left-click to discard; right-click (or double-click empty table) to tsumogiri or pass. |
| 局内学习 | Open Live Coach for unsaved practice with real-time Miai A/B/C + PxR picks and a persistent last-move feedback card. |
| 鸣无 · 自动和牌 · 自动摸切 | Skip calls (`N`), auto-win (`H`), or auto-discard drawn tiles (`T`). |
| 标记此手 · 暂停 · 理牌 · 快捷键 | `F` flag, `Space` pause, `M` sort mode, `Esc` cancel, `?` shortcut cheatsheet. Hover center dial for score gaps. |
| 复盘 · 全部牌谱 · 导入外部牌谱 | Open completed or imported matches, filter by source or model divergence, inspect rivers/hands/wall, copy study notes, or export `tenhou/6` JSON. |
| 从此重打 · 撤回 | Replay a hand from any decision point or undo. Older logs without a full wall use a simulated remainder. |
| 生涯统计 · 成长趋势 | Filter completed Queyan matches by all time or last 20 / 50 / 100 and track trends over time. |
| 牌桌外观 | Mix themes or import a local PNG, JPEG, or WebP tablecloth (stored locally in the browser). |

### Agreement formula & scoring rules

- **Agreement (`一致率`)**: Mean of `played_prob / max_prob` across all scored decisions. Tied top picks count as hits (`Top-pick rate`).
- **Error rates (`1% / 5% / 10%`)**: Plays strictly below `1%` probability count as blunders. The `1%`, `5%`, and `10%` rates use strict cumulative thresholds (`< 1%`, `< 5%`, `< 10%`) and overlap — do not add them together.
- **Scope & model notes**: Riichi declaration and its conditional discard are scored separately; forced moves, preempted responses, and missing-data steps are skipped. Miai A/B/C share the same `riichi-4p-2612` weights with different placement incentives and provide estimated pt loss (treat them as correlated opinions; pt estimates do not guarantee real outcomes). PxR (`pxr_7M_v1.2`) does not estimate pt and ranks study moves by played probability. The wall break position is illustrative.

## Data, privacy & optional phone access

Records default to `%LOCALAPPDATA%\Queyan\records`, with logs in the parent directory (desktop writes rotated `desktop.log`). Unfinished games, completed logs, and notes are stored on disk; some preferences, custom cloths, and notes also use browser site data. Back up both the data folder and browser site data before upgrading, and only restore trusted backups. Folder sync requires a browser supporting the File System Access API and a folder you choose.

**Optional phone access (Web edition)**: On a trusted home network, start `play.cmd`, then `mobile.cmd`. Select your PC's LAN address on the phone's subnet, enable temporary access, and scan the QR code. In portrait mode, tap a tile twice to confirm; in landscape, tap directly on the table. Keep the PC running, use one device at a time, and refresh when switching devices. Temporary access uses **unencrypted HTTP on port 18668** — anyone with the link or QR code can read records and control play. Avoid public networks, never share links or forward ports, and close the helper window when finished (the main server remains loopback-only).

## Development, testing & licensing

This repository contains only source code and public assets, with no personal records or private configs.

- `serve.py`: local HTTP server and archive storage; `core.py`: RiichiEnv and Miai A/B/C engine.
- `handlab.py`: replay reconstruction, hand sparring, shanten, and wall inspection; `tenhou6.py`: external log import (Tenhou / Majsoul / MJAI) and `tenhou/6` JSON export.
- `pxr_review.py`, `pxr_worker.py`, `setup_pxr.py`: optional local PxR 7M v1.2 setup and background evaluation.
- `vault.py`, `review_edits.py`: record index cache, archive validation, backup/restore, and note sync.
- `queyan_mcp.py`: stdlib-only local stdio MCP server (9 tools); `build_desktop.py`, `desktop_worker.py`, `Queyan.cs`, `desktop.js`: Windows WebView2 desktop packaging with pre-flight privacy checks.
- `live.html`: UI, zh/en/ja localization, themes, and on-demand Three.js WebGL renderer (`jade.svg` is the icon source).
- `tests/`: automated regression test suite covering gameplay/agreement, Tenhou/6 codecs, HandLab/PxR, vault/HTTP security, MCP tools, and repo privacy (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`).
- Environment overrides: `DOJO_SAVE` (records path), `DOJO_PORT` (local port), and `DOJO_MIKIRI` (runtime directory). When reporting bugs, include Windows/Python/browser versions, app version, and reproduction steps — redact private paths, logs, and notes.

Original code is licensed under the [MIT License](LICENSE). Independent project with no official affiliation. **Miai Mahjong by nanomena** · https://riichi.miai.moe/ . Weights (`riichi-4p-2612`) are downloaded separately under the [Miai Model License 1.0](https://github.com/nanomena/mikiri/releases/download/v2612/MODEL-LICENSE.txt). [Mikiri v2612](https://github.com/nanomena/mikiri/releases/tag/v2612) uses MIT. Optional PxR (`pxr_7M_v1.2`) weights use CC BY-NC 4.0 (see [PXR.md](PXR.md)). Python dependencies ([RiichiEnv 0.4.12](https://pypi.org/project/riichienv/0.4.12/), NumPy, qrcode) retain their own licenses. See [CREDITS.txt](CREDITS.txt) for Three.js r160 and FluffyStuff tile artwork notices.
