# 雀研 · Queyan for Windows x64

解压整个文件夹，双击 Queyan.exe。请保留同目录下的文件。需要 Microsoft Edge WebView2 Runtime。电脑上不必另装 Python 或启动本地服务器。退出时关闭窗口即可。默认牌谱位于 %LOCALAPPDATA%\Queyan\records。网页版和桌面版不能同时操作同一份存档。语言、桌布等界面偏好按窗口环境分别保存。手机连接请使用原网页版。

Extract the entire folder and open Queyan.exe. Keep the supporting files together. Requires Microsoft Edge WebView2 Runtime. No Python installation or local server is needed. Close the window to quit. Records default to %LOCALAPPDATA%\Queyan\records. Use only one client per save folder. Browser preferences and custom cloths are separate. Phone access requires the web edition.

フォルダー全体を展開し、Queyan.exe を起動してください。Microsoft Edge WebView2 Runtime が必要です。Python の別途インストールやサーバーの起動は不要です。ウィンドウを閉じると終了します。標準の牌譜保存先は %LOCALAPPDATA%\Queyan\records です。同じ保存先を同時に開かないでください。画面設定と卓マットはブラウザ版と別に保存します。スマホ接続にはブラウザ版をご利用ください。

## Build from source

On Windows x64 run setup.cmd once, then run py -3.11 build_desktop.py. The build uses the .NET Framework C# compiler, a pinned WebView2 SDK and the Python embeddable distribution. Distribute the complete build/app folder with notices, not the build cache or test output.

## Credits

Miai Mahjong by nanomena · https://riichi.miai.moe/ . Independent application. Unmodified weights under Miai Model License 1.0 (.runtime/weights/MODEL-LICENSE.txt). Mikiri license in .runtime/bin/LICENSE. See LICENSE and CREDITS.txt for Queyan, Three.js and tile artwork. WebView2 SDK license in WebView2-LICENSE.txt. Python license in python/LICENSE.txt. NumPy and RiichiEnv licenses and notices are included under python/*.dist-info/.
