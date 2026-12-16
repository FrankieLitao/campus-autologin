// CampusCore.cs —— campus.exe 和 校园网认证助手.exe 共用的底座：
// 定位 campus_auth.py、找 Python、拼命令行、起子进程。
// 抽出来是为了避免两个 exe 各写一份、日后改歪。

using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

internal static class CampusCore
{
    private static readonly object Gate = new object();
    private static bool _inited;
    private static string _baseDir, _script, _python, _error;

    public static string BaseDir { get { Init(); return _baseDir; } }
    public static string ScriptPath { get { Init(); return _script; } }
    public static string PythonPath { get { Init(); return _python; } }
    public static string InitError { get { Init(); return _error; } }
    public static bool Ready { get { Init(); return _error == null; } }

    private static void Init()
    {
        lock (Gate)
        {
            // 注意：**失败不缓存**。
            // 开机自启的进程跑在磁盘/杀软/环境变量都还没稳的时候，
            // 这时找不到 python 很正常；如果把这个失败记一辈子，
            // 程序就永远停在"不可用"，只能手动重开——这正是
            // "开机有时候不会自动连接"的一个来源。失败就下次再试。
            if (_inited && _error == null) return;
            _error = null;
            try
            {
                string dir = AppDomain.CurrentDomain.BaseDirectory;
                if (string.IsNullOrEmpty(dir))
                    dir = Directory.GetCurrentDirectory();
                _baseDir = dir.TrimEnd('\\', '/');
                _script = Path.Combine(_baseDir, "campus_auth.py");

                if (!File.Exists(_script))
                {
                    _error = "找不到 campus_auth.py\r\n"
                           + "期望位置: " + _script + "\r\n"
                           + "请把本程序和 campus_auth.py 放在同一个文件夹里。";
                    return;
                }

                _python = FindPython();
                if (_python == null)
                    _error = "找不到可用的 Python 3。\r\n"
                           + "装一个 Python 3 即可，或者设环境变量 CAMPUS_PYTHON "
                           + "指向 python.exe。";
            }
            catch (Exception ex)
            {
                _error = "初始化失败: " + ex.Message;
            }
            finally
            {
                _inited = true;
            }
        }
    }

    private static string FindPython()
    {
        // 1) 显式指定优先
        string env = Environment.GetEnvironmentVariable("CAMPUS_PYTHON");
        if (!string.IsNullOrEmpty(env) && File.Exists(env))
            return env;

        // 2) 跟着本程序放一份便携 Python
        string local = Path.Combine(_baseDir, "python", "python.exe");
        if (File.Exists(local))
            return local;

        // 3) DSH 自带的运行时（本机就是这么装的），版本号最大的优先
        string home = Environment.GetEnvironmentVariable("USERPROFILE");
        if (!string.IsNullOrEmpty(home))
        {
            string root = Path.Combine(home, ".dsh", "dsh-runtimes");
            if (Directory.Exists(root))
            {
                string[] dirs = Directory.GetDirectories(root);
                Array.Sort(dirs);
                Array.Reverse(dirs);
                foreach (string d in dirs)
                {
                    string c = Path.Combine(d, "dependencies", "python", "python.exe");
                    if (File.Exists(c))
                        return c;
                }
            }
        }

        // 4) PATH
        string[] names = new string[] { "python.exe", "python3.exe", "py.exe" };
        foreach (string n in names)
        {
            string w = SearchPath(n);
            if (w != null)
                return w;
        }
        return null;
    }

    private static string SearchPath(string fileName)
    {
        string path = Environment.GetEnvironmentVariable("PATH");
        if (string.IsNullOrEmpty(path))
            return null;
        foreach (string raw in path.Split(';'))
        {
            string d = raw.Trim().Trim('"');
            if (d.Length == 0)
                continue;
            // 跳过 Microsoft Store 的假 python.exe：它只会弹应用商店
            if (d.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0)
                continue;
            try
            {
                string full = Path.Combine(d, fileName);
                if (File.Exists(full))
                    return full;
            }
            catch (ArgumentException)
            {
                // PATH 里有非法字符，忽略这一段
            }
        }
        return null;
    }

    // ------------------------------------------------------------ 起子进程
    /// <summary>redirect=true 时捕获输出（不弹黑框）；false 时继承当前控制台。</summary>
    public static Process Start(string[] args, bool redirect)
    {
        StringBuilder sb = new StringBuilder();
        sb.Append(Quote(ScriptPath));
        foreach (string a in args)
        {
            sb.Append(' ');
            sb.Append(Quote(a));
        }

        ProcessStartInfo psi = new ProcessStartInfo(PythonPath, sb.ToString());
        psi.WorkingDirectory = BaseDir;      // config.ini 就在这个目录
        psi.UseShellExecute = false;
        psi.EnvironmentVariables["PYTHONUTF8"] = "1";
        psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
        psi.CreateNoWindow = redirect;
        if (redirect)
        {
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
        }
        return Process.Start(psi);
    }

