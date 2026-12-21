// 九日AI剪辑 用户入口 launcher（维护源码，编译产物 = 用户双击的「九日AI剪辑.exe」）
//
// 职责只有四件：
//   1. 找到同目录的 jiuri-shell.exe（Electron 成品，固定改名）；
//   2. 把调用者参数**原样**转交，保留 Windows 引号/空格/尾部反斜杠边界；
//   3. 消费 --compat-mode：只有显式声明兼容模式时才附加已记录的兼容 flags，
//      正常入口绝不静默追加 --no-sandbox；
//   4. 缺壳 / 启动异常 / 子进程异常退出时留下脱敏诊断并非零退出。
//
// 不做业务、不解析数据根、不读用户配置、不把原始 argv 或环境写进日志。
//
// 编译（由 scripts/build_electron_candidate.ps1 -Phase Launcher 调用）：
//   csc /nologo /target:winexe /platform:anycpu /optimize+ /win32icon:assets\app.ico
//       /out:<out>\九日AI剪辑.exe packaging\launcher.cs <generated>\launcher-version.g.cs
//
// 退出码：0..N = 子进程退出码；2 = 缺壳；3 = 子进程启动失败；5 = launcher 自身异常。

using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Text;

internal static class JiuriLauncher
{
    private const string ShellExeName = "jiuri-shell.exe";
    private const string CompatSwitch = "--compat-mode";
    private const string DataDirSwitch = "--data-dir";

    private const int ExitShellMissing = 2;
    private const int ExitSpawnFailed = 3;
    private const int ExitInternal = 5;

    /// <summary>兼容模式附加的 flags：与正常模式分开记录、分开验收。</summary>
    private static readonly string[] CompatFlags = { "--no-sandbox", "--disable-gpu" };

    /// <summary>子进程在这个窗口内退出，视为「启动即退出」，写诊断（仍按真实退出码返回）。</summary>
    private const int EarlyExitWindowMs = 3000;

    private static int Main(string[] args)
    {
        string launcherDir;
        try
        {
            launcherDir = (AppDomain.CurrentDomain.BaseDirectory ?? string.Empty)
                .TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            if (launcherDir.Length == 0)
            {
                launcherDir = Directory.GetCurrentDirectory();
            }
        }
        catch (Exception exc)
        {
            WriteDiagnostic("internal", "", 0, "无法确定 launcher 目录: " + exc.GetType().Name);
            return ExitInternal;
        }

        try
        {
            return Run(args ?? new string[0], launcherDir);
        }
        catch (Exception exc)
        {
            WriteDiagnostic("internal", "", 0,
                "launcher 未处理异常: " + exc.GetType().Name + " " + exc.Message);
            return ExitInternal;
        }
    }

    private static int Run(string[] args, string launcherDir)
    {
        bool compat = false;
        var forwarded = new System.Collections.Generic.List<string>(args.Length + CompatFlags.Length);
        foreach (string arg in args)
        {
            if (string.Equals(arg, CompatSwitch, StringComparison.OrdinalIgnoreCase))
            {
                compat = true;   // 本参数不转交 Chromium
                continue;
            }
            forwarded.Add(arg);
        }

        string mode = compat ? "compat" : "normal";
        if (compat)
        {
            forwarded.AddRange(CompatFlags);
        }

        string shellPath = Path.Combine(launcherDir, ShellExeName);
        if (!File.Exists(shellPath))
        {
            WriteDiagnostic(mode, shellPath, forwarded.Count,
                "缺少 Electron 壳：" + ShellExeName + " 不在 launcher 同目录");
            return ExitShellMissing;
        }

        var startInfo = new ProcessStartInfo
        {
            FileName = shellPath,
            Arguments = BuildCommandLine(forwarded),
            WorkingDirectory = launcherDir,
            UseShellExecute = false,
            CreateNoWindow = false,
        };
        // 外层 exe 目录：main.cjs 用它判断 portable 标记，避免把壳目录当成安装目录
        startInfo.EnvironmentVariables["JIURI_LAUNCHER_DIR"] = launcherDir;
        startInfo.EnvironmentVariables["JIURI_LAUNCH_MODE"] = mode;

        Process child;
        try
        {
            child = Process.Start(startInfo);
        }
        catch (Exception exc)
        {
            WriteDiagnostic(mode, shellPath, forwarded.Count,
                "子进程启动失败: " + exc.GetType().Name + " " + exc.Message);
            return ExitSpawnFailed;
        }

        if (child == null)
        {
            WriteDiagnostic(mode, shellPath, forwarded.Count, "子进程启动失败: Process.Start 返回 null");
            return ExitSpawnFailed;
        }

        using (child)
        {
            var clock = Stopwatch.StartNew();
            bool early = !child.WaitForExit(EarlyExitWindowMs);
            if (!early)
            {
                clock.Stop();
                int earlyCode = SafeExitCode(child);
                bool nonAsciiPath = !IsAscii(launcherDir);
                WriteDiagnostic(mode, shellPath, forwarded.Count,
                    string.Format(CultureInfo.InvariantCulture,
                        "子进程在 {0}ms 内退出 code={1} nonAsciiPath={2}",
                        clock.ElapsedMilliseconds, earlyCode, nonAsciiPath));
                // 已证实：Chromium 沙箱在非 ASCII 程序路径下启动即 0x80000003。
                // 只提示原因，不静默改成 --no-sandbox（不降级安全边界）。
                if (earlyCode == SandboxBreakpointExit && nonAsciiPath && !compat && !IsHeadless())
                {
                    ShowError("九日AI剪辑 无法启动",
                        "程序所在路径包含中文或其它非英文字符，安全沙箱无法在这类路径下启动。\r\n\r\n"
                        + "请把程序安装或解压到纯英文路径（例如 C:\\J2 或 D:\\Apps\\Jiuri）后再打开。\r\n\r\n"
                        + "当前路径：" + launcherDir);
                }
                return earlyCode;
            }

            child.WaitForExit();
            int code = SafeExitCode(child);
            if (code != 0)
            {
                WriteDiagnostic(mode, shellPath, forwarded.Count, "子进程退出 code=" + code);
            }
            return code;
        }
    }

