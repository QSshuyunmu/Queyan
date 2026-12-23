# Queyan MCP Server (`queyan_mcp.py`)

`queyan_mcp.py` 是一个零第三方依赖（仅用 Python 3.11 标准库）的本地 stdio MCP Server，让支持 MCP 的 AI 客户端（Codex、Claude Desktop、Cursor、Antigravity 等）可以直接读取雀研牌谱与本人标记、做改谱反事实验证，或直接生成自定义局面并实时调用本地 Miai A/B/C 与 PxR 评估。

全程对 `records/` 与 `study/` **只读**，不会争抢 `.queyan.lock`，可以与运行中的雀研桌面版/网页版同时使用。

## 提供工具

1. **`list_records`**：按时间倒序列出已完成半庄（顺位、点数、对手阵容、标记数、笔记数）。
2. **`list_marked_decisions`**：汇总 `study/` 中的主动标记、星标、待讨论与笔记。
3. **`inspect_decision`**：读取指定对局某一决策帧的完整可见局面（手牌、四河、副露、宝牌、点差、巡目、向听/待牌、Miai A/B/C 与 PxR 分布；可选 `include_open_hands` 事后核对开手）。
4. **`mutate_and_eval`**：从历史决策帧出发做反事实改谱——支持 `score_overrides`（改/换点差）、`replace_draw`（换摸牌）、`force_call`（强制吃/碰后看切牌），并重算 Miai A/B/C 与 PxR。
5. **`create_custom_position`**：用结构化 JSON 直接构造任意合法日麻局面（手牌、局风本场、点差、宝牌、河牌、副露、立直、或他家舍牌 `incoming` 鸣牌响应），校验合法性并立即返回各模型评估结果。

## 客户端接入示例

### 网页/源码版（使用 `.venv`）
```json
{
  "mcpServers": {
    "queyan": {
      "command": "C:\\path\\to\\Queyan\\.venv\\Scripts\\python.exe",
      "args": ["-B", "C:\\path\\to\\Queyan\\queyan_mcp.py"]
    }
  }
}
```

### 桌面版（直接复用内置 Python，可选指定 `records` 目录）
```json
{
  "mcpServers": {
    "queyan": {
      "command": "C:\\path\\to\\Queyan-Desktop\\python\\python.exe",
      "args": [
        "-B",
        "C:\\path\\to\\Queyan-Desktop\\queyan_mcp.py",
        "--records",
        "C:\\path\\to\\records"
      ]
    }
  }
}
```

也可以通过环境变量 `DOJO_SAVE` 指定 `records` 路径，通过 `DOJO_MIKIRI` 指定 `.runtime` 目录（默认自动读取同级 `.runtime`）。
