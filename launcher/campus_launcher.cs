// campus.exe —— 命令台启动器（给脚本、计划任务、喜欢敲命令的人）
// 图形界面版在 GUI 那个 exe 里；两者共用 CampusCore.cs。
//
//   campus.exe login -v        带参数时完全等价于直接跑 campus_auth.py
//   campus.exe                 不带参数（双击）时出中文菜单

using System;
using System.Diagnostics;
using System.IO;
using System.Threading;

internal static class CampusLauncher
{
    private static int Main(string[] args)
    {
        if (!CampusCore.Ready)
        {
            Console.Error.WriteLine(CampusCore.InitError);
            Pause();
            return 2;
        }
        if (args.Length > 0)
            return Run(args);
        return Menu();
    }

    private static int Run(string[] args)
    {
        try
        {
            Process p = CampusCore.Start(args, false);   // 继承当前控制台
            p.WaitForExit();
            return p.ExitCode;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("启动 Python 失败: " + ex.Message);
            return 2;
        }
    }

    private static int Menu()
    {
        // 菜单里的 Ctrl+C 不要直接杀掉启动器：Cancel 之后信号仍会送到同一控制台里的
        // python 子进程（它会优雅退出），这样守护模式停下后还能回到菜单。
        try { Console.CancelKeyPress += (sender, e) => { e.Cancel = true; }; }
        catch (Exception) { }

        while (true)
        {
            Console.WriteLine();
            Console.WriteLine("============================================================");
            Console.WriteLine("  校园网自动认证   campus_auth");
            Console.WriteLine("============================================================");
            Console.WriteLine("  [1] 认证一次（按配置，必要时先注销再登录）");
            Console.WriteLine("  [2] 查看网络状态");
            Console.WriteLine("  [3] 探测门户（掉线时 / 刚开机时用）");
            Console.WriteLine("  [4] 守护模式：掉线自动重连（窗口要一直开着）");
            Console.WriteLine("  [5] 手动注销 / 下线一次");
            Console.WriteLine("  [6] 编辑配置文件 config.ini");
            Console.WriteLine("  [7] 查看帮助");
            Console.WriteLine("  [0] 退出");
            Console.WriteLine();
            Console.Write("请选择: ");

            string line;
            try { line = Console.ReadLine(); }
            catch (Exception) { return 0; }
            if (line == null)
                return 0;
            line = line.Trim();
            Console.WriteLine();

            switch (line)
            {
                case "1": Run(new string[] { "login", "-v" }); break;
                case "2": Run(new string[] { "status" }); break;
                case "3": Run(new string[] { "recon" }); break;
                case "4":
                    Console.WriteLine("守护模式会一直运行。想停下来就按 Ctrl+C。");
                    Console.Write("回车开始，或输入 q 返回菜单: ");
                    string c = Console.ReadLine();
                    if (c != null && c.Trim().ToLowerInvariant() == "q")
                        break;
                    Run(new string[] { "watch", "-v" });
                    break;
                case "5": Run(new string[] { "logout", "-v" }); break;
                case "6": EditConfig(); break;
                case "7": Run(new string[] { "--help" }); break;
                case "0":
                case "q":
                case "exit":
                    return 0;
                default:
                    Console.WriteLine("没有这个选项，请输入 0-7。");
                    break;
            }
        }
    }

    private static void EditConfig()
    {
        string cfg = Path.Combine(CampusCore.BaseDir, "config.ini");
        if (!File.Exists(cfg))
        {
            Console.WriteLine("还没有 config.ini，先生成一份……");
            Console.WriteLine();
            Run(new string[] { "init" });
            Console.WriteLine();
        }
        if (!File.Exists(cfg))
            return;
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo("notepad.exe",
                                                        CampusCore.Quote(cfg));
            psi.UseShellExecute = false;
            Process.Start(psi).WaitForExit();
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("打不开记事本: " + ex.Message);
            Console.Error.WriteLine("手动打开这个文件即可: " + cfg);
        }
    }

    private static void Pause()
    {
        Console.Write("按回车键关闭…");
        try { Console.ReadLine(); }
        catch (Exception) { }
    }
}
