using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;

static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        try
        {
            string runtime = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "mTorrent",
                "runtime");
            EnsureRuntime(runtime);
            StartApp(runtime, args);
        }
        catch (Exception ex)
        {
            MessageBox.Show(ex.Message, "mTorrent", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }

    static void StartApp(string runtime, string[] args)
    {
        string python = Path.Combine(runtime, "pythonw.exe");
        string app = Path.Combine(runtime, "app.py");
        if (!File.Exists(python) || !File.Exists(app))
            throw new InvalidOperationException("В комплекте mTorrent не хватает файлов. Скачайте программу ещё раз.");

        var start = new ProcessStartInfo();
        start.FileName = python;
        start.WorkingDirectory = runtime;
        start.UseShellExecute = false;
        start.Arguments = Quote(app);
        for (int i = 0; i < args.Length; i++)
            start.Arguments += " " + Quote(args[i]);
        start.EnvironmentVariables["MTORRENT_BUNDLED"] = "1";
        start.EnvironmentVariables["MTORRENT_LAUNCHER"] = Assembly.GetExecutingAssembly().Location;
        start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";

        Process process = Process.Start(start);
        if (process == null)
            throw new InvalidOperationException("Не удалось запустить mTorrent.");
        if (process.WaitForExit(2500) && process.ExitCode != 0)
            MessageBox.Show("Не удалось запустить mTorrent.", "mTorrent", MessageBoxButtons.OK, MessageBoxIcon.Error);
    }

    static string Quote(string value)
    {
        return "\"" + (value ?? "").Replace("\"", "\\\"") + "\"";
    }

    static void EnsureRuntime(string runtime)
    {
        string hash = ResourceHash();
        string stampPath = Path.Combine(runtime, ".build");
        string python = Path.Combine(runtime, "pythonw.exe");
        if (File.Exists(python) && File.Exists(stampPath))
        {
            string current = File.ReadAllText(stampPath).Trim();
            if (current == hash)
                return;
        }

        string fresh = runtime + ".new";
        if (Directory.Exists(fresh))
            Directory.Delete(fresh, true);
        Directory.CreateDirectory(fresh);
        Extract(fresh);
        File.WriteAllText(Path.Combine(fresh, ".build"), hash, Encoding.ASCII);

        if (Directory.Exists(runtime))
        {
            string old = runtime + ".old";
            if (Directory.Exists(old))
                Directory.Delete(old, true);
            try
            {
                Directory.Move(runtime, old);
            }
            catch (IOException)
            {
                throw new InvalidOperationException("Закройте mTorrent и запустите его ещё раз.");
            }
            try
            {
                Directory.Delete(old, true);
            }
            catch (IOException)
            {
            }
        }
        Directory.Move(fresh, runtime);
    }

    static void Extract(string target)
    {
        string root = Path.GetFullPath(target) + Path.DirectorySeparatorChar;
        using (Stream stream = OpenPayload())
        using (ZipArchive zip = new ZipArchive(stream, ZipArchiveMode.Read))
        {
            foreach (ZipArchiveEntry entry in zip.Entries)
            {
                string relative = entry.FullName.Replace('/', Path.DirectorySeparatorChar);
                if (relative.IndexOf("..", StringComparison.Ordinal) >= 0)
                    throw new InvalidOperationException("Повреждён комплект mTorrent.");
                string dest = Path.GetFullPath(Path.Combine(target, relative));
                if (!dest.StartsWith(root, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException("Повреждён комплект mTorrent.");
                if (string.IsNullOrEmpty(entry.Name))
                {
                    Directory.CreateDirectory(dest);
                    continue;
                }
                string parent = Path.GetDirectoryName(dest);
                if (!string.IsNullOrEmpty(parent))
                    Directory.CreateDirectory(parent);
                entry.ExtractToFile(dest, true);
            }
        }
    }

    static Stream OpenPayload()
    {
        Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload");
        if (stream == null)
            throw new InvalidOperationException("Повреждён комплект mTorrent.");
        return stream;
    }

    static string ResourceHash()
    {
        using (Stream stream = OpenPayload())
        using (SHA256 sha = SHA256.Create())
        {
            byte[] hash = sha.ComputeHash(stream);
            var text = new StringBuilder(hash.Length * 2);
            for (int i = 0; i < hash.Length; i++)
                text.Append(hash[i].ToString("x2"));
            return text.ToString();
        }
    }
}
