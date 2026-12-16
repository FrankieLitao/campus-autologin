// CampusGui.cs —— 校园网认证助手（图形界面版）
//
// 编译：/target:winexe，见 build.cmd
// 设计：界面不重写认证逻辑，只负责"显示状态 + 调度 campus_auth.py"，
//       这样已经测过的那套逻辑（注销/复验/watch 自愈）不用重写一遍，
//       也不会出现"GUI 和命令行行为不一致"。

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class GuiProgram
{
    [STAThread]
    private static void Main(string[] args)
    {
        // --autostart：由开机自启拉起来的。这时要"直接缩到托盘 + 自动开守护"，
        // 否则开机后程序只是在那儿显示状态、什么都不做。
        bool autoStart = false;
        foreach (string a in args)
        {
            if (string.Equals(a, "--autostart", StringComparison.OrdinalIgnoreCase))
                autoStart = true;
        }

        bool created;
        using (Mutex mtx = new Mutex(true, "CampusAuthGui_SingleInstance_v1",
                                      out created))
        {
            if (!created)
            {
                // 开机自启时若已有实例在跑，就别再弹窗打扰用户
                if (!autoStart)
                    MessageBox.Show("校园网认证助手已经在运行了。\r\n请到右下角托盘里找它。",
                                    "校园网自动认证",
                                    MessageBoxButtons.OK, MessageBoxIcon.Information);
                return;
            }
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new MainForm(autoStart));
        }
    }
}

internal sealed class MainForm : Form
{
    private const string RunKey =
        @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunValue = "CampusAuthGui";
    private const string SettingsKey = @"Software\CampusAuth";

    // 署名水印。由 launcher/stamp.py 自动写入，别手改——
    // 手改之后 campus_auth.py 的自检会对不上。
    internal const string Watermark = "Sakura的大肥鱼制作Q2145967496";
    internal const string AppTitle = "校园网认证助手";

    private Label _dot, _stateText, _detail, _logTitle;
    private Button _btnLogin, _btnLogout, _btnRecon, _btnConfig, _btnClear;
    private CheckBox _chkWatch, _chkAutoStart;
    private TextBox _log;
    private StatusStrip _statusBar;
    private ToolStripStatusLabel _statusText;
    private NotifyIcon _tray;
    private System.Windows.Forms.Timer _timer;
    private System.Windows.Forms.Timer _restartTimer;

    private Process _watch;
    private bool _watchWanted;         // 用户意图：守护该不该开着
    private bool _autoStart;           // 本次是被开机自启拉起来的
    private bool _allowVisible;        // 自启时先不显示窗口
    private bool _configWarned;
    private bool _reallyExit;
    private bool _busy;
    private bool _refreshing;          // 上一次状态查询还没回来 → 别再加上一个进程
    private int _watchRetries;         // 守护启动失败后的重试次数（退避用）
    private bool _suppressToggle;
    private bool? _lastOnline;
    private Icon _icoOnline, _icoOffline, _icoUnknown, _icoApp;
    private PictureBox _wm;
    private Image _bgImage, _wmImage;
    private Bitmap _blurCache;
    private Size _blurCacheSize;

    public MainForm(bool autoStart)
    {
        _autoStart = autoStart;
        _allowVisible = !autoStart;    // 开机自启 → 直接缩到托盘，别弹脸
        ShowInTaskbar = !autoStart;    // 别在任务栏闪一下

        DoubleBuffered = true;
        LoadUiImages();
        BuildUi();
        LoadIcons();
        Resize += delegate
        {
            LayoutActionControls();
            Invalidate();
        };
        FitToWorkingArea();

        _timer = new System.Windows.Forms.Timer();
        _timer.Interval = 10000;
        _timer.Tick += delegate { RefreshStatus(false); };
        _timer.Start();

        // 守护意外退出时的自动重启（守护必须是"打不死"的，否则掉线就没人管了）
        _restartTimer = new System.Windows.Forms.Timer();
        _restartTimer.Interval = 10000;
        _restartTimer.Tick += delegate
        {
            _restartTimer.Stop();
            if (_watchWanted && _watch == null)
            {
                AppendLog("正在重启守护…");
                StartWatch();
            }
        };

        // ⚠️ 启动逻辑**不能只挂在 Shown 上**。
        //
        // 自启（--autostart）时 SetVisibleCore 会把窗体按住不让显示，
        // 于是 WinForms 永远不会触发 Shown —— 程序安安静静躺在托盘里，
        // 守护不启动、状态不刷新，一个字节的认证都不会做。
        // 用户看到的就是"开机自启了，但没自动连"，而且**去点一下托盘图标
        // 就好了**（那一刻窗口显示、Shown 触发，一切才动起来），
        // 这种"有时候能有时候不能"最容易让人以为是网络问题。
        //
        // 现在两条入口都通向同一个幂等的 RunStartup()：
        //   HandleCreated —— 句柄一建好就排队（隐藏启动也走得到）
        //   Shown         —— 手动双击启动的正常路径
        HandleCreated += delegate
        {
            try { BeginInvoke((MethodInvoker)delegate { RunStartup(); }); }
            catch (Exception) { }
        };
        Shown += delegate { RunStartup(); };
    }

    private bool _startupDone;

    /// <summary>真正的一次性启动动作（窗口藏起来 + 开守护 + 刷状态）。</summary>
    private void RunStartup()
    {
        if (_startupDone)
            return;
        _startupDone = true;

        // 自启时把窗口收起来。SetVisibleCore 已经按住了大部分情况，
        // 这里再 Hide() 一次兜底（代价是可能极短一闪）。
        if (_autoStart)
            BeginInvoke((MethodInvoker)delegate { Hide(); });

        AppendLog("校园网认证助手已启动。日志目录: " + CampusCore.BaseDir);
        if (_autoStart)
            AppendLog("（本次由开机自启拉起，窗口已缩到托盘）");
        if (!CampusCore.Ready)
        {
            if (_autoStart)
            {
                // 开机自启时不抢焦点、不弹窗：开机头几秒找不到 python
                // 很常见（磁盘/杀软还没醒），后面会自动重试。
                AppendLog("[等待] " + CampusCore.InitError.Replace("\r\n", " ")
                          + " —— 稍后自动重试");
                _tray.ShowBalloonTip(3000, "校园网自动认证",
                                     "暂时没找到 Python，稍后自动重试。",
                                     ToolTipIcon.Warning);
            }
            else
            {
                AppendLog("[错误] " + CampusCore.InitError.Replace("\r\n", " "));
                RestoreWindow();       // 自己坏了就别藏着，让用户看见
            }
        }
        AutoStartWatchIfNeeded();
        RefreshStatus(true);
    }

