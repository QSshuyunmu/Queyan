# PxR · 第四复盘模型 / Fourth reviewer / 4つ目の解析モデル

[pxr-mahjong v1.0.1](https://github.com/ShintaroMinami/pxr-mahjong/tree/v1.0.1) · pxr_7M_v1.2 · © 2026 Shintaro Minami.
[Model weights / 权重 / モデルの重み — CC BY-NC 4.0](https://github.com/ShintaroMinami/pxr-mahjong/blob/v1.0.1/LICENSE-WEIGHTS).
[License terms](https://creativecommons.org/licenses/by-nc/4.0/). Upstream code is MIT. Weights are downloaded separately without modification.

## Windows x64 · Python 3.11

运行 `setup.cmd`，阅读许可并选 Y。联网安装后重启雀研，默认显示 Miai A/B/C 和 PxR。复盘与成长记录共用模型选择，可多选、只看 PxR 或恢复全部。选择只影响显示、筛选与统计，后台仍保留完整解析，切换无需重新打牌。旧用户可直接重跑安装。无需 WSL，旧 WSL 配置在原生安装成功后切换。只使用 Miai 可选 N。以下命令依次为单独安装、批量补算、关闭后续计算并保留缓存。

Run `setup.cmd`, read the license and choose Y. Restart after installation. By default you get Miai A/B/C and PxR. Reviews and stats share the selection. Mix models or choose PxR only. Filters and statistics follow your selection while all results remain cached. Rerun setup to upgrade from WSL. Choose N to skip installation. The commands below install PxR separately, backfill archived games and disable future jobs while retaining cached results, respectively.

`setup.cmd` でライセンスを確認して Y を選び、インストール後に再起動します。初期設定は Miai A/B/C と PxR です。解析と成績画面で選択を共有し、PxR のみの表示も可能です。全モデルの解析結果は保持されます。WSL 版からの更新も同じ手順です。N で導入をスキップできます。以下は順に単独インストール、過去の対局の一括解析、キャッシュを残して自動解析を停止するコマンドです。

~~~powershell
py -3.11 setup_pxr.py --accept-cc-by-nc
py -3.11 pxr_review.py
py -3.11 setup_pxr.py --disable
~~~

- Windows cache under `%LOCALAPPDATA%/Queyan/records/pxr-7m-v1.2-api1.0.1-r1` (or `DOJO_SAVE`). Native CPU PyTorch and weights live in `%LOCALAPPDATA%/Queyan/pxr-win-101`. SHA256 `4a1245db306cc0b650e9608cbb4c304ef03dde72ecaa6dfb708b65a0fb747924`. Replays stay on your machine. The Windows bundle includes inference modules from the linked upstream tag and the Rust extension built with Python 3.11 x64, Cargo release, extension-module feature and [yamawake](https://github.com/ShintaroMinami/yamawake-mahjong-arena/tree/bfc2fb8ad21f0811728175e1cfddab602e638ce3). See `licenses/` inside `pxr-win311.zip` for component licenses. No weights are bundled.
- 性能与优先级：局内学习与复盘鸣牌续打的实时请求优先于后台整场补算执行；后台按小局分段释放，避免卡顿。可通过环境变量 `PXR_THREADS`（或 `OMP_NUM_THREADS`，1–4，默认 2）控制推理线程数。原生子进程受 Windows Job Object 托管，关闭雀研时自动退出不残留后台进程；如遇异常，请查看 `%LOCALAPPDATA%/Queyan/pxr-win-101/inference.log`，必要时重跑 `py -3.11 setup_pxr.py --accept-cc-by-nc` 修复环境。
- Priority & troubleshooting: Interactive queries (Live Coach and replay call continuations) preempt background full-match reviews, which yield between hands. Set `PXR_THREADS` (or `OMP_NUM_THREADS`, 1–4, default 2) to tune CPU threads. The native worker is bound to a Windows Job Object and shuts down cleanly with Queyan. For diagnostics, inspect `%LOCALAPPDATA%/Queyan/pxr-win-101/inference.log`; rerun `py -3.11 setup_pxr.py --accept-cc-by-nc` to repair weights or packages.
- 優先度とトラブルシューティング：局内学習や鳴き後の打牌予測はバックグラウンド解析より優先され、バックグラウンド処理は局単位で譲ります。CPU スレッド数は `PXR_THREADS`（または `OMP_NUM_THREADS`、1〜4、既定 2）で調整できます。ワーカーは Windows Job Object で管理され、終了時に自動停止します。エラー時は `%LOCALAPPDATA%/Queyan/pxr-win-101/inference.log` を確認し、必要に応じて `py -3.11 setup_pxr.py --accept-cc-by-nc` を再実行してください。
- 一致率取实打概率与首选概率之比的逐步平均。并列首选都算命中。实打概率低于 1% 计为恶手。立直与立直切牌分步统计，强制和受阻步骤不计。同牌手摸切合并，赤五独立。PxR 不提供 pt，按实打概率升序复习。1%、5%、10% 三档均严格低于阈值，累计统计，不可相加。仅分析实战决策，三家对手不变。
- Agreement averages played probability divided by the maximum. Ties count as hits. Played probability below 1% counts as an error. Riichi and its conditional discard are scored separately. Forced and interrupted decisions are excluded. Identical discards merge, red fives stay distinct. PxR lists the least likely plays first without pt estimates. The 1%, 5% and 10% rates use strict, cumulative thresholds. Only actual decisions are scored. Opponents are unchanged.
- 一致率は実打確率を最高確率で割った値の平均です。同率首位も的中とし、実打確率1%未満を悪手とします。立直と宣言牌を別々に集計し、強制・中断された選択は除外します。同一牌の手出しとツモ切りは合算し、赤牌は区別します。PxR は pt の推定を行わず、実打確率の低い順に並べます。1%、5%、10%の各閾値未満を累計し、各区分は重複します。実戦の判断のみを対象とし、対戦相手は従来どおりです。
