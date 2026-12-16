// SettingsDialog.cs —— 账号设置窗口（给不想手改 config.ini 的人用）

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Text;
using System.Windows.Forms;

internal sealed class SettingsDialog : Form
{
    private readonly string _cfgPath;
    private readonly Image _bg;

    private TextBox _user, _pass;
    private CheckBox _show;
    private ComboBox _vendor, _logout;
    private LinkLabel _advanced;
    private Button _save, _cancel;

    private sealed class Choice
    {
        public readonly string Value;
        public readonly string Label;

        public Choice(string value, string label)
        {
            Value = value;
            Label = label;
        }

        public override string ToString()
        {
            return Label;
        }
    }

    public SettingsDialog(string cfgPath, Image background)
    {
        _cfgPath = cfgPath;
        _bg = background;
        BuildUi();
        LoadValues();
    }

    private void BuildUi()
    {
        Text = "设置 —— 校园网认证助手";
        ClientSize = new Size(540, 470);
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        MinimizeBox = false;
        ShowInTaskbar = false;
        StartPosition = FormStartPosition.CenterParent;
        Font = new Font("Microsoft YaHei UI", 9F);
        BackColor = Color.FromArgb(245, 249, 255);
        DoubleBuffered = true;

        Label title = new Label();
        title.Text = "账号设置";
        title.Font = new Font("Microsoft YaHei UI", 16F, FontStyle.Bold);
        title.ForeColor = Color.FromArgb(27, 48, 78);
        title.BackColor = Color.Transparent;
        title.Location = new Point(32, 22);
        title.AutoSize = true;
        Controls.Add(title);

        Label sub = new Label();
        sub.Text = "填好账号和密码，点保存即可；守护开着时会自动重启。";
        sub.ForeColor = Color.FromArgb(70, 92, 120);
        sub.BackColor = Color.Transparent;
        sub.Location = new Point(34, 56);
        sub.Size = new Size(472, 22);
        Controls.Add(sub);

        Label lu = new Label();
        lu.Text = "学号 / 上网账号";
        lu.ForeColor = Color.FromArgb(55, 78, 108);
        lu.BackColor = Color.Transparent;
        lu.Location = new Point(34, 96);
        lu.AutoSize = true;
        Controls.Add(lu);

        _user = new TextBox();
        _user.AutoSize = false;
        _user.Location = new Point(34, 119);
        _user.Size = new Size(472, 30);
        _user.BorderStyle = BorderStyle.FixedSingle;
        _user.BackColor = Color.White;
        _user.ForeColor = Color.FromArgb(33, 50, 71);
        _user.Font = new Font("Microsoft YaHei UI", 10F);
        _user.TabIndex = 0;
        Controls.Add(_user);

        Label lp = new Label();
        lp.Text = "密码";
        lp.ForeColor = Color.FromArgb(55, 78, 108);
        lp.BackColor = Color.Transparent;
        lp.Location = new Point(34, 162);
        lp.AutoSize = true;
        Controls.Add(lp);

        _pass = new TextBox();
        _pass.AutoSize = false;
        _pass.Location = new Point(34, 185);
        _pass.Size = new Size(472, 30);
        _pass.BorderStyle = BorderStyle.FixedSingle;
        _pass.BackColor = Color.White;
        _pass.ForeColor = Color.FromArgb(33, 50, 71);
        _pass.Font = new Font("Microsoft YaHei UI", 10F);
        _pass.PasswordChar = '●';
        _pass.TabIndex = 1;
        Controls.Add(_pass);

        _show = new CheckBox();
        _show.Text = "显示密码";
        _show.ForeColor = Color.FromArgb(55, 78, 108);
        _show.BackColor = Color.Transparent;
        _show.Location = new Point(34, 221);
        _show.AutoSize = true;
        _show.TabIndex = 2;
        _show.CheckedChanged += delegate { _pass.PasswordChar = _show.Checked ? '\0' : '●'; };
        Controls.Add(_show);

        Label lv = new Label();
        lv.Text = "认证方式";
        lv.ForeColor = Color.FromArgb(55, 78, 108);
        lv.BackColor = Color.Transparent;
        lv.Location = new Point(34, 254);
        lv.AutoSize = true;
        Controls.Add(lv);

        _vendor = new ComboBox();
        _vendor.DropDownStyle = ComboBoxStyle.DropDownList;
        _vendor.Location = new Point(34, 277);
        _vendor.Size = new Size(228, 30);
        _vendor.Font = new Font("Microsoft YaHei UI", 9.5F);
        _vendor.TabIndex = 3;
        _vendor.Items.Add(new Choice("auto", "自动识别（推荐）"));
        _vendor.Items.Add(new Choice("autoform", "自动表单"));
        _vendor.Items.Add(new Choice("generic", "通用表单"));
        _vendor.Items.Add(new Choice("srun", "Srun"));
        _vendor.Items.Add(new Choice("ruijie", "锐捷"));
        _vendor.Items.Add(new Choice("toplion", "卓智"));
        Controls.Add(_vendor);

        Label ll = new Label();
        ll.Text = "认证前先注销";
        ll.ForeColor = Color.FromArgb(55, 78, 108);
        ll.BackColor = Color.Transparent;
        ll.Location = new Point(278, 254);
        ll.AutoSize = true;
        Controls.Add(ll);

        _logout = new ComboBox();
        _logout.DropDownStyle = ComboBoxStyle.DropDownList;
        _logout.Location = new Point(278, 277);
        _logout.Size = new Size(228, 30);
        _logout.Font = new Font("Microsoft YaHei UI", 9.5F);
        _logout.TabIndex = 4;
        _logout.Items.Add(new Choice("auto", "自动（失败后再试注销）"));
        _logout.Items.Add(new Choice("always", "每次都先注销"));
        _logout.Items.Add(new Choice("never", "从不注销"));
        Controls.Add(_logout);

        Label hint = new Label();
        hint.Text = "密码只保存在本机 config.ini。若系统设置了 CAMPUS_PASSWORD 环境变量，会优先使用环境变量。";
        hint.ForeColor = Color.FromArgb(96, 116, 142);
        hint.BackColor = Color.Transparent;
        hint.Font = new Font("Microsoft YaHei UI", 8.5F);
        hint.Location = new Point(34, 320);
        hint.Size = new Size(472, 40);
        Controls.Add(hint);

        _advanced = new LinkLabel();
        _advanced.Text = "高级设置：用记事本打开 config.ini";
        _advanced.AutoSize = true;
        _advanced.LinkColor = Color.FromArgb(57, 122, 210);
        _advanced.ActiveLinkColor = Color.FromArgb(36, 92, 172);
        _advanced.BackColor = Color.Transparent;
        _advanced.Location = new Point(34, 370);
        _advanced.TabIndex = 5;
        _advanced.LinkClicked += Advanced_LinkClicked;
        Controls.Add(_advanced);

        _cancel = MakeButton("取消", 326, 406, 88, false);
        _cancel.DialogResult = DialogResult.Cancel;
        _cancel.TabIndex = 7;
        Controls.Add(_cancel);

        _save = MakeButton("保存", 424, 406, 88, true);
        _save.TabIndex = 6;
        _save.Click += Save_Click;
        Controls.Add(_save);

        AcceptButton = _save;
        CancelButton = _cancel;
        ActiveControl = _user;
    }