    /// <summary>开机自启（或上次勾过守护）时，把守护拉起来——这才是"自动连接"。</summary>
    private void AutoStartWatchIfNeeded()
    {
        // 注意：这里**不提前判断 Ready**。找不到 Python 时也要继续往下走，
        // 交给 StartWatch 去排队重试；直接 return 等于开机失败一次就再也不试。

        bool want;
        if (_autoStart)
        {
            // 开机自启的**全部意义**就是自动连上，所以这里强制开守护，
            // 不受上次开关状态影响（否则用户勾了自启却什么都没发生）。
            want = true;
        }
        else
        {
            want = ReadSetting("Watch", 0) != 0;
        }

        _suppressToggle = true;
        _chkWatch.Checked = want;
        _suppressToggle = false;

        if (want)
        {
            if (_autoStart)
                AppendLog("开机自启：自动开启守护，掉线会自动重连。");
            StartWatch();
        }
    }

    // 自启时不显示窗口：WinForms 显示主窗体时会强制可见，这里拦一下
    protected override void SetVisibleCore(bool value)
    {
        if (!_allowVisible)
        {
            value = false;
            if (!IsHandleCreated)
                CreateHandle();
        }
        base.SetVisibleCore(value);
    }

    private static int ReadSetting(string name, int fallback)
    {
        try
        {
            using (RegistryKey k = Registry.CurrentUser.OpenSubKey(SettingsKey))
            {
                if (k == null)
                    return fallback;
                object v = k.GetValue(name);
                if (v == null)
                    return fallback;
                return Convert.ToInt32(v);
            }
        }
        catch (Exception)
        {
            return fallback;
        }
    }

    private static void WriteSetting(string name, int value)
    {
        try
        {
            using (RegistryKey k = Registry.CurrentUser.CreateSubKey(SettingsKey))
            {
                if (k != null)
                    k.SetValue(name, value, RegistryValueKind.DWord);
            }
        }
        catch (Exception)
        {
        }
    }

    // ================================================================ 界面
    private void BuildUi()
    {
        Text = AppTitle + "   ——   " + Watermark;
        ClientSize = new Size(820, 720);
        MinimumSize = new Size(660, 480);
        StartPosition = FormStartPosition.CenterScreen;
        Font = new Font("Microsoft YaHei UI", 9F);
        AutoScaleMode = AutoScaleMode.Font;
        BackColor = Color.FromArgb(232, 241, 250);
        DoubleBuffered = true;

        // 左上角水印图（圆角头像样式）
        _wm = new PictureBox();
        _wm.Location = new Point(22, 10);
        _wm.Size = new Size(64, 64);
        _wm.SizeMode = PictureBoxSizeMode.Zoom;
        _wm.BackColor = Color.Transparent;
        _wm.TabStop = false;
        if (_wmImage != null)
            _wm.Image = _wmImage;
        Controls.Add(_wm);

        _dot = new Label();
        _dot.Text = "●";
        _dot.Font = new Font("Segoe UI", 20F);
        _dot.ForeColor = Color.Gray;
        _dot.BackColor = Color.Transparent;
        _dot.Location = new Point(98, 16);
        _dot.Size = new Size(32, 40);
        _dot.TextAlign = ContentAlignment.MiddleCenter;
        Controls.Add(_dot);

        _stateText = new Label();
        _stateText.Text = "检查中…";
        _stateText.Font = new Font("Microsoft YaHei UI", 16F, FontStyle.Bold);
        _stateText.ForeColor = Color.FromArgb(27, 48, 78);
        _stateText.BackColor = Color.Transparent;
        _stateText.Location = new Point(134, 12);
        _stateText.Size = new Size(320, 42);
        _stateText.TextAlign = ContentAlignment.MiddleLeft;
        Controls.Add(_stateText);

        _detail = new Label();
        _detail.Text = "";
        _detail.ForeColor = Color.FromArgb(70, 92, 120);
        _detail.BackColor = Color.Transparent;
        _detail.Location = new Point(100, 62);
        _detail.Size = new Size(380, 36);
        _detail.Anchor = AnchorStyles.Top | AnchorStyles.Left;
        Controls.Add(_detail);

        const int margin = 26;
        const int gap = 10;
        int btnW = (ClientSize.Width - margin * 2 - gap * 4) / 5;
        _btnLogin = MakeButton("立即认证", margin, 270, btnW, BtnLogin_Click, true);
        _btnLogout = MakeButton("注销 / 下线", margin + (btnW + gap) * 1, 270, btnW, BtnLogout_Click, false);
        _btnRecon = MakeButton("探测门户", margin + (btnW + gap) * 2, 270, btnW, BtnRecon_Click, false);
        _btnConfig = MakeButton("设置", margin + (btnW + gap) * 3, 270, btnW, BtnConfig_Click, false);
        _btnClear = MakeButton("清空日志", margin + (btnW + gap) * 4, 270, btnW, BtnClear_Click, false);

        _chkWatch = new CheckBox();
        _chkWatch.Text = "开启守护 —— 掉线后自动重连";
        _chkWatch.Location = new Point(margin, 314);
        _chkWatch.AutoSize = true;
        _chkWatch.BackColor = Color.Transparent;
        _chkWatch.ForeColor = Color.FromArgb(40, 62, 92);
        _chkWatch.CheckedChanged += ChkWatch_Changed;
        Controls.Add(_chkWatch);

        _chkAutoStart = new CheckBox();
        _chkAutoStart.Text = "开机自动启动";
        _chkAutoStart.Location = new Point(ClientSize.Width / 2, 314);
        _chkAutoStart.AutoSize = true;
        _chkAutoStart.BackColor = Color.Transparent;
        _chkAutoStart.ForeColor = Color.FromArgb(40, 62, 92);
        _chkAutoStart.Checked = IsAutoStartEnabled();
        _chkAutoStart.CheckedChanged += ChkAutoStart_Changed;
        Controls.Add(_chkAutoStart);

        _logTitle = new Label();
        _logTitle.Text = "运行日志";
        _logTitle.Font = new Font("Microsoft YaHei UI", 9F, FontStyle.Bold);
        _logTitle.ForeColor = Color.FromArgb(60, 85, 118);
        _logTitle.BackColor = Color.Transparent;
        _logTitle.Location = new Point(margin, 360);
        _logTitle.AutoSize = true;
        Controls.Add(_logTitle);

        _log = new TextBox();
        _log.Multiline = true;
        _log.ReadOnly = true;
        _log.ScrollBars = ScrollBars.Both;
        _log.WordWrap = false;
        _log.BorderStyle = BorderStyle.None;
        _log.BackColor = Color.FromArgb(255, 253, 249);
        _log.ForeColor = Color.FromArgb(45, 55, 70);
        _log.Font = new Font("Consolas", 9.5F);
        _log.Location = new Point(margin, 382);
        _log.Size = new Size(ClientSize.Width - margin * 2, ClientSize.Height - 416);
        _log.Anchor = AnchorStyles.Top | AnchorStyles.Bottom
                    | AnchorStyles.Left | AnchorStyles.Right;
        Controls.Add(_log);

        _statusBar = new StatusStrip();
        _statusBar.BackColor = Color.FromArgb(245, 249, 255);
        _statusText = new ToolStripStatusLabel("就绪");
        _statusText.Spring = true;               // 状态文字占满，水印被挤到右边
        _statusText.TextAlign = ContentAlignment.MiddleLeft;
        _statusText.ForeColor = Color.FromArgb(70, 92, 120);
        _statusBar.Items.Add(_statusText);
        // 常驻水印：谁做的、找谁，一眼看得到
        ToolStripStatusLabel _mark = new ToolStripStatusLabel(Watermark);
        _mark.ForeColor = Color.FromArgb(120, 140, 165);
        _statusBar.Items.Add(_mark);
        _statusBar.SizingGrip = false;
        Controls.Add(_statusBar);

        LayoutActionControls();
    }

