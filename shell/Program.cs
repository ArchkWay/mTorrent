using System.Diagnostics;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace mTorrent;

static class Program
{
    const string AppUserModelId = "mTorrent.Desktop";
    const int SwRestore = 9;

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    static extern int SetCurrentProcessExplicitAppUserModelID(string appId);

    [DllImport("user32.dll")]
    static extern bool SetForegroundWindow(IntPtr hWnd);

    [DllImport("user32.dll")]
    static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll")]
    static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

    delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [STAThread]
    static void Main(string[] args)
    {
        SetCurrentProcessExplicitAppUserModelID(AppUserModelId);
        ApplicationConfiguration.Initialize();

        using var mutex = new Mutex(true, @"Local\mTorrent.MainWindow", out var created);
        var torrents = args.Where(IsTorrentArg).Select(Path.GetFullPath).ToList();
        if (!created)
        {
            try
            {
                var port = FindRunningPort();
                if (port > 0)
                    PostTorrents(port, torrents);
            }
            catch
            {
                // Окно всё равно поднимем.
            }
            FocusOtherWindow();
            return;
        }

        var root = LocateRoot();
        int listenPort;
        try
        {
            listenPort = EnsureServer(root);
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "mTorrent", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return;
        }

        try
        {
            PostTorrents(listenPort, torrents);
        }
        catch
        {
            // Раздача не добавилась, окно всё равно показываем.
        }

        Application.Run(new MainForm(listenPort, root));
    }

    static bool IsTorrentArg(string arg)
    {
        if (string.IsNullOrWhiteSpace(arg) || arg.StartsWith('-'))
            return false;
        var path = arg.Trim('"');
        return File.Exists(path) && path.EndsWith(".torrent", StringComparison.OrdinalIgnoreCase);
    }

    static string LocateRoot()
    {
        var dir = AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        var parent = Directory.GetParent(dir)?.FullName ?? dir;
        if (File.Exists(Path.Combine(parent, "app.py")))
            return parent;
        if (File.Exists(Path.Combine(dir, "app.py")))
            return dir;
        return parent;
    }

    static int FindRunningPort()
    {
        var root = LocateRoot();
        var portFile = Path.Combine(root, "data", "port.txt");
        var ports = new List<int>();
        if (File.Exists(portFile) && int.TryParse(File.ReadAllText(portFile).Trim(), out var saved))
            ports.Add(saved);
        if (!ports.Contains(17373))
            ports.Add(17373);
        foreach (var port in ports)
        {
            if (Ping(port))
                return port;
        }
        return 0;
    }

    static int EnsureServer(string root)
    {
        var existing = FindRunningPort();
        if (existing > 0)
            return existing;

        var app = Path.Combine(root, "app.py");
        var python = FindPython();
        var psi = new ProcessStartInfo
        {
            FileName = python.FileName,
            Arguments = python.Launcher ? "-3 \"" + app + "\"" : "\"" + app + "\"",
            WorkingDirectory = root,
            UseShellExecute = false,
            CreateNoWindow = true,
        };
        psi.Environment["MTORRENT_NO_BROWSER"] = "1";
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        Process.Start(psi);

        for (var i = 0; i < 80; i++)
        {
            Thread.Sleep(250);
            var port = FindRunningPort();
            if (port > 0)
                return port;
        }
        throw new InvalidOperationException("Не удалось запустить mTorrent.");
    }

    readonly struct PythonStart
    {
        public PythonStart(string fileName, bool launcher)
        {
            FileName = fileName;
            Launcher = launcher;
        }

        public string FileName { get; }
        public bool Launcher { get; }
    }

    static PythonStart FindPython()
    {
        var windows = Environment.GetFolderPath(Environment.SpecialFolder.Windows);
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        var candidates = new (string path, bool launcher)[]
        {
            (Path.Combine(windows, "pyw.exe"), true),
            (Path.Combine(local, "Programs", "Python", "Launcher", "pyw.exe"), true),
            (Path.Combine(programFiles, "Python", "Launcher", "pyw.exe"), true),
        };
        foreach (var candidate in candidates)
        {
            if (File.Exists(candidate.path))
                return new PythonStart(candidate.path, candidate.launcher);
        }

        foreach (var pythonw in EnumeratePythonw())
        {
            if (!File.Exists(pythonw))
                continue;
            var launcher = Path.GetFileName(pythonw).Equals("pyw.exe", StringComparison.OrdinalIgnoreCase);
            return new PythonStart(pythonw, launcher);
        }

        throw new InvalidOperationException("Не найден Python. Установите Python 3 и запустите mTorrent ещё раз.");
    }

