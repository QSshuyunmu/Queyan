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
- 第四栏只分析实战决策，显示合法动作概率。立直先合计再显示条件切牌。同牌手摸切合并，赤五独立。首选命中仅计有多个选择的第一阶段，跳过被截断的响应。不提供 Miai 的 pt、恶手或假设鸣牌后的追加分析。三家对手不变。更新后重启雀研，完局或打开历史时自动补算。
- PxR covers actual replay decisions. Riichi is grouped with conditional discards available. Identical discards merge, red fives stay distinct. Top-choice hits count non-forced first-stage decisions excluding interrupted responses. Miai losses, bad moves, hypothetical post-call analysis and opponents stay unchanged.
- 実戦の選択肢と確率を表示します。立直は宣言と宣言牌に分け、同一牌の手出しとツモ切りは合算し、赤牌は区別します。第一候補の的中率は複数の選択肢がある第1段階のみを対象とし、他家の鳴きなどで中断された応答は除きます。対戦相手、損失 pt、悪手判定、仮想の鳴き後の打牌解析は従来どおりです。
