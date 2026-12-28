# 雀研 · Queyan for Windows x64

解压整个文件夹，双击 `Queyan.exe`。请保留同目录下的所有支持文件。需要 Microsoft Edge WebView2 Runtime。电脑上不必另装 Python 或启动本地服务器。窗口大小与位置会自动记忆（多显示器断开时自动归位到可见屏幕）；按 `F11` 可切换全屏，按 `Ctrl+Shift+R` 可强制清缓存刷新。版本升级后会自动刷新界面缓存，不会清除本地设置与自定义桌布。退出时关闭窗口即可，后台引擎与复盘子进程会自动清理。默认牌谱位于 `%LOCALAPPDATA%\Queyan\records`，运行日志位于 `%LOCALAPPDATA%\Queyan\desktop.log`（自动按大小轮转）。网页版和桌面版不能同时操作同一份存档。语言、桌布等界面偏好按窗口环境分别保存。手机连接请使用原网页版。

Extract the entire folder and open `Queyan.exe`. Keep all supporting files together. Requires Microsoft Edge WebView2 Runtime. No Python installation or local server is needed. Window size and position are remembered across restarts (safely clamped onto visible monitors if a display is disconnected); press `F11` to toggle fullscreen and `Ctrl+Shift+R` for a cache-bypassing hard reload. Upgrades automatically refresh the WebView2 disk cache while keeping local preferences and custom cloths intact. Close the window to quit—the backend worker and any child reviewer processes are cleaned up automatically. Records default to `%LOCALAPPDATA%\Queyan\records` and rotated logs are written to `%LOCALAPPDATA%\Queyan\desktop.log`. Use only one client per save folder. Browser preferences and custom cloths are separate. Phone access requires the web edition.

フォルダー全体を展開し、`Queyan.exe` を起動してください。同梱ファイルを同じフォルダーに保持してください。Microsoft Edge WebView2 Runtime が必要です。Python の別途インストールやサーバーの起動は不要です。ウィンドウの位置・サイズは自動保存されます（外部モニター切断時は表示可能領域へ自動補正）。`F11` でフルスクリーン切替、`Ctrl+Shift+R` でキャッシュを無視した強制再読み込みができます。バージョン更新時はローカル設定や卓マットを保持したまま表示キャッシュのみ自動更新します。ウィンドウを閉じると終了し、バックグラウンドの解析プロセスも自動終了します。標準の牌譜保存先は `%LOCALAPPDATA%\Queyan\records`、自動ローテーション対応ログは `%LOCALAPPDATA%\Queyan\desktop.log` です。同じ保存先を同時に開かないでください。画面設定と卓マットはブラウザ版と別に保存します。スマホ接続にはブラウザ版をご利用ください。

## Build from source

On Windows x64, run `setup.cmd` once, then run `py -3.11 build_desktop.py`. Before packaging, `build_desktop.py` runs an automatic privacy and integrity pre-flight check (you can also run `py -3.11 build_desktop.py --preflight-only`). The build uses the .NET Framework C# compiler, a pinned WebView2 SDK, and the Python embeddable distribution. Distribute the complete `build/app` folder with notices, not the build cache or test output.

## Credits

Miai Mahjong by nanomena · https://riichi.miai.moe/ . Independent application. Unmodified weights under Miai Model License 1.0 (`.runtime/weights/MODEL-LICENSE.txt`). Mikiri license in `.runtime/bin/LICENSE`. See `LICENSE` and `CREDITS.txt` for Queyan, Three.js and tile artwork. WebView2 SDK license in `WebView2-LICENSE.txt`. Python license in `python/LICENSE.txt`. NumPy and RiichiEnv licenses and notices are included under `python/*.dist-info/`.
