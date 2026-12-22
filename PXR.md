# PxR · 第四复盘模型 / Fourth reviewer / 4つ目の解析モデル

[pxr-mahjong v1.0.1](https://github.com/ShintaroMinami/pxr-mahjong/tree/v1.0.1) · pxr_7M_v1.2 · © 2026 Shintaro Minami.
[Model weights / 权重 / モデルの重み — CC BY-NC 4.0](https://github.com/ShintaroMinami/pxr-mahjong/blob/v1.0.1/LICENSE-WEIGHTS).
[License terms](https://creativecommons.org/licenses/by-nc/4.0/). Upstream code is MIT. Weights are downloaded separately without modification.

## Windows x64 · WSL2

先安装雀研。需要默认 WSL2 发行版中有 bash、python3、网络和可用的 Windows 盘挂载，已测试 Ubuntu 22.04。仅供非商业用途。阅读并接受权重许可后，在雀研项目目录执行第一行。第二行可选，一次补算所有已完成的本地牌谱。第三行关闭后续计算并保留缓存。

Install Queyan first. Use an x64 WSL2 default distro with bash, python3, internet access and mounted Windows drives (tested on Ubuntu 22.04). Non-commercial use only. After accepting the weight license, run the first command in the project folder. The second optionally backfills completed games. The third disables future jobs and keeps cached reviews.

雀研の導入後、既定の WSL2 環境に bash、python3、ネット接続、Windows ドライブのマウントが必要です。非営利利用限定。ライセンスに同意した場合のみプロジェクト内で1行目を実行してください。2行目は過去の対局の一括解析、3行目はキャッシュを残して自動解析を停止します。

~~~powershell
py -3.11 setup_pxr.py --accept-cc-by-nc
py -3.11 pxr_review.py
py -3.11 setup_pxr.py --disable
~~~

- Windows cache under %LOCALAPPDATA%/Queyan/records/pxr-7m-v1.2-api1.0.1-r1 (or DOJO_SAVE). Separate Python 3.12, CPU PyTorch and verified weights in ~/.local/share/queyan-pxr inside WSL. SHA256 4a1245db306cc0b650e9608cbb4c304ef03dde72ecaa6dfb708b65a0fb747924. No replay upload. Restart Queyan after updating. Missing results are computed locally on game completion or opening a saved replay.
- 一致率取实打概率与首选概率之比的逐步平均。并列首选都算命中。实打概率低于 1% 计为恶手。立直与立直切牌分步统计，强制和受阻步骤不计。同牌手摸切合并，赤五独立。PxR 不提供 pt，按实打概率升序复习。1%、5%、10% 三档均严格低于阈值，累计统计，不可相加。仅分析实战决策，三家对手不变。
- Agreement averages played probability divided by the maximum. Ties count as hits. Played probability below 1% counts as an error. Riichi and its conditional discard are scored separately. Forced and interrupted decisions are excluded. Identical discards merge, red fives stay distinct. PxR lists the least likely plays first without pt estimates. The 1%, 5% and 10% rates use strict, cumulative thresholds. Only actual decisions are scored. Opponents are unchanged.
- 一致率は実打確率を最高確率で割った値の平均です。同率首位も的中とし、実打確率1%未満を悪手とします。立直と宣言牌を別々に集計し、強制・中断された選択は除外します。同一牌の手出しとツモ切りは合算し、赤牌は区別します。PxR は pt の推定を行わず、実打確率の低い順に並べます。1%、5%、10%の各閾値未満を累計し、各区分は重複します。実戦の判断のみを対象とし、対戦相手は従来どおりです。
