// CLUTCH-setup.exe: the whole download in one program. It unpacks CLUTCH into your own programs folder (no
// administrator needed) and opens it. If you already have CLUTCH, that one is updated with the same swap.ps1 the app's
// own Update button uses, which puts the old version back if anything fails. The data folder is never touched.
//
//   CLUTCH-setup.exe                  asks, installs, opens CLUTCH
//   CLUTCH-setup.exe --quiet FOLDER   installs there without a window and opens nothing. 0 = done, 1 = nothing changed
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

class Problem : Exception { public Problem(string say) : base(say) { } }  // its text is for the person reading it

static class Job
{
    public static readonly Version Mine = Assembly.GetExecutingAssembly().GetName().Version;
    public static string Number { get { return Mine.Major + "." + Mine.Minor + "." + Mine.Build; } }

    public static string Usual
    {
        get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Programs\CLUTCH"); }
    }

    // The CLUTCH you use: the one that runs, or the one your shortcuts open.
    public static string Existing()
    {
        var exes = new List<string>();
        foreach (Process p in Process.GetProcessesByName("CLUTCH"))
            try { exes.Add(p.MainModule.FileName); } catch (Exception) { }
        foreach (var d in new[] { Environment.SpecialFolder.Programs, Environment.SpecialFolder.DesktopDirectory })
            try
            {
                string link = Path.Combine(Environment.GetFolderPath(d), "CLUTCH.lnk");
                if (!File.Exists(link)) continue;
                Type t = Type.GetTypeFromProgID("WScript.Shell");
                object shell = Activator.CreateInstance(t);
                object s = t.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[] { link });
                exes.Add((string)s.GetType().InvokeMember("TargetPath", BindingFlags.GetProperty, null, s, null));
            }
            catch (Exception) { }
        exes.Add(Path.Combine(Usual, "CLUTCH.exe"));
        foreach (string exe in exes)
            try
            {
                if (Path.GetFileName(exe).ToLowerInvariant() == "clutch.exe" && File.Exists(exe)
                    && Directory.Exists(Path.Combine(Path.GetDirectoryName(exe), "_internal")))
                    return Path.GetDirectoryName(exe);
            }
            catch (ArgumentException) { }
        return null;
    }

    public static Version Has(string app)
    {
        try { return new Version(File.ReadAllText(Path.Combine(app, @"data\seen_version.txt")).Trim().Trim('\uFEFF') + ".0"); }
        catch (Exception) { return new Version(0, 0, 0, 0); }
    }

    // Windows lets a program that runs be read, but not written.
    public static bool Open(string app)
    {
        string exe = Path.Combine(app, "CLUTCH.exe");
        if (!File.Exists(exe)) return false;
        try { using (new FileStream(exe, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite)) { } return false; }
        catch (IOException) { return true; }
        catch (UnauthorizedAccessException) { return true; }
    }

    public static void Install(string app, Action<int> progress)
    {
        app = Path.GetFullPath(app);
        if (Open(app)) throw new Problem("CLUTCH is still open. Right-click its icon by the clock, choose Quit, then try again.");
        string parent = Path.GetDirectoryName(app);
        Directory.CreateDirectory(parent);
        string work = Path.Combine(parent, "CLUTCH-setup-" + Guid.NewGuid().ToString("N").Substring(0, 8));
        try
        {
            Unpack(work, progress);
            string fresh = Path.Combine(work, "CLUTCH");
            if (!File.Exists(Path.Combine(fresh, "CLUTCH.exe")) || !Directory.Exists(Path.Combine(fresh, "_internal")))
                throw new Problem("This download is damaged. Please download it again.");
            if (Directory.Exists(app)) Swap(fresh, app);
            else Move(fresh, app);
            progress(100);
        }
        finally
        {
            try { if (Directory.Exists(work)) Directory.Delete(work, true); } catch (Exception) { }
        }
    }

    static void Unpack(string to, Action<int> progress)
    {
        using (Stream s = Assembly.GetExecutingAssembly().GetManifestResourceStream("clutch.zip"))
        using (var zip = new ZipArchive(s, ZipArchiveMode.Read))
        {
            long all = 0, done = 0;
            foreach (ZipArchiveEntry e in zip.Entries) all += e.Length;
            long free = new DriveInfo(Path.GetPathRoot(to)).AvailableFreeSpace, need = all * 2 + 100000000;
            if (free < need) throw new Problem(string.Format("There isn't enough room on this drive. CLUTCH needs {0:0.0} GB free while it installs.", need / 1e9));
            string root = Path.GetFullPath(to) + Path.DirectorySeparatorChar;
            var block = new byte[1 << 18];
            foreach (ZipArchiveEntry e in zip.Entries)
            {
                string file = Path.GetFullPath(Path.Combine(to, e.FullName.Replace('/', '\\')));
                if (!file.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new Problem("This download is damaged. Please download it again.");
                if (e.Name == "") { Directory.CreateDirectory(file); continue; }
                Directory.CreateDirectory(Path.GetDirectoryName(file));
                using (Stream from = e.Open())
                using (Stream f = File.Create(file))
                    for (int n; (n = from.Read(block, 0, block.Length)) > 0; done += n)
                    {
                        f.Write(block, 0, n);
                        progress((int)(90 * done / Math.Max(1, all)));
                    }
            }
        }
    }

    static void Move(string from, string to)
    {
        for (int i = 0; ; i++)  // a virus scanner holds new files for a moment
            try { Directory.Move(from, to); return; }
            catch (IOException) { if (i == 20) throw; Thread.Sleep(500); }
            catch (UnauthorizedAccessException) { if (i == 20) throw; Thread.Sleep(500); }
    }

    static void Swap(string fresh, string app)
    {
        var go = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
            string.Format("-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"{0}\" -New \"{1}\" -App \"{2}\" -Previous \"{3}\"",
                Path.Combine(fresh, @"_internal\assets\swap.ps1"), fresh, app, Path.Combine(app, "_previous")));
        go.UseShellExecute = false; go.CreateNoWindow = true; go.RedirectStandardError = true; go.RedirectStandardOutput = true;
        go.WorkingDirectory = Path.GetPathRoot(app);
        using (Process p = Process.Start(go))
        {
            p.OutputDataReceived += delegate { };
            p.BeginOutputReadLine();
            string bad = p.StandardError.ReadToEnd();
            p.WaitForExit();
            if (p.ExitCode != 0)
                throw new Problem("The update didn't work. The version you had is still in place. Close anything that uses CLUTCH's folder and try again.\n\n"
                                  + bad.Trim().Split('\n')[0].Trim());
        }
    }
}