    /// <summary>跑一次并等它结束。异步读输出，避免管道写满导致死锁。</summary>
    public static int RunCapture(string[] args, int timeoutMs, out string output)
    {
        StringBuilder sb = new StringBuilder();
        object gate = new object();
        Process p = Start(args, true);
        DataReceivedEventHandler sink = delegate(object s, DataReceivedEventArgs e)
        {
            if (e.Data == null) return;
            lock (gate) { sb.AppendLine(e.Data); }
        };
        p.OutputDataReceived += sink;
        p.ErrorDataReceived += sink;
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();

        if (!p.WaitForExit(timeoutMs))
        {
            try { p.Kill(); } catch (Exception) { }
            lock (gate) { output = sb.ToString() + "\r\n[超时，已终止]"; }
            return -1;
        }
        p.WaitForExit();      // 让异步输出读完再取
        lock (gate) { output = sb.ToString(); }
        return p.ExitCode;
    }

    /// <summary>跑一次，**stdout 和 stderr 分开收**（给 --json 命令用）。
    ///
    /// 为什么非得分着收：`status --json` 的 stdout 必须原样就是个 JSON 文档。
    /// RunCapture 把两路输出合并进同一个缓冲区（为了日志完整），
    /// 结果自检横幅/INFO 行混到了 JSON 前面，JavaScriptSerializer 直接抛异常
    /// —— GUI 的"读取状态失败"就是这么来的。别把这两个方法合并回去。</summary>
    public static int RunCaptureJson(string[] args, int timeoutMs,
                                     out string stdout, out string stderrText)
    {
        StringBuilder so = new StringBuilder();
        StringBuilder se = new StringBuilder();
        object gOut = new object();
        object gErr = new object();
        Process p = Start(args, true);
        p.OutputDataReceived += delegate(object s, DataReceivedEventArgs e)
        {
            if (e.Data == null) return;
            lock (gOut) { so.AppendLine(e.Data); }
        };
        p.ErrorDataReceived += delegate(object s, DataReceivedEventArgs e)
        {
            if (e.Data == null) return;
            lock (gErr) { se.AppendLine(e.Data); }
        };
        p.BeginOutputReadLine();
        p.BeginErrorReadLine();

        if (!p.WaitForExit(timeoutMs))
        {
            try { p.Kill(); } catch (Exception) { }
            lock (gOut) { stdout = so.ToString(); }
            lock (gErr) { stderrText = se.ToString() + "\r\n[超时，已终止]"; }
            return -1;
        }
        p.WaitForExit();      // 让异步输出读完再取
        lock (gOut) { stdout = so.ToString(); }
        lock (gErr) { stderrText = se.ToString(); }
        return p.ExitCode;
    }

    /// <summary>Windows 命令行参数转义（照搬 MSVCRT 规则）。</summary>
    public static string Quote(string s)
    {
        if (s.Length > 0 && s.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0)
            return s;
        StringBuilder sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in s)
        {
            if (c == '\\')
            {
                backslashes++;
                sb.Append(c);
            }
            else if (c == '"')
            {
                sb.Append('\\', backslashes + 1);
                sb.Append('"');
                backslashes = 0;
            }
            else
            {
                backslashes = 0;
                sb.Append(c);
            }
        }
        sb.Append('\\', backslashes);
        sb.Append('"');
        return sb.ToString();
    }

    // ================================================================ Job Object
    // 目的：让 watch 子进程"跟着父进程一起死"。
    //
    // 不做这件事的后果很严重：GUI 被任务管理器强杀 / 崩溃时，watch 会变成孤儿
    // 继续跑；下次开机自启又拉起一个 → **两个守护同时抢着认证**，互相踩，
    // 很容易把 BRAS 会话搞乱（"必须先注销一次"很可能就是这么来的）。
    //
    // 做法：把子进程放进一个带 KILL_ON_JOB_CLOSE 的 Job Object。
    // 父进程一死（任何原因），内核自动把 job 里的进程全部杀掉。

    private const int JobObjectExtendedLimitInformation = 9;
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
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
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObject(IntPtr attrs, string name);
    [DllImport("kernel32.dll")]
    private static extern bool SetInformationJobObject(IntPtr job, int infoClass,
                                                       IntPtr info, uint len);
    [DllImport("kernel32.dll")]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr proc);

    private static IntPtr _job = IntPtr.Zero;
    private static bool _jobTried;

    /// <summary>把子进程挂到"父死子死"的 Job 上。失败也不致命，只记一笔。</summary>
    public static bool AssignToJob(Process child, out string error)
    {
        error = null;
        lock (Gate)
        {
            if (!_jobTried)
            {
                _jobTried = true;
                try
                {
                    _job = CreateJobObject(IntPtr.Zero, null);
                    if (_job != IntPtr.Zero)
                    {
                        JOBOBJECT_EXTENDED_LIMIT_INFORMATION info =
                            new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
                        info.BasicLimitInformation.LimitFlags =
                            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                        int len = Marshal.SizeOf(info);
                        IntPtr p = Marshal.AllocHGlobal(len);
                        try
                        {
                            Marshal.StructureToPtr(info, p, false);
                            SetInformationJobObject(_job,
                                JobObjectExtendedLimitInformation, p, (uint)len);
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(p);
                        }
                    }
                }
                catch (Exception ex)
                {
                    _job = IntPtr.Zero;
                    error = ex.Message;
                }
            }
        }

        if (_job == IntPtr.Zero)
        {
            if (error == null)
                error = "CreateJobObject 失败";
            return false;
        }
        try
        {
            if (!AssignProcessToJobObject(_job, child.Handle))
            {
                error = "AssignProcessToJobObject 失败";
                return false;
            }
            return true;
        }
        catch (Exception ex)
        {
            error = ex.Message;
            return false;
        }
    }
}