    /// <summary>窗口变宽/变窄时让五个胶囊按钮和日志区跟着重排。</summary>
    private void LayoutActionControls()
    {
        if (_btnLogin == null)
            return;
        const int margin = 26;
        const int gap = 10;
        const int y = 270;
        const int h = 38;
        int usable = Math.Max(300, ClientSize.Width - margin * 2);
        int btnW = Math.Max(80, (usable - gap * 4) / 5);
        Button[] buttons = { _btnLogin, _btnLogout, _btnRecon, _btnConfig, _btnClear };
        for (int i = 0; i < buttons.Length; i++)
        {
            if (buttons[i] != null)
                buttons[i].SetBounds(margin + i * (btnW + gap), y, btnW, h);
        }

        int checkY = y + h + 6;
        if (_chkWatch != null)
            _chkWatch.Location = new Point(margin, checkY);
        if (_chkAutoStart != null)
            _chkAutoStart.Location = new Point(Math.Max(300, ClientSize.Width / 2), checkY);

        if (_log != null)
        {
            const int logTop = 382;
            int logH = Math.Max(36, ClientSize.Height - logTop - 34);
            _log.SetBounds(margin, logTop, Math.Max(200, ClientSize.Width - margin * 2), logH);
        }
    }

    /// <summary>按当前屏幕可用区域限制窗口大小，避免小屏被任务栏/边缘裁掉。</summary>
    private void FitToWorkingArea()
    {
        Screen sc = Screen.PrimaryScreen;
        if (sc == null)
            return;
        Rectangle wa = sc.WorkingArea;
        int maxW = Math.Max(620, wa.Width - 80);
        int maxH = Math.Max(450, wa.Height - 100);
        int w = Math.Min(820, maxW);
        int h = Math.Min(720, maxH);
        if (ClientSize.Width != w || ClientSize.Height != h)
            ClientSize = new Size(w, h);
        LayoutActionControls();
    }

    private Button MakeButton(string text, int x, int y, int w, EventHandler onClick, bool primary)
    {
        Button b = new Button();
        b.Text = text;
        b.Location = new Point(x, y);
        b.Size = new Size(w, 38);
        b.FlatStyle = FlatStyle.Flat;
        b.FlatAppearance.BorderSize = 0;
        b.UseVisualStyleBackColor = false;
        b.BackColor = primary ? Color.FromArgb(61, 139, 253) : Color.FromArgb(246, 250, 255);
        b.ForeColor = primary ? Color.White : Color.FromArgb(40, 70, 110);
        b.FlatAppearance.MouseOverBackColor = primary
            ? Color.FromArgb(42, 118, 232)
            : Color.FromArgb(232, 243, 255);
        b.FlatAppearance.MouseDownBackColor = primary
            ? Color.FromArgb(33, 102, 208)
            : Color.FromArgb(214, 232, 252);
        b.Font = new Font("Microsoft YaHei UI", 9.5F, primary ? FontStyle.Bold : FontStyle.Regular);
        b.Cursor = Cursors.Hand;
        b.Click += onClick;
        b.Resize += delegate { ApplyPillRegion(b); };
        ApplyPillRegion(b);
        Controls.Add(b);
        return b;
    }

    private static void ApplyPillRegion(Button b)
    {
        if (b.Width <= 1 || b.Height <= 1)
            return;
        using (GraphicsPath path = RoundedRect(new Rectangle(0, 0, b.Width, b.Height), b.Height / 2))
        {
            Region old = b.Region;
            b.Region = new Region(path);
            if (old != null)
                old.Dispose();
        }
    }

