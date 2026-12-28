# Queyan MCP Server (`queyan_mcp.py`)

`queyan_mcp.py` 是一个零第三方依赖（仅使用 Python 3.11 标准库）的本地 stdio MCP Server，兼容 MCP `2024-11-05` 与 `2025-03-26` 协议（自动识别标准换行 NDJSON 与 `Content-Length` 两种 stdio 帧格式，并将模块日志严格隔离至 `stderr`，避免污染 JSON-RPC 输出流）。

让支持 MCP 的 AI 客户端（**Claude Desktop**、**Cursor**、**Codex**、**Antigravity** 等）可以直接读取雀研牌谱（含导入的天凤 / 雀魂 / MJAI 外部牌谱）与个人标记、汇总生涯与分项统计、定向检索恶手或模型分歧、做单点或批量敏感度改谱，或从零构造自定义局面并实时调用本地 Miai A/B/C 与 PxR 评估。

全程对 `records/` 与 `study/` **严格只读**（所有工具均声明 `readOnlyHint: true`），不会争抢 `.queyan.lock`，可以与运行中的雀研桌面版或网页版同时使用。

---

## 全部 9 个工具一览

| 工具名 | 用途 | 典型场景 |
| --- | --- | --- |
| `list_records` | 列出已完成牌谱（支持 `origin`、`only_marked`、分页） | 浏览近期对局、定位导入的雀魂/天凤对局与笔记数 |
| `list_marked_decisions` | 汇总 `study/` 中的星标、待讨论、标记与个人笔记 | 快速拉取本人的复习夹与历史复盘疑问 |
| `inspect_decision` | 深度查看单手决策全貌（含向听、进张、现物、双阶段立直评分） | 逐手精讲、核对 Miai A/B/C 与 PxR 分歧、事后看暗手 |
| `mutate_and_eval` | 单点反事实改谱并实时重算（支持点差、本场、宝牌、局巡、换摸牌、强制鸣牌） | “如果这手落后 8000 点 / 换成南四局 / 摸到红 5s，AI 会改打什么？” |
| `batch_mutate_and_eval` | 单决策批量参数扫描（`sweep` 或自定义多场景 `scenarios`），返回对照表与拐点检测 | 一次调用扫出点差/本场/宝牌/巡目/摸牌变化下的策略翻转临界点 |
| `create_custom_position` | 用结构化 JSON 构造任意合法日麻局面并即时评估 | 复现书籍何切、实战记忆手牌或特定鸣牌响应 |
| `get_career_stats` | 汇总生涯与模型评估指标（按口径精确计算，含分项与前后半程趋势） | 诊断近期一致率、恶手率、立直/鸣牌/攻防短板 |
| `find_decisions` | 跨牌谱条件检索恶手、高损失、Miai A/B/C 内部分歧、Miai vs PxR 分歧、对立直攻防 | 批量挖掘最具教学价值的复盘题目 |
| `export_tenhou6` | 导出整场或单局（`hand_index`）的标准 Tenhou/6 JSON 与可选天凤查看器链接 | 分享单局牌谱到天凤/6 或外部复盘工具 |

---

## 工具参数详解

### 1. `list_records`
按时间倒序列出已完成半庄，返回 `id`、`origin`（`queyan`/`tenhou`/`mjsoul`/`mjai`）、`rule`（`tenhou`/`mjsoul`）、`players`、`rank`、`score`、`bots`、`hands`、`frames`、`marked`/`stars`/`todos`/`notes`、`pxr_cached`。

- `limit`（int，默认 `20`，范围 `1..200`）
- `offset`（int，默认 `0`）
- `origin`（`"all"` | `"queyan"` | `"tenhou"` | `"mjsoul"` | `"mjai"`，默认 `"all"`）
- `only_marked`（bool，默认 `false`）：仅列出含标记或笔记的牌谱

### 2. `list_marked_decisions`
汇总 `study/` 目录中的星标（`star`）、待讨论（`todo`）、旧版标记（`mark`，自动按 `seq` 映射为精确 `frame_index`）与笔记（`notes`），并附带该手 Miai C 与 PxR 的简要判定。

- `match_id`（string，可选）：12 位十六进制牌谱 ID
- `include_notes`（bool，默认 `true`）
- `flag`（`"star"` | `"todo"` | `"mark"` | `"notes"`，可选）
- `limit`（int，默认 `100`）、`offset`（int，默认 `0`）