class Window : Form
{
    static readonly Color Back = Color.FromArgb(18, 19, 24), Text1 = Color.FromArgb(240, 241, 245),
                          Text2 = Color.FromArgb(165, 168, 180), Accent = Color.FromArgb(255, 122, 46);
    readonly Label title = new Label(), say = new Label();
    readonly Button go = new Button(), no = new Button();
    readonly Panel track = new Panel(), bar = new Panel();
    readonly string app; readonly bool update; bool busy, done;

    public Window()
    {
        string had = Job.Existing();
        update = had != null;
        app = had ?? Job.Usual;
        bool newer = update && Job.Has(app) > Job.Mine;

        AutoScaleDimensions = new SizeF(96, 96); AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(460, 236); BackColor = Back; ForeColor = Text1; Font = new Font("Segoe UI", 9.75f);
        FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false; StartPosition = FormStartPosition.CenterScreen;
        Text = "CLUTCH setup"; Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);

        title.SetBounds(24, 22, 412, 34); title.Font = new Font("Segoe UI Semibold", 15f);
        say.SetBounds(26, 62, 408, 92); say.ForeColor = Text2;
        track.SetBounds(26, 160, 408, 6); track.BackColor = Color.FromArgb(44, 46, 56); track.Visible = false;
        bar.SetBounds(0, 0, 0, 6); bar.BackColor = Accent; track.Controls.Add(bar);
        Look(go, Accent, Color.FromArgb(24, 12, 4)); go.SetBounds(314, 184, 120, 34);
        Look(no, Color.FromArgb(44, 46, 56), Text1); no.SetBounds(204, 184, 100, 34); no.Text = "Cancel";
        Controls.AddRange(new Control[] { title, say, track, no, go });
        AcceptButton = go; CancelButton = no;
        no.Click += delegate { Close(); };
        go.Click += delegate { if (done || newer) { Start(); Close(); } else Begin(); };
        FormClosing += (s, e) => { if (busy) e.Cancel = true; };

