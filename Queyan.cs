using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

static class NativeJob {
    const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;
    const int JobObjectExtendedLimitInformation = 9;
    const int SW_RESTORE = 9;

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_BASIC_LIMIT_INFORMATION {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IO_COUNTERS {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateJobObjectW(IntPtr lpJobAttributes, string lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool SetInformationJobObject(IntPtr hJob, int infoType, IntPtr lpJobObjectInfo, uint cbJobObjectInfoLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool CloseHandle(IntPtr hObject);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern IntPtr FindWindowW(string lpClassName, string lpWindowName);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool SetForegroundWindow(IntPtr hWnd);

    public static IntPtr CreateKillOnCloseJob() {
        IntPtr job = CreateJobObjectW(IntPtr.Zero, null);
        if (job == IntPtr.Zero) return IntPtr.Zero;
        var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        int size = Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
        IntPtr ptr = Marshal.AllocHGlobal(size);
        try {
            Marshal.StructureToPtr(info, ptr, false);
            if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, ptr, (uint)size)) {
                CloseHandle(job);
                return IntPtr.Zero;
            }
            return job;
        } finally {
            Marshal.FreeHGlobal(ptr);
        }
    }

    public static bool Attach(IntPtr job, Process process) {
        if (job == IntPtr.Zero || process == null) return false;
        try {
            if (process.HasExited) return false;
            return AssignProcessToJobObject(job, process.Handle);
        } catch {
            return false;
        }
    }

    public static void ActivateExisting(string windowTitle) {
        try {
            IntPtr hwnd = FindWindowW(null, windowTitle);
            if (hwnd != IntPtr.Zero) {
                if (IsIconic(hwnd)) ShowWindow(hwnd, SW_RESTORE);
                SetForegroundWindow(hwnd);
            }
        } catch {
        }
    }
}

class Queyan : Form {
    const string WindowTitle = "雀研 · Queyan";
    const string PageUrl = "https://queyan.invalid/live.html";
    const string WebView2DownloadUrl = "https://developer.microsoft.com/microsoft-edge/webview2/";
    const int DefaultWidth = 1350;
    const int DefaultHeight = 860;
    const int MinWidth = 850;
    const int MinHeight = 570;

    readonly WebView2 view = new WebView2();
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly string profile;
    readonly string logPath;
    readonly string boundsPath;
    readonly string fingerprintPath;
    readonly SemaphoreSlim send = new SemaphoreSlim(1, 1);
    readonly object stderrLock = new object();
    readonly StringBuilder stderrTail = new StringBuilder();
    readonly Stopwatch hotkeyClock = Stopwatch.StartNew();

    Process child;
    IntPtr jobHandle = IntPtr.Zero;
    bool closing;
    bool isFullScreen;
    bool startMaximized;
    FormWindowState priorState = FormWindowState.Normal;
    Rectangle savedNormalBounds;
    long lastHotkeyMs = -1000;

    public Queyan() {
        profile = ResolveProfileDir();
        logPath = ResolveLogPath();
        boundsPath = Path.Combine(profile, "window.cfg");
        fingerprintPath = Path.Combine(profile, "ui-fingerprint.txt");

        Text = WindowTitle;
        string iconPath = Path.Combine(root, "jade.ico");
        if (File.Exists(iconPath)) {
            try { Icon = new Icon(iconPath); } catch { }
        }
        MinimumSize = new Size(MinWidth, MinHeight);
        Size = new Size(DefaultWidth, DefaultHeight);
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(12, 26, 30);
        KeyPreview = true;

        RestoreWindowBounds();

        view.DefaultBackgroundColor = BackColor;
        view.Dock = DockStyle.Fill;
        view.KeyDown += OnWebViewKeyDown;
        Controls.Add(view);
    }

    string ResolveProfileDir() {
#if TEST
        return Path.Combine(root, "qa");
#else
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Queyan", "Desktop");
#endif
    }

    string ResolveLogPath() {
#if TEST
        return Path.Combine(root, "qa", "desktop.log");
#else
        string customSave = Environment.GetEnvironmentVariable("DOJO_SAVE");
        if (!string.IsNullOrWhiteSpace(customSave)) {
            try {
                string full = Path.GetFullPath(customSave.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar));
                string parent = Path.GetDirectoryName(full);
                if (!string.IsNullOrEmpty(parent)) return Path.Combine(parent, "desktop.log");
            } catch {
            }
        }
        return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Queyan", "desktop.log");
#endif
    }

    void RestoreWindowBounds() {
        savedNormalBounds = new Rectangle(0, 0, DefaultWidth, DefaultHeight);
        if (!File.Exists(boundsPath)) return;
        try {
            var values = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase);
            foreach (string rawLine in File.ReadAllLines(boundsPath, Encoding.UTF8)) {
                int idx = rawLine.IndexOf('=');
                if (idx <= 0) continue;
                string key = rawLine.Substring(0, idx).Trim();
                int val;
                if (int.TryParse(rawLine.Substring(idx + 1).Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out val)) {
                    values[key] = val;
                }
            }
            int x, y, w, h;
            if (!values.TryGetValue("x", out x) || !values.TryGetValue("y", out y) ||
                !values.TryGetValue("w", out w) || !values.TryGetValue("h", out h)) {
                return;
            }
            if (w < MinWidth || h < MinHeight || w > 16384 || h > 16384) return;

            var candidate = new Rectangle(x, y, w, h);
            Screen bestScreen = null;
            long bestArea = 0;
            foreach (Screen screen in Screen.AllScreens) {
                Rectangle inter = Rectangle.Intersect(candidate, screen.WorkingArea);
                if (!inter.IsEmpty) {
                    long area = (long)inter.Width * inter.Height;
                    if (area > bestArea) {
                        bestArea = area;
                        bestScreen = screen;
                    }
                }
            }

            Rectangle work;
            bool reCenter = false;
            if (bestScreen == null || bestArea < 120L * 80L) {
                work = Screen.PrimaryScreen.WorkingArea;
                reCenter = true;
            } else {
                work = bestScreen.WorkingArea;
            }

            int clampedW = Math.Min(w, work.Width);
            int clampedH = Math.Min(h, work.Height);
            if (work.Width >= MinWidth) clampedW = Math.Max(MinWidth, clampedW);
            if (work.Height >= MinHeight) clampedH = Math.Max(MinHeight, clampedH);

            int clampedX, clampedY;
            if (reCenter) {
                clampedX = work.Left + Math.Max(0, (work.Width - clampedW) / 2);
                clampedY = work.Top + Math.Max(0, (work.Height - clampedH) / 2);
            } else {
                clampedX = Math.Max(work.Left, Math.Min(x, work.Right - clampedW));
                clampedY = Math.Max(work.Top, Math.Min(y, work.Bottom - clampedH));
            }

            var finalRect = new Rectangle(clampedX, clampedY, clampedW, clampedH);
            StartPosition = FormStartPosition.Manual;
            Bounds = finalRect;
            savedNormalBounds = finalRect;

            int maxFlag;
            if (values.TryGetValue("max", out maxFlag) && maxFlag == 1) {
                startMaximized = true;
            }
        } catch {
        }
    }