### 3. `inspect_decision`
返回某场指定 `frame_index` 的完整可见信息与模型评估：
- **局面与牌效**：`round_wind`、`kyoku`、`seat_wind`、`my_rank`、`score_diffs_from_self`、`dora_indicators` 与自动换算好的真实宝牌 `dora_tiles` 及手牌宝牌计数 `dora_count`、`visible_remaining`（34 种牌剩余可见枚数）、`hand_analysis`（向听数、每一候选切牌的向听变化、有效进张列表、听牌振听判定）、`rivers_readable`（含对立直他家的精确现物 `genbutsu_safe_in_hand`）、`melds_readable`。
- **精确评测**：`evaluation` 包含主阶段 `stage1` 与立直切牌二阶段 `stage2_riichi_discard`，提供各模型一致率、首选命中、1%/5%/10% 恶手标记、pt 损失、`miai_internal_split` 与 `miai_vs_pxr_split`。

参数：
- `match_id`（必填，string）
- `frame_index`（必填，int）
- `tracks`（string，默认 `"ABCP"`，不区分大小写）
- `include_open_hands`（bool，默认 `false`）：是否附带四家暗手用于事后复盘
- `live_eval`（bool，默认 `false`）：是否跳过缓存强制实时重算

### 4. `mutate_and_eval`
从历史决策帧出发做反事实改谱（自动继承该谱的 `tenhou` / `mjsoul` 规则，并自动校正手内已扣立直棒与改摸牌后的合法动作集合）：

- `match_id`（必填）、`frame_index`（必填）
- `score_overrides`（int[4]，可选）：自家视角的 4 家当前分数
- `score_deltas`（int 或 int[4]，可选）：自家分数增量或 4 家分数增量
- `honba`（int，可选）：覆盖本场数
- `kyotaku`（int，可选）：覆盖当前场上供托棒总数
- `dora_marker`（string，可选）或 `dora_indicators`（string[]，可选）：覆盖宝牌指示牌
- `round_wind`（`"E"`/`"S"`/`"W"`/`"N"`，可选）、`kyoku`（`1..4`，可选）：覆盖场风与局数
- `turn`（`1..18`，可选）：通过中性无冲突巡目增删调整当前巡目与牌山剩余枚数
- `replace_draw`（string，可选）：替换当前自摸牌（如 `"5sr"`、`"0s"`、`"P"`、`"5z"`）
- `force_call`（string，可选）：强制执行合法吃/碰（如 `"pon:4m,4m"`、`"chi:6p,7p"`）后评估后续切牌
- `tracks`（string，默认 `"ABCP"`）
- `compare_baseline`（bool，默认 `true`）：自动对比原决策首选并标注 `top_pick_flips`

### 5. `batch_mutate_and_eval`
围绕同一基准决策批量执行敏感度实验（最多 24 个场景；Miai A/B/C 并行计算，PxR 单次批量推理），返回紧凑对照表 `summary_table`、策略翻转标记 `flipped_vs_baseline` 以及可选的 `focus_actions` 曲线数据。

- `match_id`（必填）、`frame_index`（必填）
- `sweep`（object，可选）：单参数快捷扫描 `{ "param": ..., "values": [...] }`，支持：
  - `self_score_delta`（例：`[-12000, -6000, 0, 6000, 12000]`）
  - `score_overrides`（例：`[[15000,35000,25000,25000], [35000,15000,25000,25000]]`）
  - `honba`（例：`[0, 1, 2, 3]`）
  - `kyotaku`（例：`[0, 1, 2, 3]`）
  - `dora_marker`（例：`["1m", "4p", "8s", "E"]`）
  - `replace_draw`（例：`["5mr", "5m", "7p", "C"]`）
  - `turn`（例：`[4, 8, 12, 15]`）
  - `round`（例：`["E1", "E4", "S1", "S4"]`）
  - `force_call`（例：`["chi:6p,7p", "pon:4m,4m"]`）
- `scenarios`（object[]，可选）：自定义复合场景列表，每项可包含 `label` 与任意 `mutate_and_eval` 改动字段
- `focus_actions`（string[]，可选）：重点追踪的动作（如 `["reach", "dahai:7p:0"]`），在每个场景输出其概率与 pt 差
- `include_baseline`（bool，默认 `true`）、`tracks`（默认 `"ABCP"`）、`top_k`（默认 `3`）

### 6. `create_custom_position`
用结构化 JSON 从零构造任意合法日麻局面，自动校验 4 枚上限与赤宝牌唯一性、补全 13 张起手结构、计算向听/有效进张/听牌，并实时评估：

