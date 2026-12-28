# Changelog / 更新日志

All notable user-facing changes to **雀研 · Queyan** are documented in this file.

---

## `v0.4.0`

### Review, Live Coach & UX (`live.html`)
- **Live Coach Feedback Card (`上一手反馈`)**: Persistent post-move evaluation summary (top-pick agreement count, average pt loss, or blunder callout) plus direct exit control, preset-switch toast, and graceful stale-PxR status handling.
- **Model Consensus & Divergence (`分歧`)**: Automatic consensus/split banner highlighting Miai A/B/C vs PxR disagreements, new `分歧` replay filter (`D`), 4-tier pt-loss color coding, `#1 首选` / `恶手 <1%` rank badges, and model-colored probability bars.
- **Power-User Study Ergonomics**: Context-aware **`?` Shortcut Cheatsheet**, full replay hotkeys (`[`/`]` blunder, `{`/`}` marked, `1-4`/`0`/`P` tracks, `S` riichi stage, `E` expand, `V` film, `X` replay hand, `T` todo, `/` note), one-click Markdown **Copy Study Note (`复制学习笔记`)**, and typed `aria-live` toast notifications.
- **External Import & Tenhou/6 Export Polish**: Drag-and-drop dropzone + paste auto-preview, live progress bar with real backend cancellation (`POST /ext_import_cancel`), one-click `Copy Tenhou/6` with clipboard fallback + `Open in Tenhou/6 ↗` viewer link, and smart Tenhou/6 detection hint in backup restore.
- **Analytics & Book Fixes**: Resolved `coachMode` + `openReport` 409 state corruption, fixed `origin` filter lockout and rolling-window Trend Chart alignment, fixed PxR `5%`/`10%` breakdown `NaN%`, persisted Book filters, replaced distorted career rank SVG with interactive measured plot, and added `origin`/`title` RFC-4180 CSV export.
- **i18n (zh/en/ja) & Responsive Layout**: Added full zh/en/ja translations across all v0.3/v0.4 UI and backend error strings (`0` duplicate keys), protected external player names with `translate="no"`, hardened XSS escaping across all dynamic HTML templates, and fixed responsive clipping across Home hero CTAs, 720p footers, Settings selects, sidebars, and portrait mobile Live Coach.

### 3D Table, Shaders, Performance & Audio
- **Visual & Shader Fidelity**: Fixed illegal-tile dim shading and dark-theme (`墨金`) tsumogiri contrast, restored cloth/back updates in `changePrefs()`, added wall dora gleam + upright `#doraHud`, center dial 1,000-pt riichi sticks + active-turn LED ring, HiDPI DPR scaling, smooth atlas alpha/red-5 contrast, widened shadow frustum, and Seat 2 Kakan clearance.
- **Performance & Resilience**: Switched to on-demand `requestRender()` (zero idle RAF spin), eliminated per-turn `rebuildDial()` GPU texture churn, merged frame plates, added WebGL context-lost recovery and 0×0 viewport guards, and routed Web Audio through a master `DynamicsCompressorNode` with click-free attack ramps.

### Backend Engine, Performance & Security (`core.py`, `tenhou6.py`, `handlab.py`, `serve.py`, `vault.py`, `pxr_review.py`, `mobile.py`)
- **Tenhou/6 Fidelity & Safety**: Fixed chained-kan dora indicator timing, `sanchaho` riichi-stick handling, final-hand unclaimed `kyotaku` (riichi stick) preservation awarded to 1st place (with seat-order tie-break) on external import and preview, caller disambiguation, `tenhou/6` URL export with safe length guard, 33 MB gzip-bomb rejection, and strict SSRF redirect validation.
- **Engine, Server & Vault Performance**: Added persistent `.record_index.json` sidecar indexing (~300× faster cold startup with automatic invalidation), static asset `gzip` compression + `ETag`/`304` + `Cache-Control: no-store` (~80% smaller LAN transfer), Live Coach background pre-warming (`coach_lanes`) + 3-worker parallel review pool (~2× faster post-game analysis), `POST /ext_import_cancel` with job TTL eviction, strict HTTP `Content-Length` / `413` handling, `handlab.shanten()` accuracy + cache key isolation, non-blocking PxR worker shutdown, and virtual network adapter filtering in `mobile.py`.

### Local MCP Server (`queyan_mcp.py` & `MCP.md`)
- Expanded to **9 strictly read-only tools**: added `batch_mutate_and_eval` (multi-scenario parameter sweeps & flip-point detection), `get_career_stats` (exact client-parity agreement/blunder/category/trend stats), `find_decisions` (6 targeted discovery modes), and `export_tenhou6` (full or single-hand export + viewer URL).
- Upgraded `inspect_decision` (shanten, ukeire, genbutsu safe tiles, dual-stage riichi scoring, instant inspection of `skip=True` frames without unnecessary live eval), `mutate_and_eval` (honba, kyotaku, dora, round, turn, draw, forced call), `create_custom_position` (incoming Ron, furiten, `kakan` variants), 40–45× faster in-memory mtime caching (strictly read-only, zero sidecar writes), and dual stdio framing (NDJSON & `Content-Length`).

### Windows Desktop App & Automated Tests (`Queyan.cs`, `desktop.js`, `desktop_worker.py`, `build_desktop.py`, `tests/`)
- **Desktop Shell**: Attached a Windows Job Object (`KILL_ON_JOB_CLOSE`) to eliminate orphan Python/PxR processes, added multi-monitor-clamped window bounds memory, `F11` fullscreen, `Ctrl+Shift+R` hard reload, automatic upgrade UI cache busting, rotated `desktop.log`, IPC request timeouts, and pre-flight privacy/integrity packaging checks (`--preflight-only`).
- **Automated Regression Suite (`tests/`)**: Added 67+ automated `unittest` regression tests covering core gameplay, parallel pools & agreement math, Tenhou/6 codecs & unclaimed `kyotaku`, HandLab & PxR, vault sidecar/HTTP gzip+security, all 9 MCP tools, and repository privacy invariants.

---

## `v0.3.0`

- **External Log Import & `tenhou/6` JSON Export**: Added 4-player import for Tenhou URLs, `tenhou/6` JSON (including Majsoul exported logs), Tenhou `.mjlog` XML, and MJAI JSONL with seat perspective picker, automatic Miai A/B/C + background PxR analysis, origin filters (`All / Queyan only / External logs`), career stat isolation, and one-click `tenhou/6` JSON export/copy.
- **Live Coach (`局内学习`), Opponent Presets & 4-Step Speed**: Added unsaved real-time multi-AI coaching mode, 4 opponent table presets (`ABC`, `AAA`, `BBB`, `CCC`), 4-tier speed selector (`Slow / Medium / Fast / Turbo`), fixed hand anchor, version badge in Home & Settings, initial stdlib MCP server (`queyan_mcp.py`), and Windows WebView2 portable desktop build.
- **Native Windows PxR 7M v1.2 & Trilingual UI**: Shipped optional native Windows CPU PyTorch PxR 7M v1.2 fourth reviewer (no WSL), selectable model tracks across replay and stats, cumulative `1% / 5% / 10%` error thresholds, zh/en/ja localization, custom tablecloth import, and tile-atlas edge snapping fix (`4468213`).