    private Button MakeButton(string text, int x, int y, int w, bool primary)
    {
        Button b = new Button();
        b.Text = text;
        b.Location = new Point(x, y);
        b.Size = new Size(w, 36);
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
        b.Resize += delegate { ApplyPillRegion(b); };
        ApplyPillRegion(b);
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

    protected override void OnPaintBackground(PaintEventArgs e)
    {
        if (_bg == null)
        {
            base.OnPaintBackground(e);
            return;
        }
        Graphics g = e.Graphics;
        Rectangle area = ClientRectangle;
        if (area.Width <= 0 || area.Height <= 0)
            return;
        float scale = Math.Max((float)area.Width / _bg.Width,
                               (float)area.Height / _bg.Height);
        int w = (int)Math.Ceiling(_bg.Width * scale) + 1;
        int h = (int)Math.Ceiling(_bg.Height * scale) + 1;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.DrawImage(_bg, new Rectangle((area.Width - w) / 2, (area.Height - h) / 2, w, h));
        using (SolidBrush veil = new SolidBrush(Color.FromArgb(70, 255, 255, 255)))
            g.FillRectangle(veil, area);
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        base.OnPaint(e);
        if (_bg == null)
            return;
        Graphics g = e.Graphics;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        Rectangle card = new Rectangle(10, 10, ClientSize.Width - 20, ClientSize.Height - 20);
        Rectangle shadow = new Rectangle(card.X, card.Y + 5, card.Width, card.Height);
        using (GraphicsPath sp = RoundedRect(shadow, 22))
        using (SolidBrush sb = new SolidBrush(Color.FromArgb(30, 20, 40, 70)))
            g.FillPath(sb, sp);
        using (GraphicsPath p = RoundedRect(card, 22))
        {
            using (SolidBrush fill = new SolidBrush(Color.FromArgb(176, 255, 255, 255)))
                g.FillPath(fill, p);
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

    // ------------------------------------------------------------ 配置读写
    private void LoadValues()
    {
        Dictionary<string, string> v = ReadAuthValues(_cfgPath);
        string s;
        _user.Text = v.TryGetValue("username", out s) ? s : "";
        _pass.Text = v.TryGetValue("password", out s) ? s : "";
        string vendor = v.TryGetValue("vendor", out s) && s.Length > 0 ? s : "auto";
        string logout = v.TryGetValue("logout_first", out s) && s.Length > 0 ? s : "auto";
        SelectValue(_vendor, vendor);
        SelectValue(_logout, logout);
    }

    private static Dictionary<string, string> ReadAuthValues(string path)
    {
        Dictionary<string, string> d =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (!File.Exists(path))
            return d;
        try
        {
            string section = "";
            foreach (string raw in File.ReadAllLines(path, Encoding.UTF8))
            {
                string line = raw;
                if (line.Length > 0 && line[0] == '\uFEFF')
                    line = line.Substring(1);
                string t = line.Trim();
                if (t.Length >= 2 && t.StartsWith("[") && t.EndsWith("]"))
                {
                    section = t.Substring(1, t.Length - 2).Trim().ToLowerInvariant();
                    continue;
                }
                if (section != "auth" || t.Length == 0 || t.StartsWith(";") || t.StartsWith("#"))
                    continue;
                int eq = t.IndexOf('=');
                if (eq <= 0)
                    continue;
                string key = t.Substring(0, eq).Trim().ToLowerInvariant();
                string val = t.Substring(eq + 1).Trim();
                d[key] = val;
            }
        }
        catch (Exception)
        {
        }
        return d;
    }

    internal static void SaveValues(string path, string username, string password,
                                    string vendor, string logoutFirst)
    {
        string[] keys = { "username", "password", "vendor", "logout_first" };
        string[] vals =
        {
            Clean(username), Clean(password), Clean(vendor), Clean(logoutFirst)
        };
        List<string> lines = new List<string>();
        if (File.Exists(path))
        {
            string[] raw = File.ReadAllLines(path, Encoding.UTF8);
            for (int i = 0; i < raw.Length; i++)
            {
                string line = raw[i];
                if (i == 0 && line.Length > 0 && line[0] == '\uFEFF')
                    line = line.Substring(1);
                lines.Add(line);
            }
        }
        if (lines.Count == 0)
        {
            lines.Add("; 校园网自动认证配置");
            lines.Add("");
        }

        string section = "";
        bool inAuth = false;
        int authHeader = -1;
        int authEnd = -1;
        bool[] seen = new bool[keys.Length];

        for (int i = 0; i < lines.Count; i++)
        {
            string line = lines[i];
            string t = line.Trim();
            if (t.Length >= 2 && t.StartsWith("[") && t.EndsWith("]"))
            {
                if (inAuth && authEnd < 0)
                    authEnd = i;
                section = t.Substring(1, t.Length - 2).Trim().ToLowerInvariant();
                inAuth = section == "auth";
                if (inAuth && authHeader < 0)
                    authHeader = i;
                continue;
            }
            if (!inAuth || t.Length == 0 || t.StartsWith(";") || t.StartsWith("#"))
                continue;
            int eq = line.IndexOf('=');
            if (eq <= 0)
                continue;
            string key = line.Substring(0, eq).Trim().ToLowerInvariant();
            for (int k = 0; k < keys.Length; k++)
            {
                if (key == keys[k])
                {
                    string prefix = line.Substring(0, eq);
                    string indent = prefix.Substring(0, prefix.Length - prefix.TrimStart().Length);
                    lines[i] = indent + keys[k] + " = " + vals[k];
                    seen[k] = true;
                    break;
                }
            }
        }

        if (authHeader < 0)
        {
            if (lines.Count > 0 && lines[lines.Count - 1].Trim().Length > 0)
                lines.Add("");
            lines.Add("[auth]");
            for (int k = 0; k < keys.Length; k++)
            {
                lines.Add(keys[k] + " = " + vals[k]);
                seen[k] = true;
            }
        }
        else
        {
            if (authEnd < 0)
                authEnd = lines.Count;
            for (int k = 0; k < keys.Length; k++)
            {
                if (!seen[k])
                {
                    lines.Insert(authEnd, keys[k] + " = " + vals[k]);
                    authEnd++;
                }
            }
        }

        string dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir))
            Directory.CreateDirectory(dir);
        string tmp = path + ".saving.tmp";
        File.WriteAllText(tmp, string.Join(Environment.NewLine, lines.ToArray())
                             + Environment.NewLine, new UTF8Encoding(false));
        try
        {
            if (File.Exists(path))
            {
                string bak = path + ".saving.bak";
                if (File.Exists(bak))
                    File.Delete(bak);
                try
                {
                    File.Replace(tmp, path, bak, true);
                }
                catch (Exception)
                {
                    File.Copy(tmp, path, true);
                    File.Delete(tmp);
                }
                if (File.Exists(bak))
                    File.Delete(bak);
            }
            else
            {
                File.Move(tmp, path);
            }
        }
        finally
        {
            if (File.Exists(tmp))
            {
                try { File.Delete(tmp); } catch (Exception) { }
            }
        }
    }

    private static string Clean(string s)
    {
        if (s == null)
            return "";
        return s.Replace("\r", " ").Replace("\n", " ");
    }

    private static void SelectValue(ComboBox cb, string value)
    {
        for (int i = 0; i < cb.Items.Count; i++)
        {
            Choice c = cb.Items[i] as Choice;
            if (c != null && string.Equals(c.Value, value, StringComparison.OrdinalIgnoreCase))
            {
                cb.SelectedIndex = i;
                return;
            }
        }
        Choice extra = new Choice(value, value + "（当前）");
        cb.Items.Add(extra);
        cb.SelectedItem = extra;
    }

    private static string SelectedValue(ComboBox cb)
    {
        Choice c = cb.SelectedItem as Choice;
        return c == null ? "" : c.Value;
    }

    private void Save_Click(object sender, EventArgs e)
    {
        string user = _user.Text.Trim();
        if (user.Length == 0)
        {
            MessageBox.Show(this, "请填写学号 / 上网账号。", "设置",
                            MessageBoxButtons.OK, MessageBoxIcon.Information);
            _user.Focus();
            return;
        }
        string vendor = SelectedValue(_vendor);
        if (vendor.Length == 0)
            vendor = "auto";
        string logout = SelectedValue(_logout);
        if (logout.Length == 0)
            logout = "auto";
        try
        {
            SaveValues(_cfgPath, user, _pass.Text.Trim(), vendor, logout);
            DialogResult = DialogResult.OK;
            Close();
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, "保存失败: " + ex.Message, "设置",
                            MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    private void Advanced_LinkClicked(object sender, LinkLabelLinkClickedEventArgs e)
    {
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo("notepad.exe");
            psi.Arguments = "\"" + _cfgPath + "\"";
            psi.UseShellExecute = false;
            Process.Start(psi);
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, "打不开记事本: " + ex.Message + "\r\n\r\n手动打开: " + _cfgPath,
                            "设置", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}