    void SaveWindowBounds() {
        try {
            Directory.CreateDirectory(profile);
            Rectangle rect;
            bool maximized;
            if (isFullScreen) {
                rect = savedNormalBounds;
                maximized = priorState == FormWindowState.Maximized;
            } else if (WindowState == FormWindowState.Normal) {
                rect = Bounds;
                maximized = false;
            } else {
                rect = RestoreBounds.Width >= MinWidth && RestoreBounds.Height >= MinHeight ? RestoreBounds : savedNormalBounds;
                maximized = WindowState == FormWindowState.Maximized;
            }
            if (rect.Width < MinWidth || rect.Height < MinHeight) return;

            string content = string.Format(
                CultureInfo.InvariantCulture,
                "x={0}\ny={1}\nw={2}\nh={3}\nmax={4}\n",
                rect.X, rect.Y, rect.Width, rect.Height, maximized ? 1 : 0);
            string tmp = boundsPath + ".tmp";
            File.WriteAllText(tmp, content, Encoding.UTF8);
            File.Copy(tmp, boundsPath, true);
            try { File.Delete(tmp); } catch { }
        } catch {
        }
    }

    protected override void OnLoad(EventArgs e) {
        base.OnLoad(e);
        if (WindowState == FormWindowState.Normal) {
            savedNormalBounds = Bounds;
        }
        if (startMaximized) {
            WindowState = FormWindowState.Maximized;
        }
    }