    static IEnumerable<string> EnumeratePythonw()
    {
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var roots = new[]
        {
            Path.Combine(local, "Programs", "Python"),
            Path.Combine(local, "Python"),
            @"C:\",
        };
        foreach (var root in roots)
        {
            if (!Directory.Exists(root))
                continue;
            IEnumerable<string> dirs;
            try
            {
                dirs = Directory.GetDirectories(root, "Python3*");
            }
            catch
            {
                continue;
            }
            foreach (var dir in dirs)
                yield return Path.Combine(dir, "pythonw.exe");
        }

        var path = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (var part in path.Split(Path.PathSeparator))
        {
            if (string.IsNullOrWhiteSpace(part))
                continue;
            if (part.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0)
                continue;
            yield return Path.Combine(part.Trim(), "pythonw.exe");
            yield return Path.Combine(part.Trim(), "pyw.exe");
        }
    }

    static bool Ping(int port)
    {
        try
        {
            using var client = new HttpClient { Timeout = TimeSpan.FromMilliseconds(400) };
            var response = client.GetAsync($"http://127.0.0.1:{port}/api/ping").GetAwaiter().GetResult();
            return response.IsSuccessStatusCode;
        }
        catch
        {
            return false;
        }
    }

    static void PostTorrents(int port, List<string> files)
    {
        if (port <= 0 || files.Count == 0)
            return;
        using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(60) };
        foreach (var file in files)
        {
            var bytes = File.ReadAllBytes(file);
            var json = "{\"name\":" + JsonString(Path.GetFileName(file)) + ",\"data\":\"" + Convert.ToBase64String(bytes) + "\"}";
            var request = new HttpRequestMessage(HttpMethod.Post, $"http://127.0.0.1:{port}/api/add-torrent")
            {
                Content = new StringContent(json, Encoding.UTF8, "application/json"),
            };
            request.Headers.TryAddWithoutValidation("Origin", $"http://127.0.0.1:{port}");
            client.Send(request);
        }
    }

    static string JsonString(string value)
    {
        return "\"" + value.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"";
    }

    static void FocusOtherWindow()
    {
        var hwnd = IntPtr.Zero;
        EnumWindows((handle, _) =>
        {
            if (!IsWindowVisible(handle))
                return true;
            GetWindowThreadProcessId(handle, out var pid);
            try
            {
                var name = Process.GetProcessById((int)pid).ProcessName;
                if (!name.Equals("mTorrent", StringComparison.OrdinalIgnoreCase))
                    return true;
            }
            catch
            {
                return true;
            }
            var title = new StringBuilder(512);
            GetWindowText(handle, title, title.Capacity);
            if (title.ToString() == "mTorrent")
                hwnd = handle;
            return hwnd == IntPtr.Zero;
        }, IntPtr.Zero);

        if (hwnd == IntPtr.Zero)
            return;
        if (IsIconic(hwnd))
            ShowWindow(hwnd, SwRestore);
        keybd_event(0x12, 0, 0, UIntPtr.Zero);
        SetForegroundWindow(hwnd);
        keybd_event(0x12, 0, 2, UIntPtr.Zero);
    }
}

sealed class MainForm : Form
{
    readonly int _port;
    readonly string _root;
    readonly WebView2 _view = new() { Dock = DockStyle.Fill };

    public MainForm(int port, string root)
    {
        _port = port;
        _root = root;
        Text = "mTorrent";
        Width = 1280;
        Height = 820;
        StartPosition = FormStartPosition.CenterScreen;
        var iconPath = Path.Combine(root, "mTorrent.ico");
        if (File.Exists(iconPath))
            Icon = new Icon(iconPath);
        Controls.Add(_view);
        Load += OnLoad;
    }

    async void OnLoad(object? sender, EventArgs e)
    {
        try
        {
            var dataFolder = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "mTorrent",
                "WebView2");
            Directory.CreateDirectory(dataFolder);
            var env = await CoreWebView2Environment.CreateAsync(null, dataFolder);
            await _view.EnsureCoreWebView2Async(env);
            _view.CoreWebView2.WindowCloseRequested += (_, _) => Close();
            _view.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
            _view.Source = new Uri($"http://127.0.0.1:{_port}/");
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, "mTorrent", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