        if (newer)
        {
            title.Text = "You already have a newer CLUTCH";
            say.Text = "This download is " + Job.Number + ". The CLUTCH in " + app + " is newer, so nothing needs to change.";
            go.Text = "Open CLUTCH";
        }
        else if (update)
        {
            title.Text = "Update CLUTCH to " + Job.Number;
            say.Text = "This updates the CLUTCH in " + app + ". Your clips, settings, heroes and stats stay as they are.";
            go.Text = "Update";
        }
        else
        {
            title.Text = "Install CLUTCH " + Job.Number;
            say.Text = "It goes in " + app + ", with a shortcut in the Start menu and on the desktop.\n\nYou also need OBS Studio. CLUTCH helps you set it up.";
            go.Text = "Install";
        }
    }

    static void Look(Button b, Color back, Color text)
    {
        b.FlatStyle = FlatStyle.Flat; b.FlatAppearance.BorderSize = 0; b.BackColor = back; b.ForeColor = text;
    }

    void Begin()
    {
        busy = true; go.Enabled = no.Enabled = false; track.Visible = true; bar.Width = 0;
        title.Text = update ? "Updating CLUTCH" : "Installing CLUTCH"; say.Text = "This takes about a minute.";
        var w = new BackgroundWorker { WorkerReportsProgress = true };
        int last = -1;
        w.DoWork += delegate { Job.Install(app, p => { if (p != last) w.ReportProgress(last = p); }); };
        w.ProgressChanged += (s, e) => { bar.Width = track.Width * e.ProgressPercentage / 100; };
        w.RunWorkerCompleted += (s, e) =>
        {
            busy = false; go.Enabled = no.Enabled = true;
            if (e.Error != null)
            {
                track.Visible = false; title.Text = "Nothing was changed"; go.Text = "Try again";
                say.Text = e.Error is Problem ? e.Error.Message : "CLUTCH couldn't be installed: " + e.Error.Message;
                return;
            }
            done = true; bar.Width = track.Width; no.Visible = false; go.Text = "Open CLUTCH"; go.Focus();
            title.Text = "CLUTCH is ready"; say.Text = "You can delete this download now. From here on, CLUTCH tells you when there's a new version.";
        };
        w.RunWorkerAsync();
    }

    void Start()
    {
        try { Process.Start(new ProcessStartInfo(Path.Combine(app, "CLUTCH.exe")) { WorkingDirectory = app, UseShellExecute = true }); }
        catch (Exception e) { MessageBox.Show("CLUTCH couldn't be opened: " + e.Message, "CLUTCH setup"); }
    }
}

static class Program
{
    [STAThread]
    static int Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "--quiet")
            try { Job.Install(args[1], delegate { }); return 0; }
            catch (Exception) { return 1; }
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        if (args.Length == 2 && args[0] == "--picture")  // what the window looks like, for a check
        {
            var w = new Window(); w.Show(); Application.DoEvents();
            using (var b = new Bitmap(w.Width, w.Height)) { w.DrawToBitmap(b, new Rectangle(0, 0, w.Width, w.Height)); b.Save(args[1]); }
            return 0;
        }
        Application.Run(new Window());
        return 0;
    }
}