    protected override void OnMove(EventArgs e) {
        base.OnMove(e);
        if (IsHandleCreated && !isFullScreen && WindowState == FormWindowState.Normal) {
            savedNormalBounds = Bounds;
        }
    }

    protected override void OnResize(EventArgs e) {
        base.OnResize(e);
        if (IsHandleCreated && !isFullScreen && WindowState == FormWindowState.Normal) {
            savedNormalBounds = Bounds;
        }
    }

    bool CheckHotkeyDebounce() {
        long now = hotkeyClock.ElapsedMilliseconds;
        if (now - lastHotkeyMs < 120) return false;
        lastHotkeyMs = now;
        return true;
    }

    void SetFullScreen(bool enable) {
        if (enable == isFullScreen) return;
        if (enable) {
            priorState = WindowState;
            if (WindowState == FormWindowState.Normal) savedNormalBounds = Bounds;
            isFullScreen = true;
            WindowState = FormWindowState.Normal;
            FormBorderStyle = FormBorderStyle.None;
            WindowState = FormWindowState.Maximized;
        } else {
            isFullScreen = false;
            FormWindowState target = priorState == FormWindowState.Minimized ? FormWindowState.Normal : priorState;
            WindowState = FormWindowState.Normal;
            FormBorderStyle = FormBorderStyle.Sizable;
            if (savedNormalBounds.Width >= MinWidth && savedNormalBounds.Height >= MinHeight) {
                Bounds = savedNormalBounds;
            }
            WindowState = target;
        }
    }

    void ToggleFullScreen() {
        if (!CheckHotkeyDebounce()) return;
        SetFullScreen(!isFullScreen);
    }