    private void LoadUiImages()
    {
        _bgImage = LoadEmbeddedImage("CampusBg.jpg");
        Image wm = LoadEmbeddedImage("CampusWatermark.jpg");
        if (wm != null)
        {
            _wmImage = MakeAvatar(wm, 124);
            wm.Dispose();
        }
    }

    private static Image LoadEmbeddedImage(string name)
    {
        try
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            using (Stream st = asm.GetManifestResourceStream(name))
            {
                if (st != null)
                {
                    using (Image tmp = Image.FromStream(st))
                        return new Bitmap(tmp);
                }
            }
        }
        catch (Exception)
        {
        }
        return null;
    }

    private static Image MakeAvatar(Image src, int size)
    {
        Bitmap bmp = new Bitmap(size, size, PixelFormat.Format32bppArgb);
        using (Graphics g = Graphics.FromImage(bmp))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            g.Clear(Color.Transparent);

            Rectangle inner = new Rectangle(4, 4, size - 8, size - 8);
            int s = Math.Min(src.Width, src.Height);
            Rectangle crop = new Rectangle((src.Width - s) / 2, (src.Height - s) / 2, s, s);
            using (GraphicsPath p = RoundedRect(inner, size / 5))
            {
                using (SolidBrush shadow = new SolidBrush(Color.FromArgb(35, 20, 40, 70)))
                using (GraphicsPath shadowPath = RoundedRect(
                    new Rectangle(inner.X, inner.Y + 3, inner.Width, inner.Height), size / 5))
                    g.FillPath(shadow, shadowPath);
                g.SetClip(p);
                g.DrawImage(src, inner, crop, GraphicsUnit.Pixel);
                g.ResetClip();
                using (Pen pen = new Pen(Color.FromArgb(240, 255, 255, 255), 3f))
                    g.DrawPath(pen, p);
            }
        }
        return bmp;
    }

    // 背景图铺满窗口；控制区垫毛玻璃卡片：先模糊卡片背后的背景，再蒙半透明白。
    protected override void OnPaintBackground(PaintEventArgs e)
    {
        if (_bgImage == null)
        {
            base.OnPaintBackground(e);
            return;
        }
        Graphics g = e.Graphics;
        Rectangle area = ClientRectangle;
        if (area.Width <= 0 || area.Height <= 0)
            return;
        DrawCoverImage(g, _bgImage, area);
        using (SolidBrush veil = new SolidBrush(Color.FromArgb(34, 255, 255, 255)))
            g.FillRectangle(veil, area);
        EnsureBlurCache(area.Size);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        if (_bgImage == null || _wm == null || _log == null || _chkWatch == null)
            return;
        Graphics g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        EnsureBlurCache(ClientSize);

        Rectangle statusCard = Rectangle.FromLTRB(
            _wm.Left - 10, _wm.Top - 6,
            Math.Max(_detail.Right + 10, _wm.Right + 10),
            _detail.Bottom + 8);
        DrawGlassCard(g, statusCard, 22, 150);

        Rectangle actionCard = Rectangle.FromLTRB(
            _btnLogin.Left - 10, _btnLogin.Top - 9,
            _log.Right + 10,
            Math.Max(_chkWatch.Bottom, _chkAutoStart.Bottom) + 9);
        DrawGlassCard(g, actionCard, 22, 158);

        Rectangle logCard = Rectangle.FromLTRB(
            _logTitle.Left - 10, _logTitle.Top - 6,
            _log.Right + 10, _log.Bottom + 8);
        DrawGlassCard(g, logCard, 22, 176);
    }

    private static void DrawCoverImage(Graphics g, Image img, Rectangle area)
    {
        if (img == null || area.Width <= 0 || area.Height <= 0)
            return;
        float scale = Math.Max((float)area.Width / img.Width,
                               (float)area.Height / img.Height);
        int w = (int)Math.Ceiling(img.Width * scale) + 1;
        int h = (int)Math.Ceiling(img.Height * scale) + 1;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        g.DrawImage(img, new Rectangle(area.X + (area.Width - w) / 2,
                                       area.Y + (area.Height - h) / 2, w, h));
    }

    /// <summary>把背景缩到 1/16 再放大回来，得到一张和窗口等大的柔焦底图，供卡片取样。</summary>
    private void EnsureBlurCache(Size size)
    {
        if (_bgImage == null || size.Width <= 0 || size.Height <= 0)
            return;
        if (_blurCache != null && _blurCacheSize == size)
            return;
        if (_blurCache != null)
            _blurCache.Dispose();

        int sw = Math.Max(1, size.Width / 16);
        int sh = Math.Max(1, size.Height / 16);
        using (Bitmap small = new Bitmap(sw, sh, PixelFormat.Format32bppArgb))
        {
            using (Graphics gs = Graphics.FromImage(small))
                DrawCoverImage(gs, _bgImage, new Rectangle(0, 0, sw, sh));

            _blurCache = new Bitmap(size.Width, size.Height, PixelFormat.Format32bppArgb);
            using (Graphics g = Graphics.FromImage(_blurCache))
            {
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.DrawImage(small, new Rectangle(0, 0, size.Width, size.Height));
            }
        }
        _blurCacheSize = size;
    }

    private void DrawGlassCard(Graphics g, Rectangle r, int radius, int alpha)
    {
        if (r.Width <= 4 || r.Height <= 4)
            return;
        Rectangle shadow = new Rectangle(r.X, r.Y + 5, r.Width, r.Height);
        using (GraphicsPath sp = RoundedRect(shadow, radius))
        using (SolidBrush sb = new SolidBrush(Color.FromArgb(30, 20, 40, 70)))
            g.FillPath(sb, sp);
        using (GraphicsPath p = RoundedRect(r, radius))
        {
            GraphicsState state = g.Save();
            g.SetClip(p, CombineMode.Intersect);
            if (_blurCache != null)
            {
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.DrawImage(_blurCache, r, r, GraphicsUnit.Pixel);
            }
            using (SolidBrush fill = new SolidBrush(Color.FromArgb(alpha, 255, 255, 255)))
                g.FillRectangle(fill, r);
            g.Restore(state);
            using (Pen border = new Pen(Color.FromArgb(205, 255, 255, 255), 1.3f))
                g.DrawPath(border, p);
        }
    }

    private static GraphicsPath RoundedRect(Rectangle r, int radius)
    {
        GraphicsPath path = new GraphicsPath();
        int d = radius * 2;
        if (d <= 0)
        {
            path.AddRectangle(r);
            return path;
        }
        path.AddArc(r.X, r.Y, d, d, 180, 90);
        path.AddArc(r.Right - d, r.Y, d, d, 270, 90);
        path.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
        path.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    // ================================================================ 图标
    private void LoadIcons()
    {
        _icoApp = LoadEmbeddedIcon();
        if (_icoApp != null)
            Icon = _icoApp;

        // 托盘：在线用彩图，离线用另一张图转灰白，未知用在线图灰白
        Image trayImg = LoadEmbeddedImage("CampusTray.jpg");
        Image offImg = LoadEmbeddedImage("CampusOffline.jpg");
        _icoOnline = trayImg != null
            ? MakeImageIcon(trayImg, false)
            : MakeDotIcon(Color.FromArgb(34, 177, 76));
        _icoOffline = offImg != null
            ? MakeImageIcon(offImg, true)
            : MakeDotIcon(Color.FromArgb(220, 60, 60));
        _icoUnknown = trayImg != null
            ? MakeImageIcon(trayImg, true)
            : MakeDotIcon(Color.FromArgb(150, 150, 155));
        if (trayImg != null) trayImg.Dispose();
        if (offImg != null) offImg.Dispose();

        _tray = new NotifyIcon();
        _tray.Icon = _icoUnknown;
        _tray.Text = "校园网自动认证";
        _tray.Visible = true;
        _tray.DoubleClick += delegate { RestoreWindow(); };

        ContextMenuStrip menu = new ContextMenuStrip();
        menu.Items.Add("显示主窗口", null, delegate { RestoreWindow(); });
        menu.Items.Add("立即认证", null, delegate { BtnLogin_Click(null, null); });
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("退出", null, delegate { RealExit(); });
        _tray.ContextMenuStrip = menu;
    }

    private static Icon LoadEmbeddedIcon()
    {
        try
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            using (Stream st = asm.GetManifestResourceStream("CampusIcon.ico"))
            {
                if (st != null)
                    return new Icon(st);
            }
        }
        catch (Exception)
        {
        }
        return null;
    }

    [DllImport("user32.dll")]
    private static extern bool DestroyIcon(IntPtr handle);

    /// <summary>把图片居中裁成方形，做成 32x32 托盘图标；gray=true 时去色并蒙白，做灰白离线态。</summary>
    private static Icon MakeImageIcon(Image src, bool gray)
    {
        Bitmap bmp = new Bitmap(32, 32, PixelFormat.Format32bppArgb);
        try
        {
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.Clear(Color.Transparent);
                g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.PixelOffsetMode = PixelOffsetMode.HighQuality;

                Rectangle target = new Rectangle(1, 1, 30, 30);
                int s = Math.Min(src.Width, src.Height);
                int cx = (src.Width - s) / 2;
                int cy = (src.Height - s) / 2;
                using (GraphicsPath clip = RoundedRect(target, 15))
                {
                    g.SetClip(clip);
                    if (gray)
                    {
                        ColorMatrix cm = new ColorMatrix(new float[][]
                        {
                            new float[] { 0.30f, 0.30f, 0.30f, 0, 0 },
                            new float[] { 0.59f, 0.59f, 0.59f, 0, 0 },
                            new float[] { 0.11f, 0.11f, 0.11f, 0, 0 },
                            new float[] { 0, 0, 0, 1, 0 },
                            new float[] { 0, 0, 0, 0, 1 }
                        });
                        using (ImageAttributes ia = new ImageAttributes())
                        {
                            ia.SetColorMatrix(cm);
                            g.DrawImage(src, target, cx, cy, s, s, GraphicsUnit.Pixel, ia);
                        }
                        using (SolidBrush veil = new SolidBrush(Color.FromArgb(138, 248, 250, 253)))
                            g.FillRectangle(veil, target);
                    }
                    else
                    {
                        g.DrawImage(src, target, cx, cy, s, s, GraphicsUnit.Pixel);
                    }
                    g.ResetClip();
                }
                using (Pen border = new Pen(Color.FromArgb(190, 255, 255, 255), 1.2f))
                    g.DrawEllipse(border, 1, 1, 30, 30);
            }
            IntPtr h = bmp.GetHicon();
            try
            {
                using (Icon tmp = Icon.FromHandle(h))
                    return (Icon)tmp.Clone();
            }
            finally
            {
                DestroyIcon(h);
            }
        }
        catch (Exception)
        {
            return gray ? MakeDotIcon(Color.FromArgb(170, 170, 175))
                        : MakeDotIcon(Color.FromArgb(34, 177, 76));
        }
        finally
        {
            bmp.Dispose();
        }
    }

    /// <summary>画一个状态圆点当托盘图标：绿=在线，红=离线，灰=未知。</summary>
    private static Icon MakeDotIcon(Color color)
    {
        Bitmap bmp = new Bitmap(32, 32);
        try
        {
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                g.Clear(Color.Transparent);
                using (Brush b = new SolidBrush(color))
                    g.FillEllipse(b, 4, 4, 24, 24);
                using (Pen p = new Pen(Color.FromArgb(140, 0, 0, 0), 2f))
                    g.DrawEllipse(p, 4, 4, 24, 24);
            }
            IntPtr h = bmp.GetHicon();
            try
            {
                using (Icon tmp = Icon.FromHandle(h))
                    return (Icon)tmp.Clone();
            }
            finally
            {
                DestroyIcon(h);
            }
        }
        catch (Exception)
        {
            return SystemIcons.Application;
        }
        finally
        {
            bmp.Dispose();
        }
    }

    // ================================================================ 状态
    private void RefreshStatus(bool firstTime)
    {
        if (!CampusCore.Ready)
        {
            SetState(null, "不可用");
            _detail.Text = CampusCore.InitError.Replace("\r\n", "  ");
            _detail.ForeColor = Color.Firebrick;
            return;
        }
        if (_busy || _refreshing)
            return;
        // 开机那几秒 python 冷启动、杀软扫描会让一次 status 跑满 20 秒；
        // 8 秒一个 tick 又发一个，进程就这么堆起来（无网时每个还要
        // 3×8 秒超时），越堆越慢。上一发没回来就跳过这一拍。
        _refreshing = true;

        ThreadPool.QueueUserWorkItem(delegate
        {
            // 必须用 RunCaptureJson：stdout 单独收，才能原样当 JSON 解析。
            // 用 RunCapture 会把 stderr（日志/自检横幅）混进来，解析必炸。
            string output, errout;
            int code = CampusCore.RunCaptureJson(new string[] { "status", "--json" },
                                                 20000, out output, out errout);
            Dictionary<string, object> d = null;
            try
            {
                JavaScriptSerializer ser = new JavaScriptSerializer();
                d = ser.DeserializeObject(output) as Dictionary<string, object>;
            }
            catch (Exception)
            {
            }
            // 解析失败时把 stderr 一起显示出来，方便定位（成功时用不着）
            string raw = (output == null ? "" : output);
            if (d == null && !string.IsNullOrEmpty(errout))
                raw = raw + "\r\n---- 日志(stderr) ----\r\n" + errout;
            try
            {
                BeginInvoke((MethodInvoker)delegate
                {
                    _refreshing = false;
                    ApplyStatus(d, raw, code);
                });
            }
            catch (Exception)
            {
                // 窗体已经没了，BeginInvoke 会抛；直接放行，别把标志卡死
                _refreshing = false;
            }
        });
    }

    private void ApplyStatus(Dictionary<string, object> d, string raw, int code)
    {
        if (d == null)
        {
            SetState(null, "读取状态失败");
            _detail.Text = Trim(raw);
            return;
        }

        bool online = ToBool(d, "online");
        string ip = ToStr(d, "ip");
        string gw = ToStr(d, "gateway");
        string portal = ToStr(d, "portal");
        string cfgErr = ToStr(d, "config_error");
        string user = ToStr(d, "username");
        bool hasPw = ToBool(d, "has_password");
        string lof = ToStr(d, "logout_first");

        SetState(online, online ? "在线" : "离线");

        if (online)
        {
            string s = "本机 IP " + (ip.Length > 0 ? ip : "?")
                     + "    网关 " + (gw.Length > 0 ? gw : "?");
            _detail.Text = s;
            _detail.ForeColor = Color.FromArgb(100, 100, 110);
        }
        else
        {
            string s = portal.Length > 0 ? ("被门户拦截: " + portal)
                                         : "连不上外网，也没探测到门户";
            _detail.Text = s;
            _detail.ForeColor = Color.FromArgb(180, 90, 0);
        }

        string warn = "";
        if (cfgErr.Length > 0)
            warn = "配置文件有问题 —— 点「打开配置」检查";
        else if (user.Length == 0)
            warn = "还没填学号";
        else if (!hasPw)
            warn = "还没设密码";
        if (warn.Length > 0)
        {
            _detail.Text += "     ⚠ " + warn;
            _detail.ForeColor = Color.Firebrick;
            if (code == 0)
                SetState(false, "配置不完整");

            // 开机自启时配置不全 → 光缩在托盘里用户根本不知道，把窗口亮出来
            if (_autoStart && !_configWarned)
            {
                _configWarned = true;
                AppendLog("[警告] 配置不完整（" + warn + "），开机自动认证不会生效。");
                RestoreWindow();
                _tray.ShowBalloonTip(5000, "校园网自动认证没配好",
                                     warn + "，打开程序填一下。",
                                     ToolTipIcon.Warning);
            }
        }

        if (lof == "always")
            _statusText.Text = "就绪 —— 认证前会先注销（针对 BRAS 残留旧会话）";
        else
            _statusText.Text = "就绪";
    }

    private void SetState(bool? online, string text)
    {
        _stateText.Text = text;
        if (online == true)
        {
            _dot.ForeColor = Color.FromArgb(34, 177, 76);
            _tray.Icon = _icoOnline;
            _tray.Text = "校园网自动认证 —— 在线";
        }
        else if (online == false)
        {
            _dot.ForeColor = Color.FromArgb(220, 60, 60);
            _tray.Icon = _icoOffline;
            _tray.Text = "校园网自动认证 —— 离线";
        }
        else
        {
            _dot.ForeColor = Color.Gray;
            _tray.Icon = _icoUnknown;
            _tray.Text = "校园网自动认证 —— 状态未知";
        }

        // 状态发生变化时弹个气泡提示
        if (online.HasValue && _lastOnline.HasValue
            && _lastOnline.Value != online.Value)
        {
            if (online.Value)
                _tray.ShowBalloonTip(3000, "已恢复上网", "认证成功，网络通了。",
                                     ToolTipIcon.Info);
            else
                _tray.ShowBalloonTip(3000, "网络已断开",
                                     _chkWatch.Checked
                                        ? "守护正在自动重连…"
                                        : "勾选「开启守护」可以自动重连。",
                                     ToolTipIcon.Warning);
        }
        if (online.HasValue)
            _lastOnline = online;
    }

    // ================================================================ 动作
    private void BtnLogin_Click(object sender, EventArgs e)
    {
        RunAction(new string[] { "login", "-v" }, "正在认证…");
    }

    private void BtnLogout_Click(object sender, EventArgs e)
    {
        RunAction(new string[] { "logout", "-v" }, "正在注销…");
    }

    private void BtnRecon_Click(object sender, EventArgs e)
    {
        RunAction(new string[] { "recon" }, "正在探测门户…");
    }

    private void RunAction(string[] args, string statusText)
    {
        if (_busy || !CampusCore.Ready)
            return;
        _busy = true;
        SetButtonsEnabled(false);
        _statusText.Text = statusText;
        AppendLog("> campus_auth.py " + string.Join(" ", args));

        ThreadPool.QueueUserWorkItem(delegate
        {
            string output;
            int code = CampusCore.RunCapture(args, 180000, out output);
            try
            {
                BeginInvoke((MethodInvoker)delegate
                {
                    AppendLog(output.TrimEnd());
                    AppendLog("（退出码 " + code + "）");
                    _busy = false;
                    SetButtonsEnabled(true);
                    _statusText.Text = "就绪";
                    RefreshStatus(false);
                });
            }
            catch (Exception)
            {
            }
        });
    }

    private void BtnConfig_Click(object sender, EventArgs e)
    {
        string cfg = Path.Combine(CampusCore.BaseDir, "config.ini");
        using (SettingsDialog dlg = new SettingsDialog(cfg, _bgImage))
        {
            if (dlg.ShowDialog(this) != DialogResult.OK)
                return;
        }

        AppendLog("设置已保存。");
        _configWarned = false;
        if (_chkWatch.Checked)
        {
            AppendLog("正在重启守护，让新配置生效…");
            StopWatch();
            StartWatch();
        }
        RefreshStatus(true);
    }

    private void BtnClear_Click(object sender, EventArgs e)
    {
        _log.Clear();
    }

    // ---------------------------------------------------------------- 守护
    private void ChkWatch_Changed(object sender, EventArgs e)
    {
        if (_suppressToggle)
            return;
        if (_chkWatch.Checked)
            StartWatch();
        else
            StopWatch();
    }

    private void StartWatch()
    {
        if (_watch != null)
            return;
        _watchWanted = true;      // 先把"意图"记住，失败也要留着，好重试

        if (!CampusCore.Ready)
        {
            AppendLog("[等待] Python 还没就绪: "
                      + CampusCore.InitError.Replace("\r\n", " ")
                      + " —— 稍后自动重试");
            ScheduleWatchRetry();
            return;
        }

        WriteSetting("Watch", 1);
        try
        {
            AppendLog("--- 开启守护：掉线后自动重连 ---");
            _watch = CampusCore.Start(new string[] { "watch", "-v" }, true);

            // 挂到 Job 上：GUI 万一被强杀/崩溃，watch 会跟着一起死，
            // 不会变成孤儿跟下一个实例抢着认证。
            string jobErr;
            if (CampusCore.AssignToJob(_watch, out jobErr))
                AppendLog("（守护已绑定到本程序，关掉本程序它会一起退出）");
            else
                AppendLog("[警告] 守护未能绑定到本程序（" + jobErr
                          + "），异常退出时可能残留进程");

            _watch.OutputDataReceived += OnWatchData;
            _watch.ErrorDataReceived += OnWatchData;
            _watch.Exited += OnWatchExited;
            _watch.EnableRaisingEvents = true;
            _watch.BeginOutputReadLine();
            _watch.BeginErrorReadLine();
            _statusText.Text = "守护运行中 —— 关闭窗口会缩到托盘";
            _watchRetries = 0;
            _restartTimer.Interval = 10000;   // 恢复默认重启间隔
        }
        catch (Exception ex)
        {
            // 关键修复：这里以前是"放弃治疗"——把 _watchWanted 置 false、
            // 复选框取消，然后什么都不做。开机瞬间 Process.Start 失败
            // （python 冷启动、文件被杀软扫描、磁盘还没醒）就会变成
            // "自启了但永远不认证"，只能手动再开一次。
            // 现在改成：保留意图，退避重试。
            AppendLog("[错误] 开启守护失败: " + ex.Message + " —— 稍后自动重试");
            _watch = null;
            ScheduleWatchRetry();
        }
    }

    /// <summary>守护启动失败后的退避重试（10/20/30/40/50/60 秒，封顶 60）。</summary>
    private void ScheduleWatchRetry()
    {
        if (!_watchWanted)
            return;
        int delay = 10 * (1 + Math.Min(_watchRetries, 5));   // 10,20,30,40,50,60
        _watchRetries++;
        _restartTimer.Stop();
        _restartTimer.Interval = delay * 1000;
        _restartTimer.Start();
    }

    private void StopWatch()
    {
        _watchWanted = false;
        WriteSetting("Watch", 0);
        _restartTimer.Stop();
        Process p = _watch;
        _watch = null;
        if (p == null)
            return;
        try { if (!p.HasExited) p.Kill(); }
        catch (Exception) { }
        AppendLog("--- 已停止守护 ---");
    }

    private void OnWatchData(object sender, DataReceivedEventArgs e)
    {
        if (e.Data == null)
            return;
        AppendLog(e.Data);
    }

    private void OnWatchExited(object sender, EventArgs e)
    {
        try
        {
            BeginInvoke((MethodInvoker)delegate
            {
                if (!_watchWanted)
                    return;                    // 是我们主动停的
                _watch = null;
                // 守护不应该死。真死了就自己拉起来，别让"自动重连"名存实亡。
                // 用与启动失败同一套退避：守护要是刚起来就秒退（python 坏了、
                // 配置炸了），10 秒一次无限重启只会把日志刷满。
                AppendLog("--- 守护进程意外退出，稍后自动重启 ---");
                ScheduleWatchRetry();
            });
        }
        catch (Exception)
        {
        }
    }

    // ---------------------------------------------------------------- 自启
    private static bool IsAutoStartEnabled()
    {
        try
        {
            using (RegistryKey k = Registry.CurrentUser.OpenSubKey(RunKey))
            {
                if (k == null)
                    return false;
                return k.GetValue(RunValue) != null;
            }
        }
        catch (Exception)
        {
            return false;
        }
    }

    private void ChkAutoStart_Changed(object sender, EventArgs e)
    {
        try
        {
            using (RegistryKey k = Registry.CurrentUser.CreateSubKey(RunKey))
            {
                if (k == null)
                    throw new InvalidOperationException("打不开注册表项");
                if (_chkAutoStart.Checked)
                {
                    // 必须带 --autostart：否则开机后只是个普通 GUI，
                    // 守护不会自动开，等于"开机自启但不会自动连接"。
                    k.SetValue(RunValue,
                               CampusCore.Quote(Application.ExecutablePath)
                               + " --autostart");
                    AppendLog("已设为开机自动启动（开机会自动开守护并缩到托盘）。");

                    // 自启的意义就是自动连上，所以顺手把守护也勾上，避免出现
                    // "勾了开机自启、却没开守护"这种什么都不会发生的组合。
                    if (!_chkWatch.Checked)
                    {
                        AppendLog("顺便开启了守护 —— 否则开机后不会自动认证。");
                        _chkWatch.Checked = true;
                    }
                }
                else
                {
                    k.DeleteValue(RunValue, false);
                    AppendLog("已取消开机自动启动。");
                }
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show("设置开机自启失败: " + ex.Message,
                            "校园网自动认证", MessageBoxButtons.OK,
                            MessageBoxIcon.Warning);
        }
    }

    // ================================================================ 杂项
    private static readonly object _logFileGate = new object();

    /// <summary>把界面日志同时落一份到 gui.log。
    ///
    /// 为什么必须有：界面日志只活在 TextBox 里，进程一关就没了。
    /// 而"开机没自动连"这种问题恰好发生在用户不在电脑前的时候，
    /// 事后回来只能看到"好像没连上"，没有任何证据可查。
    /// 这份文件是唯一能回答"GUI 那几秒到底做了什么"的东西。
    /// </summary>
    private static void AppendLogFile(string text)
    {
        try
        {
            string dir = CampusCore.BaseDir;
            if (string.IsNullOrEmpty(dir))
                return;
            string p = Path.Combine(dir, "gui.log");
            string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + " "
                        + text.Replace("\r\n", " ").Replace("\n", " ").Trim()
                        + "\r\n";
            lock (_logFileGate)
            {
                try
                {
                    FileInfo fi = new FileInfo(p);
                    if (fi.Exists && fi.Length > 2 * 1024 * 1024)
                    {
                        string old = p + ".1";
                        if (File.Exists(old)) File.Delete(old);
                        File.Move(p, old);
                    }
                }
                catch (Exception)
                {
                }
                File.AppendAllText(p, line, Encoding.UTF8);
            }
        }
        catch (Exception)
        {
        }
    }

    private void AppendLog(string text)
    {
        if (text == null || text.Length == 0)
            return;
        if (InvokeRequired)
        {
            try { BeginInvoke((MethodInvoker)delegate { AppendLog(text); }); }
            catch (Exception) { }
            return;
        }
        AppendLogFile(text);
        // 日志别无限涨：超过 30 万字符就砍掉前面一半
        if (_log.TextLength > 300000)
            _log.Text = _log.Text.Substring(_log.TextLength - 150000);

        _log.AppendText(text.Replace("\n", "\r\n").Replace("\r\r\n", "\r\n")
                        + "\r\n");
        _log.SelectionStart = _log.TextLength;
        _log.ScrollToCaret();
    }

    private void SetButtonsEnabled(bool on)
    {
        _btnLogin.Enabled = on;
        _btnLogout.Enabled = on;
        _btnRecon.Enabled = on;
        _btnConfig.Enabled = on;
        _chkWatch.Enabled = on;
    }

    private void RestoreWindow()
    {
        _allowVisible = true;           // 自启时被 SetVisibleCore 拦着，这里放行
        ShowInTaskbar = true;
        Show();
        if (WindowState == FormWindowState.Minimized)
            WindowState = FormWindowState.Normal;
        Activate();
        BringToFront();
    }

    private void RealExit()
    {
        _reallyExit = true;
        StopWatch();                    // 会写 Watch=0，下次启动就别自动开了
        _timer.Stop();
        _restartTimer.Stop();
        if (_tray != null)
        {
            _tray.Visible = false;      // 不置 false 图标会残留在托盘里
            _tray.Dispose();
        }
        Close();
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        // 关闭窗口 = 缩到托盘，不退出（托盘型程序的惯例）。
        // 只有"确实要退出"或"系统强制"才放行，其余一律拦下。
        //
        // 补充：点 X 发的是 WM_SYSCOMMAND(SC_CLOSE)，WinForms 会把它转成
        // Close()，所以走得到这里。而**裸 WM_CLOSE**（例如 taskkill 不带 /f）
        // 会被 Form.WndProc 直接交给 DefWndProc 销毁窗口、根本不到这儿——
        // 那种情况下程序会直接退出，正好也符合"我要杀掉它"的预期。
        if (_reallyExit
            || e.CloseReason == CloseReason.WindowsShutDown
            || e.CloseReason == CloseReason.TaskManagerClosing)
        {
            base.OnFormClosing(e);
            return;
        }

        AppendLog("窗口关闭请求（原因: " + e.CloseReason + "）→ 缩到托盘");
        e.Cancel = true;
        Hide();
        _tray.ShowBalloonTip(2000, "校园网自动认证",
                             "程序还在后台跑（" +
                             (_chkWatch.Checked ? "守护已开启" : "守护未开启") +
                             "）。右键托盘图标可以退出。",
                             ToolTipIcon.Info);
    }

    private static string ToStr(Dictionary<string, object> d, string key)
    {
        object v;
        if (d == null || !d.TryGetValue(key, out v) || v == null)
            return "";
        return Convert.ToString(v);
    }

    private static bool ToBool(Dictionary<string, object> d, string key)
    {
        object v;
        if (d == null || !d.TryGetValue(key, out v) || v == null)
            return false;
        try { return Convert.ToBoolean(v); }
        catch (Exception) { return false; }
    }

    private static string Trim(string s)
    {
        if (s == null)
            return "";
        s = s.Trim();
        return s.Length > 600 ? s.Substring(0, 600) : s;
    }
}
