// llama-chat.exe —— llama.cpp 的本地对话窗口（WinForms + WebView2）
//
// 设计：
//   * 界面复用 panel 提供的 /chat 页面（纯本地 http://127.0.0.1:8090），
//     跨域、会话存储、目录浏览都由 panel 的接口负责，这里只做壳。
//   * 启动时若 8090 没在跑，自动拉起 pythonw panel\app.py（隐藏窗口）。
//   * 若 8080 的 llama-server 没在跑，用 windowless-runner 触发一次 -EnsureRunning。
//   * 单向指向控制台：菜单「控制台」和页面里的按钮都只在默认浏览器里打开 8090，
//     控制台不回指本程序。
//
// 编译（PowerShell 5.1 自带 csc.exe）：
//   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /target:winexe /platform:x64
//     /out:chat-app\llama-chat.exe
//     /win32manifest:chat-app\app.manifest
//     /r:Microsoft.Web.WebView2.Core.dll /r:Microsoft.Web.WebView2.WinForms.dll
//     /r:System.Windows.Forms.dll /r:System.Drawing.dll
//     chat-app\src\Program.cs

using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Net;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace LlamaChat
{
    internal static class Program
    {
        // 项目根目录：从 exe 所在目录向上找，直到发现 panel/app.py
        internal static string FindRoot()
        {
            var dir = new DirectoryInfo(AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar));
            for (int i = 0; i < 5 && dir != null; i++, dir = dir.Parent)
            {
                if (File.Exists(Path.Combine(dir.FullName, "panel", "app.py"))) return dir.FullName;
            }
            return AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        }

        internal static readonly string Root = FindRoot();
        internal static readonly string PanelRoot = Path.Combine(Root, "panel");
        internal const string ChatUrl = "http://127.0.0.1:8090/chat";
        internal const string ConsoleUrl = "http://127.0.0.1:8090";
        internal const string StateUrl = "http://127.0.0.1:8090/api/state";
        internal const string HealthUrl = "http://127.0.0.1:8080/health";
        internal static readonly string Runner = Path.Combine(Root, "bin", "windowless-runner.exe");
        internal static readonly string StartScript = Path.Combine(Root, "scripts", "start-llama.ps1");

        internal static bool StartConsole;

        [STAThread]
        private static void Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            foreach (string a in args)
            {
                if (string.Equals(a, "--console", StringComparison.OrdinalIgnoreCase)) StartConsole = true;
            }
            Application.Run(new MainForm());
        }

        private static ConsoleForm consoleForm;
        internal static MainForm mainForm;

        internal static bool ConsoleFloated
        {
            get { return consoleForm != null && !consoleForm.IsDisposed; }
        }

        // 页面/菜单要「看控制台」：已经浮出就聚焦那个窗口（不重复开），
        // 否则让主窗口切到内嵌控制台
        internal static void ShowConsole()
        {
            EnsurePanel();
            if (ConsoleFloated) { FocusConsole(); return; }
            if (mainForm != null) { mainForm.ShowConsoleTab(); return; }
            OpenConsoleFloat();                     // 没有主窗口时兜底
        }

        internal static void ShowChat()
        {
            if (mainForm != null) mainForm.ShowChatTab();
        }

        // 浮出成独立窗口：同一时刻只允许一个
        internal static void OpenConsoleFloat()
        {
            EnsurePanel();
            if (!ConsoleFloated)
            {
                consoleForm = new ConsoleForm();
                consoleForm.FormClosed += delegate
                {
                    consoleForm = null;
                    if (mainForm != null) mainForm.OnConsoleFloatClosed();
                };
                consoleForm.Show();
            }
            FocusConsole();
        }

        internal static void CloseConsoleFloat()
        {
            if (!ConsoleFloated) return;
            ConsoleForm f = consoleForm;
            consoleForm = null;
            try { f.Close(); } catch { }
        }

        internal static void FocusConsole()
        {
            if (!ConsoleFloated) return;
            if (consoleForm.WindowState == FormWindowState.Minimized)
                consoleForm.WindowState = FormWindowState.Normal;
            consoleForm.Show();
            // 只调 Activate() 时，同进程里后激活的窗口会把它压下去（正是浮出后被主窗遮住的原因）
            consoleForm.BringToFront();
            consoleForm.Activate();
        }

        internal static string StateDir
        {
            get
            {
                string dir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "llama-chat");
                Directory.CreateDirectory(dir);
                return dir;
            }
        }

        internal static bool Ping(string url, int timeoutMs = 1200)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Timeout = timeoutMs;
                req.Proxy = null;
                req.Method = "GET";
                string token = ConfToken();
                if (token.Length > 0) req.Headers["X-Panel-Token"] = token;
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode == 200;
                }
            }
            catch (WebException we)
            {
                // 401 = 面板活着、只是要口令。不能当成"没启动"，否则看门狗会每 30 秒
                // 判定一次失败并反复拉起新进程，UI 线程还会被那 15 秒等待冻住。
                var resp = we.Response as HttpWebResponse;
                if (resp != null && (int)resp.StatusCode == 401) return true;
                return false;
            }
            catch
            {
                return false;
            }
        }

        /// <summary>从网页发来的 JSON 字符串里取某个字符串字段（故意不引 JSON 库）。</summary>
        internal static string StrField(string raw, string key)
        {
            if (string.IsNullOrEmpty(raw)) return "";
            int i = raw.IndexOf("\"" + key + "\"", StringComparison.Ordinal);
            if (i < 0) return "";
            int q = raw.IndexOf('"', i + key.Length + 2);
            if (q < 0) return "";
            int q2 = raw.IndexOf('"', q + 1);
            if (q2 < 0) return "";
            return raw.Substring(q + 1, q2 - q - 1);
        }

        /// <summary>界面语言存在会话设置的 settings.language 里（zh / en）。</summary>
        internal static bool ReadLangEn()
        {
            try
            {
                string path = Path.Combine(Root, "panel", "data", "chat-sessions.json");
                if (!File.Exists(path)) return false;
                return StrField(File.ReadAllText(path), "language") == "en";
            }
            catch { return false; }
        }

        internal static void ApplyConsoleLang(bool en)
        {
            if (consoleForm == null || consoleForm.IsDisposed) return;
            try { consoleForm.Text = en ? "llama.cpp Console" : "llama.cpp 控制台"; } catch { }
        }

        /// <summary>读 conf 里的 [panel] token；没配就返回空串（默认行为不变）。</summary>
        internal static string ConfToken()
        {
            try
            {
                string path = Path.Combine(Root, "scripts", "llama.conf.ini");
                if (!File.Exists(path)) return "";
                bool inPanel = false;
                foreach (string raw in File.ReadAllLines(path))
                {
                    string line = raw.Trim();
                    if (line.Length == 0 || line[0] == ';' || line[0] == '#') continue;
                    if (line[0] == '[')
                    {
                        inPanel = line.Trim('[', ']').Trim().Equals("panel", StringComparison.OrdinalIgnoreCase);
                        continue;
                    }
                    if (!inPanel) continue;
                    int eq = line.IndexOf('=');
                    if (eq <= 0) continue;
                    if (line.Substring(0, eq).Trim().Equals("token", StringComparison.OrdinalIgnoreCase))
                        return line.Substring(eq + 1).Trim();
                }
            }
            catch { }
            return "";
        }

        internal static string FindPythonw()
        {
            string path = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in path.Split(';'))
            {
                if (string.IsNullOrWhiteSpace(dir)) continue;
                try
                {
                    string candidate = Path.Combine(dir.Trim(), "pythonw.exe");
                    if (File.Exists(candidate)) return candidate;
                }
                catch { }
            }
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string pyRoot = Path.Combine(local, "Programs", "Python");
            try
            {
                if (Directory.Exists(pyRoot))
                {
                    var dirs = Directory.GetDirectories(pyRoot, "Python*");
                    Array.Sort(dirs, StringComparer.OrdinalIgnoreCase);
                    for (int i = dirs.Length - 1; i >= 0; i--)
                    {
                        string candidate = Path.Combine(dirs[i], "pythonw.exe");
                        if (File.Exists(candidate)) return candidate;
                    }
                }
            }
            catch { }
            // 兼容系统级安装（Program Files\Python*）
            string pf = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
            try
            {
                if (Directory.Exists(pf))
                {
                    var dirs = Directory.GetDirectories(pf, "Python*");
                    Array.Sort(dirs, StringComparer.OrdinalIgnoreCase);
                    for (int i = dirs.Length - 1; i >= 0; i--)
                    {
                        string candidate = Path.Combine(dirs[i], "pythonw.exe");
                        if (File.Exists(candidate)) return candidate;
                    }
                }
            }
            catch { }
            return null;
        }

        internal static void OpenExternal(string url)
        {
            try { Process.Start(new ProcessStartInfo(url) { UseShellExecute = true }); }
            catch { }
        }

        // 面板没起来就拉起它（隐藏控制台）
        internal static void EnsurePanel()
        {
            if (Ping(StateUrl)) return;
            string pythonw = FindPythonw();
            if (pythonw == null) return;
            try
            {
                var psi = new ProcessStartInfo(pythonw,
                    "\"" + Path.Combine(PanelRoot, "app.py") + "\" --port 8090")
                {
                    WorkingDirectory = PanelRoot,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                Process.Start(psi);
            }
            catch { return; }

            for (int i = 0; i < 60; i++)
            {
                System.Threading.Thread.Sleep(250);
                if (Ping(StateUrl)) return;
            }
        }

        // llama-server 没起来就触发一次保活脚本（不阻塞窗口）
        internal static void EnsureService()
        {
            if (Ping(HealthUrl)) return;
            if (!File.Exists(Runner)) return;
            try
            {
                var psi = new ProcessStartInfo(Runner,
                    "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"" +
                    StartScript + "\" -EnsureRunning")
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                Process.Start(psi);
            }
            catch { }
        }
    }

    // 让非客户区（标题栏/边框）跟着应用主题走：Win11 的 DWM 暗色 + 自定义颜色
    internal static class Dwm
    {
        [DllImport("dwmapi.dll", PreserveSig = true)]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_BORDER_COLOR = 34;
        private const int DWMWA_CAPTION_COLOR = 35;
        private const int DWMWA_TEXT_COLOR = 36;

        private static int Ref(int r, int g, int b) { return r | (g << 8) | (b << 16); }

        private static int ParseHex(string hex, int dr, int dg, int db)
        {
            if (!string.IsNullOrEmpty(hex) && hex[0] == '#' && hex.Length >= 7)
            {
                int v;
                if (int.TryParse(hex.Substring(1, 6), System.Globalization.NumberStyles.HexNumber, null, out v))
                {
                    return Ref((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
                }
            }
            return Ref(dr, dg, db);
        }

        public static void ApplyColors(IntPtr hwnd, string caption, string text, string border)
        {
            if (hwnd == IntPtr.Zero) return;
            try
            {
                int on = 1;
                DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref on, sizeof(int));
                int c = ParseHex(caption, 17, 21, 28);
                int t = ParseHex(text, 216, 223, 233);
                int b = ParseHex(border, 30, 38, 50);
                DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref c, sizeof(int));
                DwmSetWindowAttribute(hwnd, DWMWA_TEXT_COLOR, ref t, sizeof(int));
                DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, ref b, sizeof(int));
            }
            catch { }
        }

        public static void ApplyDark(IntPtr hwnd)
        {
            ApplyColors(hwnd, null, null, null);
        }
    }
    // 窗口尺寸/位置的持久化（主窗口和控制台各存一份）
    internal static class WindowMemory
    {
        private static string FileFor(string name)
        {
            return Path.Combine(Program.StateDir, name + ".txt");
        }

        public static void Restore(Form f, string name, bool defaultMaximized)
        {
            bool applied = false;
            try
            {
                string file = FileFor(name);
                if (File.Exists(file))
                {
                    string[] p = File.ReadAllText(file).Split(',');
                    int w, h, x, y, state = 0;
                    if (p.Length >= 4 && int.TryParse(p[0], out w) && int.TryParse(p[1], out h)
                        && int.TryParse(p[2], out x) && int.TryParse(p[3], out y))
                    {
                        if (p.Length > 4) int.TryParse(p[4], out state);
                        if (w > 0 && h > 0)
                        {
                            // 夹进工作区：以前只夹了尺寸、没夹位置，窗口可能一开就有一截在屏幕外，
                            // 标题栏被切成半截（README 的「浮出控制台」截图就是这么来的）。
                            Rectangle wa = Screen.FromPoint(new Point(x, y)).WorkingArea;
                            int nw = Math.Min(w, wa.Width);
                            int nh = Math.Min(h, wa.Height);
                            int nx = Math.Min(Math.Max(x, wa.Left), wa.Right - nw);
                            int ny = Math.Min(Math.Max(y, wa.Top), wa.Bottom - nh);
                            var rect = new Rectangle(nx, ny, nw, nh);
                            bool visible = false;
                            foreach (Screen sc in Screen.AllScreens)
                            {
                                if (sc.WorkingArea.IntersectsWith(rect)) { visible = true; break; }
                            }
                            if (visible)
                            {
                                f.StartPosition = FormStartPosition.Manual;
                                f.Bounds = rect;
                                applied = true;
                            }
                        }
                        // 上次是最大化：先还原 RestoreBounds 再最大化。
                        // 以前只设 WindowState 不设 Bounds，取消最大化会掉回构造时的尺寸。
                        if (state == 2 && applied) f.WindowState = FormWindowState.Maximized;
                    }
                }
            }
            catch { }
            // 没有记录（首次运行）才用默认布局
            if (!applied && defaultMaximized) f.WindowState = FormWindowState.Maximized;
        }

        public static void Save(Form f, string name)
        {
            try
            {
                Rectangle r = f.WindowState == FormWindowState.Normal ? f.Bounds : f.RestoreBounds;
                if (r.Width <= 0 || r.Height <= 0) return;
                File.WriteAllText(FileFor(name), string.Format("{0},{1},{2},{3},{4}",
                    r.Width, r.Height, r.Left, r.Top, (int)f.WindowState));
            }
            catch { }
        }

        // 点右上角 × 时问一句：要不要连模型服务一起停掉。
        // 「是」= 停 llama-server → 关保活 → 退出面板（下次启动自动恢复保活状态）
        // 「否」= 只关窗口，模型继续在后台跑
        internal static void AskShutdownOnClose(Form f)
        {
            bool confirmed = false;
            f.FormClosing += delegate (object s, FormClosingEventArgs e)
            {
                if (confirmed || e.CloseReason == CloseReason.WindowsShutDown) return;
                DialogResult r = MessageBox.Show(f,
                    "关闭前是否停止模型服务？\n\n" +
                    "【是】停止 llama-server、关闭保活任务，并退出面板\n" +
                    "         （下次打开会自动恢复到现在的保活状态）\n" +
                    "【否】只关闭窗口，模型继续在后台运行",
                    "llama.cpp 对话", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
                if (r != DialogResult.Yes) return;
                confirmed = true;
                // 面板可能已经退出、或者配了 token（旧版面板还没重启）——失败就自己禁用保活任务，
                // 否则用户以为停了，3 分钟后保活又把 llama-server 拉起来。
                bool ok = PostJson(Program.ConsoleUrl + "/api/exit", "{\"restore_keepalive\":true}", 3000);
                if (!ok)
                {
                    try
                    {
                        var psi = new ProcessStartInfo("schtasks",
                            "/Change /TN llama-keepalive /DISABLE")
                        {
                            UseShellExecute = false,
                            CreateNoWindow = true,
                        };
                        using (var p = Process.Start(psi)) p.WaitForExit(5000);
                    }
                    catch { }
                }
            };
        }

        internal static bool PostJson(string url, string json, int timeoutMs)
        {
            try
            {
                var req = (HttpWebRequest)WebRequest.Create(url);
                req.Method = "POST";
                req.ContentType = "application/json";
                req.Timeout = timeoutMs;
                req.Proxy = null;
                string token = Program.ConfToken();
                if (token.Length > 0) req.Headers["X-Panel-Token"] = token;
                byte[] body = Encoding.UTF8.GetBytes(json);
                req.ContentLength = body.Length;
                using (var stream = req.GetRequestStream()) stream.Write(body, 0, body.Length);
                using (var resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode >= 200 && (int)resp.StatusCode < 300;
                }
            }
            catch { return false; }
        }

        // 关闭时保存；拖动/缩放停手 0.7 秒后也存一次（防止异常退出丢尺寸）
        public static void Track(Form f, string name)
        {
            var timer = new System.Windows.Forms.Timer { Interval = 700 };
            timer.Tick += delegate { timer.Stop(); Save(f, name); };
            f.Resize += delegate { timer.Stop(); timer.Start(); };
            f.Move += delegate { timer.Stop(); timer.Start(); };
            f.FormClosing += delegate { timer.Stop(); Save(f, name); };
        }
    }


    internal sealed class MainForm : Form
    {
        private readonly WebView2 chatView;
        private readonly WebView2 consoleView;     // 内嵌控制台（和聊天双面板切换）
        private readonly MenuStrip menu;
        private readonly ToolStripMenuItem floatItem;
        private ToolStripMenuItem miChat;              // 菜单文字由 ApplyLang 统一刷
        private ToolStripMenuItem miConsole;
        private ToolStripMenuItem miRefresh;
        private bool langEn;                           // 当前界面语言是否英文
        private CoreWebView2Environment env;
        private bool consoleLoaded;                // 内嵌控制台页面是否已加载

        public MainForm()
        {
            Text = "llama.cpp 对话";
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(1280, 860);
            MinimumSize = new Size(900, 600);
            BackColor = Color.FromArgb(11, 14, 20);
            DoubleBuffered = true;
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }

            menu = new MenuStrip
            {
                BackColor = Color.FromArgb(17, 21, 28),
                ForeColor = Color.FromArgb(216, 223, 233),
                Renderer = new DarkMenuRenderer(Color.FromArgb(17, 21, 28), Color.FromArgb(216, 223, 233)),
            };
            miChat = new ToolStripMenuItem("聊天", null, delegate { ShowChatTab(); });
            miConsole = new ToolStripMenuItem("控制台", null, delegate { Program.ShowConsole(); });
            floatItem = new ToolStripMenuItem("浮出控制台", null, delegate { ToggleFloat(); });
            miRefresh = new ToolStripMenuItem("刷新", null, delegate { ReloadCurrent(); });
            menu.Items.Add(miChat);
            menu.Items.Add(miConsole);
            menu.Items.Add(floatItem);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(miRefresh);

            chatView = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(11, 14, 20) };
            consoleView = new WebView2
            {
                Dock = DockStyle.Fill,
                Visible = false,
                DefaultBackgroundColor = Color.FromArgb(11, 14, 20),
            };
            Controls.Add(consoleView);
            Controls.Add(chatView);
            Controls.Add(menu);
            MainMenuStrip = menu;

            Program.mainForm = this;
            WindowMemory.Restore(this, "window", false);
            HandleCreated += delegate { Dwm.ApplyDark(Handle); };
            Load += async (s, e) => await BootAsync();
            WindowMemory.Track(this, "window");
            WindowMemory.AskShutdownOnClose(this);
        }

        private async System.Threading.Tasks.Task BootAsync()
        {
            try
            {
                string dataDir = Path.Combine(Program.StateDir, "WebView2");
                Directory.CreateDirectory(dataDir);
                // 关掉后台节流：窗口被遮挡/最小化时也要能及时换肤
                var options = new CoreWebView2EnvironmentOptions(
                    "--disable-background-timer-throttling --disable-renderer-backgrounding " +
                    "--disable-backgrounding-occluded-windows");
                env = await CoreWebView2Environment.CreateAsync(null, dataDir, options);
                await chatView.EnsureCoreWebView2Async(env);
                await consoleView.EnsureCoreWebView2Async(env);

                WireCommon(chatView);
                WireCommon(consoleView);

                // 聊天页：open-console = 切到内嵌控制台（浮出状态下改为聚焦那个窗口）
                chatView.CoreWebView2.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                {
                    string raw = null;
                    try { raw = e.TryGetWebMessageAsString(); } catch { }
                    if (string.IsNullOrEmpty(raw)) return;
                    if (raw.IndexOf("\"open-console\"", StringComparison.Ordinal) >= 0)
                    {
                        ShowConsoleTab();
                        return;
                    }
                    // 语言切换：网页里的 data-i18n 会自己换，原生菜单栏得由外壳换
                    if (raw.IndexOf("\"lang\"", StringComparison.Ordinal) >= 0)
                    {
                        ApplyLang(Program.StrField(raw, "value") == "en");
                        return;
                    }
                    if (raw.IndexOf("\"theme\"", StringComparison.Ordinal) < 0) return;
                    string cap = HexValue(raw, "caption");
                    string txt = HexValue(raw, "text");
                    Dwm.ApplyColors(Handle, cap, txt, HexValue(raw, "border"));
                    ApplyMenuTheme(cap, txt);
                };

                // 控制台页：open-chat = 切回聊天面板
                consoleView.CoreWebView2.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                {
                    string raw = null;
                    try { raw = e.TryGetWebMessageAsString(); } catch { }
                    if (string.IsNullOrEmpty(raw)) return;
                    if (raw.IndexOf("\"open-chat\"", StringComparison.Ordinal) >= 0) ShowChatTab();
                    if (raw.IndexOf("\"theme\"", StringComparison.Ordinal) >= 0)
                    {
                        string cap = Program.StrField(raw, "caption");
                        if (cap.Length > 0)
                        {
                            Dwm.ApplyColors(Handle, cap, Program.StrField(raw, "text"),
                                            Program.StrField(raw, "border"));
                            ApplyMenuTheme(cap, Program.StrField(raw, "text"));
                        }
                    }
                };

                Program.EnsurePanel();
                Program.EnsureService();
                StartPanelWatchdog();
                chatView.CoreWebView2.Navigate(Program.ChatUrl);
                ApplyLang(Program.ReadLangEn());
                if (Program.StartConsole)
                {
                    await System.Threading.Tasks.Task.Delay(600);
                    ShowConsoleTab();
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "启动失败：" + ex.Message, "llama.cpp 对话",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }

        private static void WireCommon(WebView2 v)
        {
            v.CoreWebView2.Settings.IsStatusBarEnabled = false;
            v.CoreWebView2.Settings.AreDevToolsEnabled = true;
            v.CoreWebView2.Settings.AreDefaultContextMenusEnabled = true;
            v.CoreWebView2.NewWindowRequested += delegate (object s, CoreWebView2NewWindowRequestedEventArgs e)
            {
                e.Handled = true;
                Program.OpenExternal(e.Uri);
            };
        }

        // ---- 双面板切换 / 浮出 ----
        internal void ShowChatTab()
        {
            if (consoleView.Visible) consoleView.Visible = false;
            chatView.Visible = true;
            chatView.BringToFront();
            UpdateTitle();
            UpdateMenuState();
            try { Activate(); } catch { }
        }

        internal void ShowConsoleTab()
        {
            if (Program.ConsoleFloated)
            {
                Program.FocusConsole();
                return;
            }
            EnsureConsoleLoaded();
            chatView.Visible = false;
            consoleView.Visible = true;
            consoleView.BringToFront();
            UpdateTitle();
            UpdateMenuState();
            try { Activate(); } catch { }
        }

        private void EnsureConsoleLoaded()
        {
            if (consoleLoaded || consoleView.CoreWebView2 == null) return;
            consoleView.CoreWebView2.Navigate(Program.ConsoleUrl);
            consoleLoaded = true;
        }

        private void ReloadCurrent()
        {
            WebView2 cur = consoleView.Visible ? consoleView : chatView;
            if (cur.CoreWebView2 != null) cur.CoreWebView2.Reload();
        }

        private void ToggleFloat()
        {
            if (Program.ConsoleFloated) DockConsole();
            else FloatConsole();
        }

        internal void FloatConsole()
        {
            // 顺序很重要：ShowChatTab() 结尾会 Activate() 主窗口，
            // 必须放在浮出之前，否则刚弹出的控制台会被主窗口压到下层。
            if (consoleView.CoreWebView2 != null && consoleView.Visible)
            {
                // 内嵌那份先停掉，否则两个控制台会同时轮询 /api/state（每轮都跑 nvidia-smi）
                consoleView.CoreWebView2.Navigate("about:blank");
            }
            consoleLoaded = false;
            ShowChatTab();
            Program.OpenConsoleFloat();
            UpdateMenuState();
        }

        internal void DockConsole()
        {
            Program.CloseConsoleFloat();
            ShowConsoleTab();
            UpdateMenuState();
        }

        internal void OnConsoleFloatClosed()
        {
            UpdateMenuState();
        }

        private void UpdateMenuState()
        {
            if (floatItem != null) floatItem.Text = Program.ConsoleFloated ? "收回控制台" : "浮出控制台";
        }

        private static Color ColorFromHex(string hex, Color fallback)
        {
            if (string.IsNullOrEmpty(hex) || hex[0] != '#' || hex.Length < 7) return fallback;
            int v;
            if (!int.TryParse(hex.Substring(1, 6), System.Globalization.NumberStyles.HexNumber, null, out v))
                return fallback;
            return Color.FromArgb((v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF);
        }

        /// <summary>原生菜单栏和窗口标题不归网页管：语言变了由这里统一刷新。</summary>
        internal void ApplyLang(bool en)
        {
            langEn = en;
            if (miChat != null) miChat.Text = en ? "Chat" : "聊天";
            if (miConsole != null) miConsole.Text = en ? "Console" : "控制台";
            if (floatItem != null) floatItem.Text = en ? "Float console" : "浮出控制台";
            if (miRefresh != null) miRefresh.Text = en ? "Refresh" : "刷新";
            UpdateTitle();
            Program.ApplyConsoleLang(en);
        }

        private void UpdateTitle()
        {
            bool console = consoleView != null && consoleView.Visible;
            if (langEn)
                Text = console ? "llama.cpp Chat · Console" : "llama.cpp Chat";
            else
                Text = console ? "llama.cpp 对话 · 控制台" : "llama.cpp 对话";
        }

        private void ApplyMenuTheme(string captionHex, string textHex)
        {
            Color bg = ColorFromHex(captionHex, Color.FromArgb(17, 21, 28));
            Color fg = ColorFromHex(textHex, Color.FromArgb(216, 223, 233));
            menu.BackColor = bg;
            menu.ForeColor = fg;
            menu.Renderer = new DarkMenuRenderer(bg, fg);
            BackColor = bg;
            menu.Invalidate();
        }

        private static string HexValue(string json, string key)
        {
            string pat = "\"" + key + "\":\"";
            int i = json.IndexOf(pat, StringComparison.Ordinal);
            if (i < 0) return null;
            i += pat.Length;
            int j = json.IndexOf('"', i);
            return j > i ? json.Substring(i, j - i) : null;
        }

        // 面板看门狗：面板进程没了就重新拉起，否则工具调用会全部失败
        private System.Windows.Forms.Timer panelTimer;
        private int panelFails;

        private void StartPanelWatchdog()
        {
            panelTimer = new System.Windows.Forms.Timer { Interval = 15000 };
            panelTimer.Tick += delegate
            {
                System.Threading.Tasks.Task.Run(delegate
                {
                    bool ok = Program.Ping(Program.StateUrl);
                    try
                    {
                        BeginInvoke((Action)delegate
                        {
                            if (ok) { panelFails = 0; return; }
                            panelFails++;
                            if (panelFails >= 2)
                            {
                                panelFails = 0;
                                Program.EnsurePanel();
                            }
                        });
                    }
                    catch { }
                });
            };
            panelTimer.Start();
        }

    }


    // 程序内的 llama.cpp 控制台（再开一个 WebView2，指向面板 8090）
    internal sealed class ConsoleForm : Form
    {
        private readonly WebView2 view;

        public ConsoleForm()
        {
            Text = Program.ReadLangEn() ? "llama.cpp Console" : "llama.cpp 控制台";
            StartPosition = FormStartPosition.CenterScreen;
            Size = new Size(1024, 720);                         // 首次是小窗
            MinimumSize = new Size(900, 600);
            WindowMemory.Restore(this, "console", false);       // 不再首次铺满；用户放大后会记住
            WindowMemory.Track(this, "console");
            BackColor = Color.FromArgb(11, 14, 20);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
            HandleCreated += delegate { Dwm.ApplyDark(Handle); };

            view = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(11, 14, 20) };
            Controls.Add(view);
            Load += async (s, e) => await BootAsync();
        }

        private async System.Threading.Tasks.Task BootAsync()
        {
            try
            {
                string dataDir = Path.Combine(Program.StateDir, "WebView2");
                Directory.CreateDirectory(dataDir);
                var options = new CoreWebView2EnvironmentOptions(
                    "--disable-background-timer-throttling --disable-renderer-backgrounding " +
                    "--disable-backgrounding-occluded-windows");
                CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, dataDir, options);
                await view.EnsureCoreWebView2Async(env);

                view.CoreWebView2.Settings.IsStatusBarEnabled = false;
                view.CoreWebView2.NewWindowRequested += delegate (object s, CoreWebView2NewWindowRequestedEventArgs e)
                {
                    e.Handled = true;
                    Program.OpenExternal(e.Uri);
                };

                // 控制台页的「对话」按钮：切回主窗口的聊天面板（不新开程序）
                view.CoreWebView2.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                {
                    string raw = null;
                    try { raw = e.TryGetWebMessageAsString(); } catch { }
                    if (string.IsNullOrEmpty(raw)) return;
                    if (raw.IndexOf("\"open-chat\"", StringComparison.Ordinal) >= 0) Program.ShowChat();
                    if (raw.IndexOf("\"theme\"", StringComparison.Ordinal) >= 0)
                    {
                        string cap = Program.StrField(raw, "caption");
                        if (cap.Length > 0)
                            Dwm.ApplyColors(Handle, cap, Program.StrField(raw, "text"),
                                            Program.StrField(raw, "border"));
                    }
                };

                view.CoreWebView2.Navigate("http://127.0.0.1:8090/");
            }
            catch (Exception ex)
            {
                MessageBox.Show(this, "控制台打开失败：" + ex.Message, "llama.cpp 控制台",
                    MessageBoxButtons.OK, MessageBoxIcon.Error);
            }
        }
    }

    internal sealed class DarkMenuRenderer : ToolStripProfessionalRenderer
    {
        public DarkMenuRenderer(Color bg, Color fg) : base(new DarkColors(bg, fg)) { }

        private sealed class DarkColors : ProfessionalColorTable
        {
            private readonly Color bg;
            private readonly Color fg;

            public DarkColors(Color bg, Color fg) { this.bg = bg; this.fg = fg; }

            public override Color MenuItemSelected { get { return Blend(bg, fg, 0.10); } }
            public override Color MenuItemBorder { get { return Blend(bg, fg, 0.22); } }
            public override Color MenuItemPressedGradientBegin { get { return Blend(bg, fg, 0.16); } }
            public override Color MenuItemPressedGradientEnd { get { return Blend(bg, fg, 0.16); } }
            public override Color MenuStripGradientBegin { get { return bg; } }
            public override Color MenuStripGradientEnd { get { return bg; } }

            private static Color Blend(Color a, Color b, double t)
            {
                return Color.FromArgb(
                    (int)(a.R + (b.R - a.R) * t),
                    (int)(a.G + (b.G - a.G) * t),
                    (int)(a.B + (b.B - a.B) * t));
            }
        }
    }
}