    async void HardReloadAsync() {
        if (!CheckHotkeyDebounce()) return;
        if (closing || view.CoreWebView2 == null) return;
        try {
            var web = view.CoreWebView2;
            if (web.Profile != null) {
                await web.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.DiskCache);
            }
            if (closing || view.CoreWebView2 == null) return;
            try {
                await web.CallDevToolsProtocolMethodAsync("Page.reload", "{\"ignoreCache\":true}");
            } catch {
                web.Reload();
            }
        } catch {
        }
    }

    void OnWebViewKeyDown(object sender, KeyEventArgs e) {
        if (e.KeyCode == Keys.F11 && e.Modifiers == Keys.None) {
            e.Handled = true;
            e.SuppressKeyPress = true;
            ToggleFullScreen();
        } else if (e.KeyCode == Keys.R && e.Control && e.Shift && !e.Alt) {
            e.Handled = true;
            e.SuppressKeyPress = true;
            HardReloadAsync();
        }
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData) {
        if (keyData == Keys.F11) {
            ToggleFullScreen();
            return true;
        }
        if (keyData == (Keys.Control | Keys.Shift | Keys.R)) {
            HardReloadAsync();
            return true;
        }
        return base.ProcessCmdKey(ref msg, keyData);
    }

    void AppendLogBestEffort(string text) {
        if (string.IsNullOrWhiteSpace(text)) return;
        try {
            string dir = Path.GetDirectoryName(logPath);
            if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
            string stamp = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture);
            File.AppendAllText(logPath, "[" + stamp + "] [Queyan.exe] " + text.TrimEnd() + Environment.NewLine, Encoding.UTF8);
        } catch {
        }
    }

    string CaptureStderrSnapshot() {
        lock (stderrLock) {
            return stderrTail.ToString().Trim();
        }
    }

    string ReadLogTail(int maxChars) {
        try {
            if (!File.Exists(logPath)) return "";
            using (var fs = new FileStream(logPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite)) {
                long start = Math.Max(0, fs.Length - maxChars * 2);
                fs.Seek(start, SeekOrigin.Begin);
                using (var sr = new StreamReader(fs, Encoding.UTF8, true)) {
                    string text = sr.ReadToEnd();
                    return text.Length > maxChars ? text.Substring(text.Length - maxChars) : text;
                }
            }
        } catch {
            return "";
        }
    }

    string ExtractLastMeaningfulLine(string text) {
        if (string.IsNullOrWhiteSpace(text)) return "";
        string[] lines = text.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
        for (int i = lines.Length - 1; i >= 0; i--) {
            string line = lines[i].Trim();
            if (line.Length > 0 && !line.StartsWith("[") && !line.StartsWith("File \"")) {
                return line.Length > 220 ? line.Substring(0, 220) + "..." : line;
            }
        }
        return lines.Length > 0 ? lines[lines.Length - 1].Trim() : "";
    }

    string BuildWorkerStoppedMessage() {
        string stderrText = CaptureStderrSnapshot();
        if (!string.IsNullOrEmpty(stderrText)) {
            AppendLogBestEffort("Worker stderr: " + stderrText);
        }
        string combined = stderrText + "\n" + ReadLogTail(4096);
        if (combined.IndexOf("Close the other Queyan window", StringComparison.OrdinalIgnoreCase) >= 0) {
            return "另一个雀研窗口（网页版或桌面版）正在使用当前牌谱目录。\n请先关闭它，再重新启动雀研。\n\nAnother Queyan window (web or desktop) is using this records folder.\nClose it first, then reopen Queyan.\n\nLog: " + logPath;
        }
        string cause = ExtractLastMeaningfulLine(stderrText);
        if (string.IsNullOrEmpty(cause)) cause = ExtractLastMeaningfulLine(ReadLogTail(4096));
        string detail = string.IsNullOrEmpty(cause) ? "" : ("\n\n原因 / Detail:\n" + cause);
        return "雀研后台引擎已停止运行。\nGame engine stopped unexpectedly." + detail + "\n\n日志路径 / Log file:\n" + logPath;
    }

    void NotifyWebWorkerExit(string errorText) {
        try {
            if (view.CoreWebView2 == null) return;
            string escaped = errorText
                .Replace("\\", "\\\\")
                .Replace("\"", "\\\"")
                .Replace("\r", " ")
                .Replace("\n", " ");
            view.CoreWebView2.PostWebMessageAsJson("[\"__fatal__\",503,{\"error\":\"" + escaped + "\"}]");
        } catch {
        }
    }

    void Fail(string msg) {
        if (closing) return;
        closing = true;
        AppendLogBestEffort("Fatal UI error: " + msg.Replace("\r\n", " | ").Replace("\n", " | "));
        MessageBox.Show(this, msg, Text, MessageBoxButtons.OK, MessageBoxIcon.Error);
        Close();
    }

    string ComputeUiFingerprint() {
        using (var sha = SHA256.Create()) {
            string[] files = {
                Path.Combine(root, "ui", "live.html"),
                Path.Combine(root, "ui", "three.min.js"),
                Path.Combine(root, "desktop_worker.py")
            };
            var sb = new StringBuilder();
            foreach (string f in files) {
                if (!File.Exists(f)) continue;
                byte[] hash = sha.ComputeHash(File.ReadAllBytes(f));
                sb.Append(Path.GetFileName(f)).Append('=').Append(BitConverter.ToString(hash).Replace("-", "")).Append('\n');
            }
            try {
                var exeInfo = new FileInfo(Application.ExecutablePath);
                sb.Append("exe=").Append(exeInfo.Length).Append(':').Append(exeInfo.LastWriteTimeUtc.Ticks).Append('\n');
            } catch {
            }
            return sb.ToString();
        }
    }

    async Task BustCacheOnUpgradeAsync(CoreWebView2 web) {
        try {
            string current = ComputeUiFingerprint();
            string previous = File.Exists(fingerprintPath) ? File.ReadAllText(fingerprintPath, Encoding.UTF8) : "";
            if (!string.Equals(current, previous, StringComparison.Ordinal)) {
                if (web.Profile != null) {
                    await web.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.DiskCache);
                }
                Directory.CreateDirectory(profile);
                File.WriteAllText(fingerprintPath, current, Encoding.UTF8);
            }
        } catch {
        }
    }

    bool CheckInstallFiles() {
        string[] required = {
            Path.Combine(root, "python", "python.exe"),
            Path.Combine(root, "desktop_worker.py"),
            Path.Combine(root, "ui", "live.html")
        };
        foreach (string path in required) {
            if (!File.Exists(path)) {
                Fail(
                    "找不到必需的运行文件，请完整解压整个文件夹，不要单独移动 Queyan.exe。\n" +
                    "Required runtime file is missing. Extract the full folder and keep Queyan.exe with its supporting files.\n\n" +
                    "Missing: " + path + "\n\nLog: " + logPath);
                return false;
            }
        }
        return true;
    }

    bool CheckWebView2Runtime() {
        try {
            string ver = CoreWebView2Environment.GetAvailableBrowserVersionString(null);
            if (!string.IsNullOrWhiteSpace(ver)) return true;
        } catch (WebView2RuntimeNotFoundException) {
        } catch {
        }
        Fail(
            "未检测到 Microsoft Edge WebView2 Runtime。\n请先安装 WebView2 Runtime 后再启动雀研。\n\n" +
            "Microsoft Edge WebView2 Runtime was not found.\nInstall it and reopen Queyan:\n" +
            WebView2DownloadUrl + "\n\nLog: " + logPath);
        return false;
    }

    protected override async void OnShown(EventArgs e) {
        base.OnShown(e);
        if (!CheckInstallFiles() || !CheckWebView2Runtime()) return;
        try {
            Directory.CreateDirectory(profile);
            var info = new ProcessStartInfo(Path.Combine(root, @"python\python.exe"), "-B -u desktop_worker.py") {
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardOutputEncoding = Encoding.UTF8,
                StandardErrorEncoding = Encoding.UTF8
            };
            info.EnvironmentVariables["OPENBLAS_NUM_THREADS"] = "1";
            info.EnvironmentVariables["PYTHONUTF8"] = "1";
            info.EnvironmentVariables.Remove("DOJO_PORT");
            info.EnvironmentVariables.Remove("DOJO_MIKIRI");
#if TEST
            info.EnvironmentVariables["DOJO_SAVE"] = Path.Combine(profile, "records");
#endif

            jobHandle = NativeJob.CreateKillOnCloseJob();
            child = Process.Start(info);
            if (child == null) {
                Fail("无法启动 Python 后台引擎。\nFailed to start the Python backend.\n\nLog: " + logPath);
                return;
            }
            NativeJob.Attach(jobHandle, child);

            child.ErrorDataReceived += (s, a) => {
                if (string.IsNullOrEmpty(a.Data)) return;
                lock (stderrLock) {
                    if (stderrTail.Length > 4096) {
                        stderrTail.Remove(0, stderrTail.Length - 2048);
                    }
                    stderrTail.AppendLine(a.Data);
                }
            };
            child.BeginErrorReadLine();

            child.OutputDataReceived += (s, a) => {
                if (closing || !IsHandleCreated || IsDisposed) return;
                if (a.Data == null) {
                    try { child.WaitForExit(300); } catch { }
                    string message = BuildWorkerStoppedMessage();
                    try {
                        BeginInvoke(new Action(() => {
                            if (closing) return;
                            NotifyWebWorkerExit("后台引擎已停止，请查看 desktop.log。");
                            Fail(message);
                        }));
                    } catch {
                    }
                    return;
                }
                string line = a.Data;
                try {
                    BeginInvoke(new Action(() => {
                        if (closing) return;
                        if (view.CoreWebView2 != null) {
                            view.CoreWebView2.PostWebMessageAsJson(line);
                        }
                    }));
                } catch {
                }
            };
            child.BeginOutputReadLine();

            var env = await CoreWebView2Environment.CreateAsync(null, profile);
            if (closing) return;
            await view.EnsureCoreWebView2Async(env);
            if (closing) return;
            var web = view.CoreWebView2;

            await BustCacheOnUpgradeAsync(web);
            if (closing) return;

            web.SetVirtualHostNameToFolderMapping("queyan.invalid", Path.Combine(root, "ui"), CoreWebView2HostResourceAccessKind.Deny);
            web.Settings.AreDefaultContextMenusEnabled = false;
            web.Settings.AreDevToolsEnabled = false;
            web.Settings.IsStatusBarEnabled = false;
            web.NewWindowRequested += (s, a) => a.Handled = true;
            web.NavigationStarting += (s, a) => {
                if (a.Uri.Split('#')[0] != PageUrl) a.Cancel = true;
            };
            web.ProcessFailed += (s, a) => {
                AppendLogBestEffort("WebView2 ProcessFailed: " + a.ProcessFailedKind);
                if (a.ProcessFailedKind == CoreWebView2ProcessFailedKind.BrowserProcessExited) {
                    Fail("界面渲染进程异常退出，请重新启动雀研。\nWebView2 browser process exited unexpectedly.\n\nLog: " + logPath);
                }
            };
            web.ContainsFullScreenElementChanged += (s, a) => {
                SetFullScreen(web.ContainsFullScreenElement);
            };
            web.WebMessageReceived += async (s, a) => {
                if (closing || a.Source.Split('#')[0] != PageUrl) return;
                var json = a.WebMessageAsJson;
#if TEST
                if (json.StartsWith("\"")) {
                    File.AppendAllText(Path.Combine(root, "test.log"), json + Environment.NewLine);
                    return;
                }
#endif
                bool entered = false;
                try {
                    await send.WaitAsync();
                    entered = true;
                    if (!closing && child != null && !child.HasExited) {
                        var bytes = Encoding.UTF8.GetBytes(json.Replace("\r", " ").Replace("\n", " ") + "\n");
                        await child.StandardInput.BaseStream.WriteAsync(bytes, 0, bytes.Length);
                        await child.StandardInput.BaseStream.FlushAsync();
                    }
                } catch (Exception x) {
                    if (!closing) {
                        NotifyWebWorkerExit("后台通信中断，请重新启动雀研。");
                        Fail("后台通信失败 / Backend I/O failed:\n" + x.Message + "\n\nLog: " + logPath);
                    }
                } finally {
                    if (entered) {
                        try { send.Release(); } catch { }
                    }
                }
            };
#if TEST
            await web.AddScriptToExecuteOnDocumentCreatedAsync(File.ReadAllText(Path.Combine(root, "test.js"), Encoding.UTF8));
#endif
            web.Navigate(PageUrl);
        } catch (WebView2RuntimeNotFoundException) {
            Fail(
                "未检测到 Microsoft Edge WebView2 Runtime。\n请先安装 WebView2 Runtime 后再启动雀研。\n\n" +
                "Microsoft Edge WebView2 Runtime was not found.\nInstall it and reopen Queyan:\n" +
                WebView2DownloadUrl + "\n\nLog: " + logPath);
        } catch (Exception x) {
            Fail("启动失败 / Startup failed:\n" + x.Message + "\n\nLog: " + logPath);
        }
    }

    protected override void OnFormClosing(FormClosingEventArgs e) {
        SaveWindowBounds();
        closing = true;

        bool locked = false;
        try { locked = send.Wait(500); } catch { }
        try {
            if (child != null) {
                try { child.StandardInput.Close(); } catch { }
                try {
                    if (!child.WaitForExit(3500)) {
                        try { child.Kill(); } catch { }
                        try { child.WaitForExit(1000); } catch { }
                    }
                } catch {
                }
                try { child.Dispose(); } catch { }
                child = null;
            }
        } finally {
            if (locked) {
                try { send.Release(); } catch { }
            }
        }

        if (jobHandle != IntPtr.Zero) {
            NativeJob.CloseHandle(jobHandle);
            jobHandle = IntPtr.Zero;
        }

        try { view.Dispose(); } catch { }
        try { send.Dispose(); } catch { }
        base.OnFormClosing(e);
    }

    [STAThread]
    static void Main() {
        bool first;
        using (var guard = new Mutex(true, @"Local\Queyan.Desktop.V1", out first)) {
            if (!first) {
                NativeJob.ActivateExisting(WindowTitle);
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new Queyan());
        }
    }
}