- `hand`（必填，string[]）：支持 `1m..9m`/`0m`/`5mr` 与 `1z..7z`/`ESWNPFC`
- `drawn`（string，可选）：显式自摸牌
- `round_wind`（默认 `"E"`）、`kyoku`（默认 `1`）、`honba`（默认 `0`）、`kyotaku`（默认 `0`）
- `seat`（`0..3`，默认 `0`）、`dealer`（自家相对庄家 `0..3`，默认 `0`）
- `scores`（int[4]，自家视角当前分数，默认 `[25000, 25000, 25000, 25000]`）
- `dora_markers`（string[]）或 `dora_marker`（string）
- `discards`（4 家河牌列表，末尾加 `*` 表示立直宣言牌）、`melds`（4 家副露列表，支持 `chi`/`pon`/`daiminkan`/`ankan`/`kakan`；`kakan` 同时兼容 MJAI 写法 `{type:"kakan", pai:"E", consumed:["E","E","E"]}` 与雀研写法 `{type:"kakan", pai:"E", consumed:["E","E"], added:"E"}`）、`riichi`（bool[4]）
- `incoming`（`{ "from": 1|2|3, "pai": "8p" }`，可选）：构造他家舍牌响应局面（自动检测合法荣和 `hora`、碰、大明杠与吃，并遵循自家河振听判定）
- `tracks`（默认 `"ABCP"`）

### 7. `get_career_stats`
按与雀研客户端完全一致的口径统计生涯数据与模型评分，含 `agreement_rate`、`top_pick_rate`、`blunder_1pct_rate` / `5pct` / `10pct`、`mean_pt_loss`、`blunder_loss_per_game`、分类拆分（`riichi`、`call`、`push_fold`、`discard`、`hora` 以及雀研原生 6 分类）与前半程/后半程趋势变化（`trend_second_vs_first_half`）。

- `origin`（`"all"` | `"queyan"` | `"tenhou"` | `"mjsoul"` | `"mjai"`，默认 `"all"`）
- `model`（`"ALL"` 或 `ABCP` 子集，默认 `"ABCP"`）
- `last_n`（int，可选）：仅统计最近 N 场匹配对局
- `manual_only`（bool，默认 `false`）：仅统计手动输入决策（排除自动摸切/自动跳过）
- `include_game_stats`（bool，默认 `true`）：附带均顺、顺位分布、和了率、放铳率、立直率、副露率、平均打点/铳点、最长连续避四等生涯指标

### 8. `find_decisions`
跨牌谱定向检索高价值学习局面：

- `mode`（默认 `"blunders"`）：
  - `"blunders"`：实打概率低于 `max_prob`（默认 `0.01`）的恶手
  - `"high_loss"`：pt 损失 `>= min_pt_loss`（默认 `0.5`）的高损失手
  - `"miai_split"`：Miai A / B / C 首选意见不一致（例如追一位的 A 与避四位的 C 产生分歧；可设 `require_a_vs_c: true`）
  - `"miai_vs_pxr"`：Miai 与 PxR 首选不一致的策略分歧手
  - `"push_fold"`：面对至少一家立直的攻防决策
  - `"all"`：按其他筛选条件列出决策
- 常用筛选：`match_id`、`origin`、`model`（`A`/`B`/`C`/`P`/`ANY`）、`category`、`max_prob`、`min_pt_loss`、`require_a_vs_c`、`manual_only`、`last_n_games`、`sort_by`（`pt_loss`/`lowest_prob`/`split_gap`/`newest`）、`limit`（`1..100`）、`offset`。

### 9. `export_tenhou6`
导出完整半庄或单小局为标准 Tenhou/6 JSON：

- `match_id`（必填，string）
- `hand_index`（int，可选）：`0`-based 局序号；省略则导出整场，传入则导出合法的单局 Tenhou/6 JSON
- `include_url`（bool，默认 `false`）：附带可直接打开的 `https://tenhou.net/6/#json=...` 链接
- `as_string`（bool，默认 `false`）：以紧凑 JSON 字符串形式返回在 `tenhou6_json` 字段中

---

## 评分口径说明