    /// <summary>EXCEPTION_BREAKPOINT（Chromium CHECK 失败）作为进程退出码时的有符号值。</summary>
    private const int SandboxBreakpointExit = unchecked((int)0x80000003);

    [System.Runtime.InteropServices.DllImport("user32.dll", CharSet = System.Runtime.InteropServices.CharSet.Unicode)]
    private static extern int MessageBoxW(IntPtr hWnd, string text, string caption, uint type);

    internal static bool IsAscii(string value)
    {
        if (string.IsNullOrEmpty(value))
        {
            return true;
        }
        foreach (char ch in value)
        {
            if (ch > 127)
            {
                return false;
            }
        }
        return true;
    }

    private static bool IsHeadless()
    {
        return Environment.GetEnvironmentVariable("JIURI_SHELL_HEADLESS") == "1";
    }

    private static void ShowError(string caption, string text)
    {
        try
        {
            MessageBoxW(IntPtr.Zero, text, caption, 0x10u /* MB_ICONERROR */);
        }
        catch (Exception)
        {
            // 无交互桌面时弹不出，诊断已写入日志
        }
    }

    private static int SafeExitCode(Process child)
    {
        try
        {
            return child.ExitCode;
        }
        catch (InvalidOperationException)
        {
            return 1;
        }
    }

    /// <summary>
    /// 按 CommandLineToArgvW 的规则重建命令行：不能简单用空格连接数组。
    /// </summary>
    private static string BuildCommandLine(System.Collections.Generic.IList<string> args)
    {
        if (args.Count == 0)
        {
            return string.Empty;
        }
        var builder = new StringBuilder();
        for (int index = 0; index < args.Count; index++)
        {
            if (index > 0)
            {
                builder.Append(' ');
            }
            builder.Append(QuoteArgument(args[index]));
        }
        return builder.ToString();
    }

    /// <summary>
    /// 单个参数加引号：反斜杠只在引号前加倍，尾部反斜杠必须加倍，否则会吃掉收尾引号。
    /// </summary>
    internal static string QuoteArgument(string value)
    {
        if (value == null)
        {
            return "\"\"";
        }
        if (value.Length == 0)
        {
            return "\"\"";
        }

        bool needQuote = false;
        foreach (char ch in value)
        {
            if (ch == ' ' || ch == '\t' || ch == '\n' || ch == '\v' || ch == '"')
            {
                needQuote = true;
                break;
            }
        }
        if (!needQuote)
        {
            return value;
        }

        var builder = new StringBuilder(value.Length + 8);
        builder.Append('"');
        int backslashes = 0;
        foreach (char ch in value)
        {
            if (ch == '\\')
            {
                backslashes++;
                continue;
            }
            if (ch == '"')
            {
                builder.Append('\\', backslashes * 2 + 1);
                builder.Append('"');
                backslashes = 0;
                continue;
            }
            if (backslashes > 0)
            {
                builder.Append('\\', backslashes);
                backslashes = 0;
            }
            builder.Append(ch);
        }
        if (backslashes > 0)
        {
            builder.Append('\\', backslashes * 2);
        }
        builder.Append('"');
        return builder.ToString();
    }

    /// <summary>
    /// 脱敏诊断：只记模式、壳路径、参数个数、退出码与错误类型。
    /// 绝不写原始 argv、环境变量或用户数据路径内容。
    /// </summary>
    private static void WriteDiagnostic(string mode, string shellPath, int argCount, string message)
    {
        string line = string.Format(
            CultureInfo.InvariantCulture,
            "[{0}] mode={1} shell={2} argCount={3} :: {4}",
            DateTime.Now.ToString("yyyy-MM-ddTHH:mm:ss", CultureInfo.InvariantCulture),
            mode, shellPath ?? "", argCount, message);

        try
        {
            Console.Error.WriteLine(line);
        }
        catch (IOException)
        {
        }
        catch (ObjectDisposedException)
        {
        }

        try
        {
            string local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
            if (string.IsNullOrEmpty(local))
            {
                local = Path.GetTempPath();
            }
            string logDir = Path.Combine(local, "JiuriAIEdit", "logs");
            Directory.CreateDirectory(logDir);
            File.AppendAllText(Path.Combine(logDir, "launcher.log"), line + Environment.NewLine,
                new UTF8Encoding(false));
        }
        catch (Exception)
        {
            // 诊断写不进去也不能改变退出码语义
        }
    }
}