- **一致率（`agreement_rate`）**：逐步计算 `p[played] / max(p)` 后按可判步数平均（与雀研桌面/网页端完全一致）。
- **首选命中率（`top_pick_rate`）**：`p[played] == max(p)`（并列第一均计为命中）。
- **恶手率（`1%` / `5%` / `10%`）**：分别按 `p[played] < 0.01`、`< 0.05`、`< 0.10` 独立累计。
- **立直双阶段拆分**：当实打为 `reach_dahai:*` 时，第一阶段将所有立直切牌聚合为 `reach` 判断“是否立直”，第二阶段仅在 `reach_dahai:*` 内部条件归一化判断“立直切哪张”。
- **Miai A / B / C 风格差异**：Miai A 偏追高顺位（激进），Miai B 均衡，Miai C 偏天凤段位避四（稳健）；PxR 7M v1.2 提供纯策略概率（同牌手摸切合并，无 pt 值）。

---

## 示例提问（可直接发给 AI 客户端）

1. **生涯体检**：
   > 用 `get_career_stats` 看看我最近 30 场（`manual_only=true`）在 Miai C 和 PxR 下的表现，按 `riichi`、`call`、`push_fold`、`discard` 找出我失分最多的薄弱项。
2. **恶手精讲**：
   > 用 `find_decisions(mode="blunders", last_n_games=10, limit=5)` 找出我最近 10 场损失最大的 5 个恶手，逐个调用 `inspect_decision` 结合向听、有效进张和现物给我讲清楚为什么错了。
3. **顺位/点差敏感度研究**：
   > 对 `match_id="..."` 的第 `42` 手调用 `batch_mutate_and_eval`，把 `self_score_delta` 从 `-12000` 到 `+12000` 每 4000 点扫一遍，同时追踪 `focus_actions=["reach", "dahai:7p:0"]`，告诉我立直与默听翻转的精确临界点。
4. **Miai vs PxR 模型对比**：
   > 用 `find_decisions(mode="miai_vs_pxr", limit=10)` 找出 Miai C 和 PxR 分歧最大的 10 手，总结这两种风格在副露和攻防上有什么系统性差异。
5. **分享单局牌谱**：
   > 把 `match_id="..."` 的第 5 局用 `export_tenhou6(hand_index=4, include_url=true)` 导出成天凤/6 链接。

---

## 客户端接入配置

可通过以下方式指定路径（按优先级从高到低）：
1. 命令行参数 `--records <path>`
2. 环境变量 `DOJO_SAVE`（默认自动使用 `%LOCALAPPDATA%\Queyan\records`）
3. 环境变量 `DOJO_MIKIRI`（指定 `.runtime` 目录，默认读取与 `queyan_mcp.py` 同级的 `.runtime`）
4. 环境变量 `OMP_NUM_THREADS=1`（默认已由脚本自动设置，避免推理抢占多核）

### Claude Desktop（`claude_desktop_config.json`）

桌面版直接复用内置 Python：
```json
{
  "mcpServers": {
    "queyan": {
      "command": "C:\\path\\to\\Queyan-Desktop\\python\\python.exe",
      "args": [
        "-B",
        "C:\\path\\to\\Queyan-Desktop\\queyan_mcp.py",
        "--records",
        "C:\\path\\to\\Queyan\\records"
      ],
      "env": {
        "OMP_NUM_THREADS": "1"
      }
    }
  }
}
```

### Cursor（`.cursor/mcp.json` 或全局 MCP 设置）

源码 / `.venv` 版示例：
```json
{
  "mcpServers": {
    "queyan": {
      "command": "C:\\path\\to\\Queyan\\.venv\\Scripts\\python.exe",
      "args": ["-B", "C:\\path\\to\\Queyan\\queyan_mcp.py"],
      "env": {
        "DOJO_SAVE": "C:\\path\\to\\Queyan\\records",
        "DOJO_MIKIRI": "C:\\path\\to\\Queyan\\.runtime",
        "OMP_NUM_THREADS": "1"
      }
    }
  }
}
```

### Codex（`~/.codex/config.toml`）

```toml
[mcp_servers.queyan]
command = "C:\\path\\to\\Queyan-Desktop\\python\\python.exe"
args = ["-B", "C:\\path\\to\\Queyan-Desktop\\queyan_mcp.py"]

[mcp_servers.queyan.env]
DOJO_SAVE = "C:\\path\\to\\Queyan\\records"
OMP_NUM_THREADS = "1"
```

### Antigravity（`mcp_config.json`）

```json
{
  "mcpServers": {
    "queyan": {
      "command": "C:\\path\\to\\Queyan-Desktop\\python\\python.exe",
      "args": ["-B", "C:\\path\\to\\Queyan-Desktop\\queyan_mcp.py"],
      "env": {
        "DOJO_SAVE": "C:\\path\\to\\Queyan\\records",
        "OMP_NUM_THREADS": "1"
      }
    }
  }
}
```
