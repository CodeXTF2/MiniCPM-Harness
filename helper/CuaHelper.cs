// Windows port of desktop/cua-helper (Swift). Same protocol: JSON Lines on stdin/stdout, logs on stderr.
//   request  {"id":1,"op":"app.open","name":"Notepad","dry"?:true}
//   response {"id":1,"ok":true,"result":{...},"ms":3.2} | {"id":1,"ok":false,"error":"code: message","ms":0.1}
//   startup  {"ready":true,"version":"1"}
// Covers the operations used by the `o5` (Freefall) and `asr` routes. LivePilot methods are not implemented.
//
// Coordinates are physical pixels in the virtual desktop (the process is per-monitor DPI aware), used consistently by
// UI Automation frames, screenshots (screen_frame / scale) and mouse input.
//
// Safety: a physical Esc key press (not one injected by this process) aborts the current action and refuses every
// desktop-changing operation for HALT_MS. file.open refuses executables and scripts.
using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Automation;
using System.Windows.Forms;

class CuaError : Exception
{
    public CuaError(string code, string message) : base(code + ": " + message) { }
}

static class Native
{
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
    [DllImport("user32.dll")] public static extern int GetWindowLong(IntPtr h, int i);
    [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx, dy; public uint data, flags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort vk, scan; public uint flags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Explicit)] public struct UNION { [FieldOffset(0)] public MOUSEINPUT mi; [FieldOffset(0)] public KEYBDINPUT ki; }
    [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public UNION u; }
    [StructLayout(LayoutKind.Sequential)] public struct KBDLL { public uint vk, scan, flags, time; public IntPtr extra; }
    [StructLayout(LayoutKind.Sequential)] public struct MSG { public IntPtr hwnd; public uint message; public IntPtr w, l; public uint time; public int x, y; }
    public delegate IntPtr HookProc(int code, IntPtr w, IntPtr l);
    public delegate bool EnumProc(IntPtr h, IntPtr l);

    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll", SetLastError = true)] public static extern uint SendInput(uint n, INPUT[] inputs, int size);
    [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr h, uint cmd);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc p, IntPtr l);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int attr, out RECT r, int size);
    [DllImport("dwmapi.dll", EntryPoint = "DwmGetWindowAttribute")] public static extern int DwmGetInt(IntPtr h, int attr, out int v, int size);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr dc, uint flags);
    [DllImport("ntdll.dll")] public static extern int NtQueryInformationProcess(IntPtr p, int kind, [Out] IntPtr[] info, int size, IntPtr len);
        [DllImport("kernel32.dll")] public static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
        [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr h);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern bool QueryFullProcessImageName(IntPtr p, int flags, StringBuilder path, ref int size);
    [DllImport("user32.dll")] public static extern IntPtr SetWindowsHookEx(int id, HookProc p, IntPtr mod, uint tid);
    [DllImport("user32.dll")] public static extern IntPtr CallNextHookEx(IntPtr h, int code, IntPtr w, IntPtr l);
    [DllImport("user32.dll")] public static extern int GetMessage(out MSG m, IntPtr h, uint a, uint b);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr GetModuleHandle(string name);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern short VkKeyScan(char c);
}

class Req
{
    public string Op; public Dictionary<string, object> A; public bool Dry;
    public bool Has(string k) { return A.ContainsKey(k) && A[k] != null; }
    public string Str(string k) { object v; return A.TryGetValue(k, out v) && v != null ? Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture) : null; }
    public string ReqStr(string k) { var s = Str(k); if (string.IsNullOrEmpty(s)) throw new CuaError("bad_args", "missing " + k); return s; }
    public double Num(string k, double d) { return Has(k) ? Convert.ToDouble(A[k], System.Globalization.CultureInfo.InvariantCulture) : d; }
    public double ReqNum(string k) { if (!Has(k)) throw new CuaError("bad_args", "missing " + k); return Num(k, 0); }
    public int Int(string k, int d, int lo, int hi) { return Math.Max(lo, Math.Min(hi, (int)Num(k, d))); }
    public Dictionary<string, object> DryResult(Dictionary<string, object> o) { o["dry"] = true; return o; }
}

static partial class Program
{
    const int HALT_MS = 3000;
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = int.MaxValue, RecursionLimit = 64 };
    static StreamWriter Out;
    static readonly object OutLock = new object();
    static long haltUntil;           // Stopwatch ms; volatile access through Interlocked
    static readonly Stopwatch Clock = Stopwatch.StartNew();
    static bool envDry;
    static Native.HookProc hookRef, mouseRef;  // keep the delegates alive
    static long dueAt = long.MaxValue;         // when the request being worked on must be over
    static long userAt = -60000;     // last key or mouse action by the user, not by this process
    static long wantAt = -60000; static IntPtr wantWindow; static bool wantKey, altTab;   // last thing the user did that can bring a window to the front

    static Dictionary<string, object> D(params object[] kv)
    {
        var d = new Dictionary<string, object>();
        for (int i = 0; i + 1 < kv.Length; i += 2) d[(string)kv[i]] = kv[i + 1];
        return d;
    }
    static void Log(string s) { Console.Error.WriteLine("[cua-helper] " + s); }
    static void Emit(object o) { var s = Json.Serialize(o); lock (OutLock) { Out.Write(s + "\n"); Out.Flush(); } }

    [STAThread]
    static int Main()
    {
        try { if (!Native.SetProcessDpiAwarenessContext(new IntPtr(-4))) Native.SetProcessDPIAware(); }
        catch (EntryPointNotFoundException) { Native.SetProcessDPIAware(); }
        var utf8 = new UTF8Encoding(false);
        Out = new StreamWriter(Console.OpenStandardOutput(), utf8);
        Console.SetError(new StreamWriter(Console.OpenStandardError(), utf8) { AutoFlush = true });
        var input = new StreamReader(Console.OpenStandardInput(), utf8);
        envDry = Environment.GetEnvironmentVariable("CUA_DRY_RUN") == "1";
        if (envDry) Log("global dry-run enabled (CUA_DRY_RUN)");

        var hook = new Thread(HookLoop) { IsBackground = true, Name = "esc-hook" };
        hook.Start();
        // The shell enumeration can take a second or two; do not hold back the ready line for it.
        var apps = new Thread(() => { try { Apps.Load(); } catch (Exception e) { Log("app catalog: " + e.Message); } }) { IsBackground = true };
        apps.SetApartmentState(ApartmentState.STA);
        apps.Start();

        if (Environment.GetEnvironmentVariable("CUA_OWN_TITLE") != null) Bg.Watch();
        Emit(D("ready", true, "version", "1"));
        string line;
        // An app that hangs can hold a request for ever. Then this process ends, orderly, and the harness starts a new one.
        var limit = new Thread(() => { while (true) { Thread.Sleep(200); if (Clock.ElapsedMilliseconds > Interlocked.Read(ref dueAt)) { Log("a request took too long, ending"); Environment.Exit(3); } } }) { IsBackground = true, Name = "limit" };
        limit.Start();
        while ((line = input.ReadLine()) != null) if (line.Trim() != "") { Handle(line); Interlocked.Exchange(ref dueAt, long.MaxValue); }
        Bg.EndGuard();
        return 0;
    }

    // ─── physical Esc = stop ───
    static void HookLoop()
    {
        hookRef = (code, w, l) =>
        {
            if (code >= 0 && ((int)w == 0x101 || (int)w == 0x105))
            {
                var up = (Native.KBDLL)Marshal.PtrToStructure(l, typeof(Native.KBDLL));
                bool alt = up.vk == 0x12 || up.vk == 0xA4 || up.vk == 0xA5, tabbed = altTab; if (alt) altTab = false;
                if ((up.flags & 0x10) == 0 && (up.vk == 0x5B || up.vk == 0x5C || alt && tabbed)) { wantKey = true; Interlocked.Exchange(ref wantAt, Clock.ElapsedMilliseconds); }   // Alt+Tab switches when Alt is let go
                if ((up.flags & 0x10) == 0) Own.KeyUp();
                if ((up.flags & 0x10) == 0 && Bg.Divert(up)) return new IntPtr(1);
            }
            if (code >= 0 && ((int)w == 0x100 || (int)w == 0x104))
            {
                var k = (Native.KBDLL)Marshal.PtrToStructure(l, typeof(Native.KBDLL));
                if ((k.flags & 0x10) == 0) { Own.PhysicalKey(k.vk == 0x0D); Interlocked.Exchange(ref userAt, Clock.ElapsedMilliseconds); }
                if (k.vk == 9 && (k.flags & 0x20) != 0) altTab = true;
                if ((k.flags & 0x10) == 0 && (k.vk == 0x5B || k.vk == 0x5C || k.vk == 9 && altTab || k.vk == 0x0D && Bg.InShell())) { wantKey = true; Interlocked.Exchange(ref wantAt, Clock.ElapsedMilliseconds); }   // Windows key, Alt+Tab, Enter in the Start menu
                if (k.vk != 0x1B && (k.flags & 0x10) == 0 && Bg.Divert(k)) return new IntPtr(1);
                if (k.vk == 0x1B && (k.flags & 0x10) == 0) Interlocked.Exchange(ref haltUntil, Clock.ElapsedMilliseconds + HALT_MS);
            }
            return Native.CallNextHookEx(IntPtr.Zero, code, w, l);
        };
        if (Native.SetWindowsHookEx(13, hookRef, Native.GetModuleHandle(null), 0) == IntPtr.Zero) Log("Esc stop key unavailable");
        mouseRef = (code, w, l) =>
        {
            // MSLLHOOKSTRUCT: point (8 bytes), mouseData, flags; bit 0 of flags marks injected events.
            if (code >= 0 && (Marshal.ReadInt32(l, 12) & 1) == 0)
            {
                Interlocked.Exchange(ref userAt, Clock.ElapsedMilliseconds);
                int m1 = (int)w; if (m1 == 0x201 || m1 == 0x204 || m1 == 0x207) Own.Holding = true; else if (m1 == 0x202 || m1 == 0x205 || m1 == 0x208) Own.Holding = false;
                if (m1 == 0x201 || m1 == 0x204 || m1 == 0x207) { wantWindow = Bg.At(Marshal.ReadInt32(l, 0), Marshal.ReadInt32(l, 4)); wantKey = false; Interlocked.Exchange(ref wantAt, Clock.ElapsedMilliseconds); }
            }
            return Native.CallNextHookEx(IntPtr.Zero, code, w, l);
        };
        if (Environment.GetEnvironmentVariable("CUA_OWN_TITLE") != null) Native.SetWindowsHookEx(14, mouseRef, Native.GetModuleHandle(null), 0);
        Native.MSG m;
        while (Native.GetMessage(out m, IntPtr.Zero, 0, 0) > 0) { }
    }
    public static void CheckHalt()
    {
        if (Clock.ElapsedMilliseconds < Interlocked.Read(ref haltUntil)) throw new CuaError("user_interrupt", "the user pressed Esc; stop and wait for a new instruction");
    }
    public static void Pause(int ms)
    {
        var end = Clock.ElapsedMilliseconds + ms;
        do { CheckHalt(); Thread.Sleep((int)Math.Max(1, Math.Min(10, end - Clock.ElapsedMilliseconds))); } while (Clock.ElapsedMilliseconds < end);
    }

    static void Handle(string line)
    {
        double t0 = Clock.Elapsed.TotalMilliseconds;
        object id = null;
        Func<double> ms = () => Math.Round(Clock.Elapsed.TotalMilliseconds - t0, 2);
        try
        {
            Dictionary<string, object> o;
            try { o = Json.Deserialize<Dictionary<string, object>>(line); } catch (Exception) { throw new CuaError("bad_args", "invalid JSON line"); }
            if (o == null) throw new CuaError("bad_args", "invalid JSON line");
            o.TryGetValue("id", out id);
            var r = new Req { A = o };
            r.Op = r.ReqStr("op"); if (r.Num("limit", 0) > 0) Interlocked.Exchange(ref dueAt, Clock.ElapsedMilliseconds + (long)(1000 * r.Num("limit", 0)));
            object dry; r.Dry = envDry || (o.TryGetValue("dry", out dry) && dry is bool && (bool)dry);
            var result = Dispatch(r);
            Emit(D("id", id, "ok", true, "result", result, "ms", ms()));
        }
        catch (CuaError e) { Emit(D("id", id, "ok", false, "error", e.Message, "ms", ms())); }
        catch (Exception e) { Emit(D("id", id, "ok", false, "error", "internal: " + e.GetType().Name + " " + e.Message, "ms", ms())); }
    }

    /** Is the user in this window now, or in a menu or message box of it? */
    static bool InFront(IntPtr h)
    {
        var now = Native.GetForegroundWindow();
        return now == h || now != IntPtr.Zero && Pid(now) == Pid(h) && NativeBg.GetAncestor(now, 3) == NativeBg.GetAncestor(h, 3);
    }

    static object Dispatch(Req r)
    {
        Own.Track();
        switch (r.Op)
        {
            case "ping": return D("pong", true);
            case "permissions":
            case "permissions.request":
                // Windows has no per-app grants for UI Automation, input or capture. Elevated windows remain off limits (UIPI).
                return D("accessibility", true, "screen_recording", true, "post_events", true, "input_monitoring", true, "microphone", true);
            case "observe": return Ui.Observe(r);
            case "screenshot": return Screens.Shot(r);
            case "screen.stream.start": return Screens.Start(r);
            case "screen.stream.stop": return Screens.Stop();
            case "screen.stream.status":
            case "screen.activity": return Screens.Activity();
            case "app.list": return Apps.List();
            case "bg.list": return Bg.List();
            case "bg.release": return Bg.Rest();
            case "bg.ready": return Bg.Ready(r);
            case "bg.active": return Bg.Active(r);
            case "bg.shot": return Bg.Shot(r);
            case "bg.look": return Bg.Look(r);
            case "user.idle":
                var front = Own.Target();
                return D("ms", Clock.ElapsedMilliseconds - Interlocked.Read(ref userAt), "hands_ms", Own.HandsMs(), "pid", HostPid(Pid(front)), "window", front.ToInt64(), "title", Title(front), "diverted", Bg.Diverted, "there", r.Has("window") && InFront(new IntPtr((long)r.ReqNum("window"))));
            case "window.front":
                var want = new IntPtr((long)r.ReqNum("window"));
                if (!Native.IsWindowVisible(want)) throw new CuaError("window_gone", "the window was closed");
                for (int i = 0; i < 20 && !InFront(want); i++) { if (i % 5 == 0) Activate(want); Pause(50); }
                return D("front", InFront(want));
        }
        if (r.Op != "observe" && r.Op != "screenshot" && r.Op != "bg.shot" && r.Op != "bg.look" && r.Op != "bg.active" && r.Op != "bg.list") Bg.EndGuard();   // looking goes on beside it
        if (!r.Dry)
        {
            CheckHalt();
            if (r.Op.StartsWith("key.") || r.Op.StartsWith("mouse.") || r.Op.StartsWith("ui.")) Own.Yield(r.Op.StartsWith("key."));
        }
        switch (r.Op)
        {
            case "bg.open": return Bg.Open(r);
            case "bg.click": return Bg.Click(r);
            case "bg.type": return Bg.TypeInto(r);
            case "bg.keys": return Bg.Keys(r);
            case "bg.scroll": return Bg.Scroll(r);
            case "bg.drag": return Bg.Drag(r);
            case "test.user":     // tests only: stands for a mouse movement, for the user asking for a window, for keys (ms down, ms up, how long), or for an app that hangs
                if (Environment.GetEnvironmentVariable("CUA_TEST") != "1") throw new CuaError("bad_args", "unknown op");
                if (r.Num("hang", 0) > 0) Thread.Sleep((int)r.Num("hang", 0));
                if (r.Num("down", 0) > 0)
                {
                    int down = (int)r.Num("down", 0), rest = (int)r.Num("up", 0); long until = Clock.ElapsedMilliseconds + (long)r.Num("ms", 0);
                    new Thread(() => { while (Clock.ElapsedMilliseconds < until) { Own.PhysicalKey(false); Thread.Sleep(down); Own.KeyUp(); Thread.Sleep(rest); } }) { IsBackground = true }.Start();
                    return true;
                }
                Interlocked.Exchange(ref userAt, Clock.ElapsedMilliseconds); if (r.Num("want", 0) > 0) { wantWindow = new IntPtr((long)r.Num("window", 0)); wantKey = wantWindow == IntPtr.Zero; Interlocked.Exchange(ref wantAt, Clock.ElapsedMilliseconds); }
                return true;
            case "bg.raise": return Bg.Raise(r);
            case "app.open": return Apps.Open(r);
            case "ui.press": return Ui.Press(r);
            case "ui.focus": return Ui.Focus(r);
            case "ui.set_value": return Ui.SetValue(r);
            case "key.press": return r.Num("watch", 0) > 0 ? Watch.Press(r) : Input.Press(r);
            case "key.type": return Input.Type(r);
            case "mouse.move":
            case "mouse.click":
            case "mouse.double_click":
            case "mouse.right_click":
            case "mouse.drag":
            case "mouse.scroll": return Input.Mouse(r);
            case "url.open": return Files.OpenUrl(r);
            case "file.open": return Files.Open(r);
        }
        throw new CuaError("unknown_op", r.Op + " is not available on Windows");
    }

    // ─── windows ───
    public static string Title(IntPtr h) { var s = new StringBuilder(512); Native.GetWindowText(h, s, s.Capacity); return s.ToString(); }
    public static Rectangle Frame(IntPtr h)
    {
        Native.RECT f;
        if (Native.DwmGetWindowAttribute(h, 9, out f, Marshal.SizeOf(typeof(Native.RECT))) != 0) Native.GetWindowRect(h, out f);
        return Rectangle.FromLTRB(f.L, f.T, f.R, f.B);
    }
    public static int[] Arr(Rectangle f) { return new[] { f.X, f.Y, f.Width, f.Height }; }
    public static int Pid(IntPtr h) { uint p; Native.GetWindowThreadProcessId(h, out p); return (int)p; }
    public static string ExePath(int pid)
    {
        var p = Native.OpenProcess(0x1000, false, pid); if (p == IntPtr.Zero) return "";     // PROCESS_QUERY_LIMITED_INFORMATION: also allowed for administrator programs
        try { var s = new StringBuilder(1024); int n = s.Capacity; return Native.QueryFullProcessImageName(p, 0, s, ref n) ? s.ToString() : ""; } finally { Native.CloseHandle(p); }
    }
    public static int ParentPid(int pid)
    {
        try
        {
            var info = new IntPtr[6]; // PROCESS_BASIC_INFORMATION; the last field is the parent's id
            using (var p = Process.GetProcessById(pid)) return Native.NtQueryInformationProcess(p.Handle, 0, info, IntPtr.Size * 6, IntPtr.Zero) == 0 ? info[5].ToInt32() : 0;
        }
        catch { return 0; }
    }
    static bool IsWebView(int pid) { return ExePath(pid).EndsWith("\\msedgewebview2.exe", StringComparison.OrdinalIgnoreCase); }
    // Apps such as WhatsApp draw their content in a separate WebView2 window laid over their own one.
    public static List<IntPtr> WebViews(IntPtr host, int hostPid, Rectangle frame)
    {
        var found = new List<IntPtr>();
        Native.EnumWindows((h, l) =>
        {
            int cloaked; Native.DwmGetInt(h, 14, out cloaked, 4);
            if (h == host || !Native.IsWindowVisible(h) || cloaked != 0) return true;
            var f = Frame(h);
            if (f.Width < 40 || f.Height < 40 || !Rectangle.Inflate(frame, 12, 12).Contains(f)) return true;
            int pid = Pid(h);
            if (pid != hostPid && IsWebView(pid) && ParentPid(pid) == hostPid) found.Add(h);
            return true;
        }, IntPtr.Zero);
        return found;
    }
    public static int HostPid(int pid) { if (!IsWebView(pid)) return pid; int up = ParentPid(pid); return up > 0 && ExePath(up) != "" ? up : pid; }
    public static void Activate(IntPtr h)
    {
        if (Native.IsIconic(h)) Native.ShowWindow(h, 9);
        // Windows only lets the process that produced the last input change the foreground window; a no-op mouse event qualifies.
        // It is refused while the lock screen, a permission prompt or an administrator window is in front. That is no error here: callers look at what is in front.
        try { Input.Raw(new Native.INPUT { type = 0, u = new Native.UNION { mi = new Native.MOUSEINPUT { flags = 0x0001 } } }); } catch (CuaError) { }
        Native.SetForegroundWindow(h);
    }

    // The assistant's own small window. The user types requests into it, which puts it in front of the app being worked on.
    static class Own
    {
        const string PAGE_TITLE = "\u684c\u5ba0"; // <title> of pet.html
        const int BUSY_MS = 6000;
        static readonly HashSet<string> Terminals = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "WindowsTerminal", "cmd", "powershell", "pwsh", "conhost", "OpenConsole", "wezterm-gui", "alacritty", "mintty" };
        static long keyAt = -BUSY_MS, enterAt = -BUSY_MS, frontAt; static bool wasFront; static IntPtr lastOther;

        public static volatile bool Holding;                         // the user holds a mouse button down: a drag, a selection
        /** Time since the user last did something that a change of focus could disturb. Moving the mouse is not that. */
        public static long HandsMs() { return Holding ? 0 : Clock.ElapsedMilliseconds - Math.Max(Interlocked.Read(ref keyAt), Interlocked.Read(ref enterAt)); }
        public static void PhysicalKey(bool enter) { Interlocked.Exchange(ref enter ? ref enterAt : ref keyAt, Clock.ElapsedMilliseconds); }
        static long upAt = -BUSY_MS;
        public static void KeyUp() { Interlocked.Exchange(ref upAt, Clock.ElapsedMilliseconds); }
        /** In the middle of a key press or a drag. Between two keys of someone who types there is time enough for an app to hold the focus for an instant. */
        static bool MidStroke()
        {
            long down = Math.Max(Interlocked.Read(ref keyAt), Interlocked.Read(ref enterAt)), up = Interlocked.Read(ref upAt), now = Clock.ElapsedMilliseconds;
            return Holding || (down > up ? now - down < 600 : now - up < 20);     // a key that is held repeats, so an old one was let go unseen
        }
        /** Waits for the moment between two strokes, at most a second. Keys pressed in the instant after it still reach the user's window (Bg.Divert). */
        public static void Gap() { for (long end = Clock.ElapsedMilliseconds + 1000; MidStroke() && Clock.ElapsedMilliseconds < end;) Pause(5); }
        static readonly string OwnTitle = Environment.GetEnvironmentVariable("CUA_OWN_TITLE"); // the terminal chat of the harness
        static bool Is(IntPtr h) { if (h == IntPtr.Zero) return false; var t = Title(h); return t.EndsWith(PAGE_TITLE, StringComparison.Ordinal) || !string.IsNullOrEmpty(OwnTitle) && t.Contains(OwnTitle); }
        static bool Usable(IntPtr h)
        {
            if (h == IntPtr.Zero || !Native.IsWindowVisible(h) || Native.IsIconic(h) || Is(h)) return false;
            int cloaked; Native.DwmGetInt(h, 14, out cloaked, 4);
            var f = Frame(h);
            return cloaked == 0 && Title(h) != "" && Title(h) != "Program Manager" && f.Width > 100 && f.Height > 100 && !IsWebView(Pid(h));
        }
        /** Called for every request (about once a second or more), so it knows what was in front before our window. */
        public static void Track()
        {
            var h = Native.GetForegroundWindow(); bool own = Is(h);
            if (own && !wasFront) frontAt = Clock.ElapsedMilliseconds;
            if (!own && Usable(h)) lastOther = h;
            wasFront = own;
        }
        /** The window being worked on: the front one, or the one behind our own. */
        public static IntPtr Target()
        {
            var h = Native.GetForegroundWindow();
            if (!Is(h)) return h;
            if (Usable(lastOther)) return lastOther;
            var next = IntPtr.Zero;
            Native.EnumWindows((w, l) => { if (Native.GetWindow(w, 4) != IntPtr.Zero || !Usable(w)) return true; next = w; return false; }, IntPtr.Zero);
            return next != IntPtr.Zero ? next : h;
        }
        /** Before input: wait for the user to finish typing to us, then hand the focus back. */
        public static void Yield(bool keyboard)
        {
            var h = Native.GetForegroundWindow();
            if (!Is(h)) return;
            long now = Clock.ElapsedMilliseconds, key = Interlocked.Read(ref keyAt), enter = Interlocked.Read(ref enterAt), touched = Math.Max(key, frontAt);
            if (enter < touched && now - touched < BUSY_MS) throw new CuaError("user_typing", "the user is typing a message to you");
            if (!keyboard) return; // a click brings its window forward by itself
            var t = Target();
            if (t == h) throw new CuaError("no_target_window", "no other window is open; open the app first");
            if (Environment.GetEnvironmentVariable("CUA_TERMINALS") == null && Terminals.Contains(Path.GetFileNameWithoutExtension(ExePath(Pid(t))))) throw new CuaError("no_target_window", "the window behind is a terminal, so no keys were sent; open or click the app to use first");
            for (int i = 0; i < 20 && Native.GetForegroundWindow() != t; i++) { if (i % 5 == 0) Activate(t); Pause(50); }
            if (Native.GetForegroundWindow() != t) throw new CuaError("no_target_window", "the app could not be brought to the front; click it first");
            wasFront = false;
        }
    }

    // ─── UI Automation ───
    static class Ui
    {
        static readonly Dictionary<string, AutomationElement> Map = new Dictionary<string, AutomationElement>();
        // A control keeps its number for as long as it exists, whatever appears before it.
        static readonly Dictionary<string, int> Numbers = new Dictionary<string, int>();
        static string Number(AutomationElement e, Dictionary<string, object> o)
        {
            int[] run = null; try { run = e.GetCachedPropertyValue(AutomationElement.RuntimeIdProperty, true) as int[]; } catch (Exception) { }
            var key = run != null && run.Length > 0 ? string.Join(".", run) : o["role"] + "|" + o["title"];      // some old apps give no identity
            int n;
            for (int same = 1; ; same++)
            {
                var k = same == 1 ? key : key + "#" + same;
                if (!Numbers.TryGetValue(k, out n)) Numbers[k] = n = Numbers.Count + 1;
                if (!Map.ContainsKey("e" + n)) return "e" + n;
            }
        }
        static readonly Dictionary<string, Dictionary<string, object>> Info = new Dictionary<string, Dictionary<string, object>>();
        static readonly CacheRequest Cache = MakeCache();

        static CacheRequest MakeCache()
        {
            var c = new CacheRequest { TreeScope = TreeScope.Element, TreeFilter = Automation.ControlViewCondition, AutomationElementMode = AutomationElementMode.Full };
            foreach (var p in new[] { AutomationElement.NameProperty, AutomationElement.ControlTypeProperty, AutomationElement.BoundingRectangleProperty,
                AutomationElement.IsOffscreenProperty, AutomationElement.IsPasswordProperty, AutomationElement.HelpTextProperty,
                AutomationElement.AutomationIdProperty, AutomationElement.IsEnabledProperty, ValuePattern.ValueProperty, AutomationElement.RuntimeIdProperty }) c.Add(p);
            return c;
        }

        /** The controls inside a control, one after another. Asking for all at once is less work, but some apps name the same one as its own neighbour,
            and then the app itself would go round in circles for ever. */
        static IEnumerable<AutomationElement> Inside(AutomationElement e)
        {
            var met = new HashSet<string>();
            for (var k = TreeWalker.ControlViewWalker.GetFirstChild(e, Cache); k != null; k = TreeWalker.ControlViewWalker.GetNextSibling(k, Cache))
            {
                var id = k.GetCachedPropertyValue(AutomationElement.RuntimeIdProperty, true) as int[];
                if (id != null && id.Length > 0 && !met.Add(string.Join(".", id))) yield break;
                yield return k;
            }
        }

        // Roles keep the macOS names because the target matcher in resolve.ts keys on them.
        static string Role(ControlType t)
        {
            if (t == ControlType.Button) return "AXButton";
            if (t == ControlType.SplitButton) return "AXMenuButton";
            if (t == ControlType.Edit) return "AXTextField";
            if (t == ControlType.Document) return "AXTextArea";
            if (t == ControlType.Hyperlink) return "AXLink";
            if (t == ControlType.CheckBox) return "AXCheckBox";
            if (t == ControlType.RadioButton) return "AXRadioButton";
            if (t == ControlType.ComboBox) return "AXComboBox";
            if (t == ControlType.Slider) return "AXSlider";
            if (t == ControlType.Spinner) return "AXIncrementor";
            if (t == ControlType.MenuItem) return "AXMenuItem";
            if (t == ControlType.TabItem) return "AXTab";
            if (t == ControlType.ListItem || t == ControlType.TreeItem || t == ControlType.DataItem) return "AXRow";
            if (t == ControlType.HeaderItem) return "AXCell";
            if (t == ControlType.Image) return "AXImage";
            if (t == ControlType.Text) return "AXStaticText";
            return null;
        }
        static bool Actionable(string role) { return role != "AXStaticText" && role != "AXImage" && role != "AXRow" && role != "AXCell"; }
        static string Cut(string s, int n) { s = (s ?? "").Replace("\r", " ").Replace("\n", " ").Trim(); return s.Length <= n ? s : s.Substring(0, n) + "…"; }

        static Dictionary<string, object> Describe(AutomationElement e, string id, Rectangle clip)
        {
            var c = e.Cached;
            var role = Role(c.ControlType);
            if (role == null || c.IsOffscreen) return null;
            var b = c.BoundingRectangle;
            if (b.IsEmpty || double.IsInfinity(b.Width) || b.Width < 1 || b.Height < 1) return null;
            var f = Rectangle.Intersect(new Rectangle((int)b.X, (int)b.Y, (int)b.Width, (int)b.Height), clip);
            if (f.Width < 1 || f.Height < 1) return null;
            var value = e.GetCachedPropertyValue(ValuePattern.ValueProperty, true) as string;
            var title = c.Name;
            if (string.IsNullOrWhiteSpace(title)) title = c.HelpText;
            if (string.IsNullOrWhiteSpace(title) && !Actionable(role) && string.IsNullOrWhiteSpace(value)) return null;
            if (c.IsPassword) { role = "AXSecureTextField"; value = string.IsNullOrEmpty(value) ? null : "•••"; }
            var o = D("id", id, "role", role, "title", Cut(title, 80), "frame", Arr(f));
            if (!string.IsNullOrWhiteSpace(value)) o["value"] = Cut(value, 60);
            return o;
        }

        static Rectangle ToRect(int[] f) { return new Rectangle(f[0], f[1], f[2], f[3]); }

        public static object Observe(Req r)
        {
            int max = r.Int("max_elements", 120, 1, 1000), maxDepth = r.Int("max_depth", 25, 1, 40);
            // The Node side waits 1200 ms for observe; a partial tree is better than a timeout.
            double budget = r.Num("budget_ms", 650);
            var sw = Stopwatch.StartNew();
            var hwnd = r.Has("window") ? new IntPtr((long)r.ReqNum("window")) : Own.Target();
            if (hwnd == IntPtr.Zero) throw new CuaError("no_frontmost_app", "no foreground window");
            int pid = HostPid(Pid(hwnd));
            var exe = ExePath(pid);
            var frame = Frame(hwnd);
            var title = Title(hwnd);
            var webViews = WebViews(hwnd, pid, frame);
            if (r.Has("window")) webViews.AddRange(Bg.Popups(hwnd));
            var appName = exe == "" || exe.EndsWith("\\ApplicationFrameHost.exe", StringComparison.OrdinalIgnoreCase) ? title : Apps.NameForExe(exe);
            Map.Clear(); Info.Clear();
            var actionable = new List<KeyValuePair<Dictionary<string, object>, AutomationElement>>();
            var other = new List<KeyValuePair<Dictionary<string, object>, AutomationElement>>();
            bool truncated = false; int visited = 0;
            // UI Automation calls into the target application. A hung window must not hang the helper.
            var worker = new Thread(() =>
            {
                try
                {
                    // A part that is replaced while it is read leaves a hole. That is no moment the user could have seen, so it is read again.
                    bool again = true;
                    for (int tries = 1; again; tries++)
                    {
                        again = false; visited = 0; lock (Map) { actionable.Clear(); other.Clear(); }
                        var q = new Queue<KeyValuePair<AutomationElement, int>>();
                        q.Enqueue(new KeyValuePair<AutomationElement, int>(AutomationElement.FromHandle(hwnd), 0));
                        foreach (var w in webViews) q.Enqueue(new KeyValuePair<AutomationElement, int>(AutomationElement.FromHandle(w), 0));
                        while (q.Count > 0 && !again)
                        {
                            if (sw.ElapsedMilliseconds > budget || visited > 4000) { truncated = true; break; }
                            var item = q.Dequeue();
                            visited++; var kids = Inside(item.Key).GetEnumerator();
                            while (true)
                            {
                                AutomationElement k;
                                try { if (!kids.MoveNext()) break; k = kids.Current; } catch (ElementNotAvailableException) { if (tries < 3 && sw.ElapsedMilliseconds < budget / 2) again = true; else truncated = true; break; } catch (Exception) { break; }
                                if (sw.ElapsedMilliseconds > budget) { truncated = true; break; }
                                Dictionary<string, object> o = null; bool off = false;
                                try { o = Describe(k, "", frame); off = k.Cached.IsOffscreen; } catch (Exception) { continue; }
                                if (o != null) lock (Map) (Actionable((string)o["role"]) ? actionable : other).Add(new KeyValuePair<Dictionary<string, object>, AutomationElement>(o, k));
                                if (!off && item.Value + 1 < maxDepth) q.Enqueue(new KeyValuePair<AutomationElement, int>(k, item.Value + 1));
                            }
                        }
                    }
                }
                catch (Exception e) { Log("observe: " + e.Message); }
            }) { IsBackground = true };
            worker.Start();
            if (!worker.Join((int)budget + 150)) truncated = true;
            var elements = new List<object>();
            lock (Map)
            {
                // The centre of a multi-line link can lie on another control (the menu button in a Google result).
                // Aim at its largest line of text instead.
                foreach (var link in actionable.Where(x => (string)x.Key["role"] == "AXLink"))
                {
                    var box = ToRect((int[])link.Key["frame"]);
                    var text = other.Where(x => (string)x.Key["role"] == "AXStaticText").Select(x => ToRect((int[])x.Key["frame"]))
                        .Where(t => box.Contains(t)).OrderByDescending(t => t.Width * t.Height).FirstOrDefault();
                    if (text.Height > 0 && box.Height > text.Height * 3 / 2) link.Key["frame"] = Arr(text);
                }
                // Actionable controls first when the limit bites, then rows and text; finally reading order.
                var kept = actionable.Concat(other).Take(max).OrderBy(x => ((int[])x.Key["frame"])[1] / 12).ThenBy(x => ((int[])x.Key["frame"])[0]).ToList();
                if (actionable.Count + other.Count > max) truncated = true;
                foreach (var x in kept)
                {
                    var id = Number(x.Value, x.Key);
                    x.Key["id"] = id; Map[id] = x.Value; Info[id] = x.Key;
                    elements.Add(x.Key);
                }
            }
            var res = D("app", D("name", appName, "bundle_id", Path.GetFileName(exe), "pid", pid),
                "window", D("id", "w1", "title", title, "frame", Arr(frame)), "focused", null, "elements", elements, "visited", visited);
            if (truncated) res["truncated"] = true;
            return res;
        }

        public static KeyValuePair<Dictionary<string, object>, AutomationElement> Get(Req r)
        {
            var id = r.Str("element") ?? r.ReqStr("id");
            AutomationElement e;
            if (!Map.TryGetValue(id, out e)) throw new CuaError("element_not_found", id + " not in last observe snapshot (call observe first)");
            return new KeyValuePair<Dictionary<string, object>, AutomationElement>(Info[id], e);
        }
        static T Pattern<T>(AutomationElement e, AutomationPattern p) where T : BasePattern { object o; return e.TryGetCurrentPattern(p, out o) ? (T)o : null; }

        public static object Press(Req r)
        {
            var x = Get(r);
            if (r.Dry) return r.DryResult(D("element", x.Key, "action", "invoke", "fallback", "click_center"));
            var e = x.Value;
            Rectangle f;
            try { var b = e.Current.BoundingRectangle; if (b.IsEmpty) throw new CuaError("element_not_found", "element is gone"); f = new Rectangle((int)b.X, (int)b.Y, (int)b.Width, (int)b.Height); }
            catch (ElementNotAvailableException) { throw new CuaError("element_not_found", "element is gone"); }
            // A real click matches what the user sees and never blocks on a modal dialog the way Invoke() can.
            var frame = Rectangle.Intersect(f, SystemInformation.VirtualScreen);
            if (frame.Width > 0 && frame.Height > 0)
            {
                int cx = f.X + f.Width / 2, cy = f.Y + f.Height / 2;
                Input.Click(cx, cy, 0, 1);
                return D("element", x.Key, "method", "click", "point", new[] { cx, cy });
            }
            var inv = Pattern<InvokePattern>(e, InvokePattern.Pattern);
            if (inv == null) throw new CuaError("press_failed", "element is off screen and not invokable");
            inv.Invoke();
            return D("element", x.Key, "method", "invoke");
        }
        public static object Focus(Req r)
        {
            var x = Get(r);
            if (r.Dry) return r.DryResult(D("element", x.Key, "action", "focus"));
            try { x.Value.SetFocus(); } catch (Exception e) { throw new CuaError("ax_failed", "focus: " + e.Message); }
            return D("element", x.Key);
        }
        public static object SetValue(Req r)
        {
            var x = Get(r); var text = r.Str("text");
            if (text == null) throw new CuaError("bad_args", "missing text");
            if (r.Dry) return r.DryResult(D("element", x.Key, "action", "set value", "text", text));
            try
            {
                try { x.Value.SetFocus(); } catch (Exception) { }
                var v = Pattern<ValuePattern>(x.Value, ValuePattern.Pattern);
                if (v != null && !v.Current.IsReadOnly) { v.SetValue(text); return D("element", x.Key, "method", "value"); }
            }
            catch (ElementNotAvailableException) { throw new CuaError("element_not_found", "element is gone"); }
            catch (Exception e) { Log("set_value falls back to typing: " + e.GetType().Name); }
            var f = (int[])x.Key["frame"];
            Input.Click(f[0] + f[2] / 2, f[1] + f[3] / 2, 0, 1);
            Pause(60);
            Input.Combo("ctrl+a");
            Pause(30);
            Input.TypeText(text);
            return D("element", x.Key, "method", "typed");
        }
    }

    // ─── screen ───
    static class Screens
    {
        const int TW = 64, TH = 36, THUMB_DIFF = 12;
        static readonly object L = new object();
        static Thread loop; static volatile bool on; static int maxWidth = 1280, fps = 2;
        static Bitmap latest; static Rectangle latestFrame; static int seq; static double latestAt, activeAt;
        static readonly List<KeyValuePair<int, byte[]>> thumbs = new List<KeyValuePair<int, byte[]>>();
        static string cacheB64; static int cacheSeq = -1, cacheBytes; static double cacheQ;

        static Rectangle Display()
        {
            var h = Native.GetForegroundWindow();
            return (h != IntPtr.Zero ? Screen.FromHandle(h) : Screen.PrimaryScreen).Bounds;
        }
        static Bitmap Capture(Rectangle b, int maxW)
        {
            int w = Math.Min(maxW, b.Width), h = (int)Math.Round(b.Height * (double)w / b.Width);
            using (var full = new Bitmap(b.Width, b.Height, PixelFormat.Format24bppRgb))
            {
                try { using (var g = Graphics.FromImage(full)) g.CopyFromScreen(b.Location, Point.Empty, b.Size, CopyPixelOperation.SourceCopy); }
                catch (System.ComponentModel.Win32Exception) { throw new CuaError("capture_failed", "the screen cannot be captured (locked, or a secure desktop is showing)"); }
                var small = new Bitmap(w, h, PixelFormat.Format24bppRgb);
                using (var g = Graphics.FromImage(small)) { g.InterpolationMode = InterpolationMode.HighQualityBilinear; g.DrawImage(full, new Rectangle(0, 0, w, h)); }
                return small;
            }
        }
        static byte[] Thumb(Bitmap b)
        {
            using (var t = new Bitmap(TW, TH, PixelFormat.Format24bppRgb))
            {
                using (var g = Graphics.FromImage(t)) { g.InterpolationMode = InterpolationMode.HighQualityBilinear; g.DrawImage(b, new Rectangle(0, 0, TW, TH)); }
                var d = t.LockBits(new Rectangle(0, 0, TW, TH), ImageLockMode.ReadOnly, PixelFormat.Format24bppRgb);
                var raw = new byte[d.Stride * TH]; Marshal.Copy(d.Scan0, raw, 0, raw.Length); t.UnlockBits(d);
                var o = new byte[TW * TH];
                for (int y = 0; y < TH; y++) for (int x = 0; x < TW; x++) { int i = y * d.Stride + x * 3; o[y * TW + x] = (byte)((raw[i] * 29 + raw[i + 1] * 150 + raw[i + 2] * 77) >> 8); }
                return o;
            }
        }
        static double Diff(byte[] a, byte[] b) { int n = 0; for (int i = 0; i < a.Length; i++) if (Math.Abs(a[i] - b[i]) > THUMB_DIFF) n++; return (double)n / a.Length; }

        static void Loop()
        {
            while (on)
            {
                double t0 = Clock.Elapsed.TotalMilliseconds;
                try { Push(Display()); } catch (Exception) { /* locked or secure desktop: keep the stream and retry */ }
                Thread.Sleep((int)Math.Max(20, 1000.0 / fps - (Clock.Elapsed.TotalMilliseconds - t0)));
            }
        }
        static void Push(Rectangle b)
        {
            var bmp = Capture(b, maxWidth); var th = Thumb(bmp); double now = Clock.Elapsed.TotalMilliseconds;
            lock (L)
            {
                double delta = thumbs.Count > 0 && latestFrame == b ? Diff(thumbs[thumbs.Count - 1].Value, th) : 1;
                if (delta > 0.002) activeAt = now;
                latestAt = now;
                if (delta == 0 && latest != null) { bmp.Dispose(); return; }
                if (latestFrame != b) thumbs.Clear();
                if (latest != null) latest.Dispose();
                latest = bmp; latestFrame = b; seq++;
                thumbs.Add(new KeyValuePair<int, byte[]>(seq, th));
                if (thumbs.Count > 240) thumbs.RemoveAt(0);
            }
        }
        public static object Start(Req r)
        {
            maxWidth = r.Int("max_width", 1280, 320, 2560); fps = r.Int("fps", 2, 1, 10);
            if (!on) { on = true; loop = new Thread(Loop) { IsBackground = true, Name = "screen" }; loop.Start(); }
            return Activity();
        }
        public static object Stop() { on = false; return Activity(); }
        public static object Activity()
        {
            lock (L) return on ? D("streaming", true, "seq", seq, "quiet_ms", Math.Round(Clock.Elapsed.TotalMilliseconds - activeAt, 2)) : D("streaming", false);
        }
        static string Jpeg(Bitmap b, double q, out int bytes)
        {
            var enc = ImageCodecInfo.GetImageEncoders().First(x => x.MimeType == "image/jpeg");
            using (var ps = new EncoderParameters(1)) using (var ms = new MemoryStream())
            {
                ps.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, (long)(q * 100));
                b.Save(ms, enc, ps); bytes = (int)ms.Length;
                return Convert.ToBase64String(ms.GetBuffer(), 0, (int)ms.Length);
            }
        }
        static Dictionary<string, object> Result(string b64, int bytes, int w, int h, Rectangle f)
        {
            return D("image_base64", b64, "mime", "image/jpeg", "image_width", w, "image_height", h, "screen_frame", Arr(f), "scale", (double)f.Width / w, "bytes", bytes);
        }
        public static object Shot(Req r)
        {
            int mw = r.Int("max_width", 1280, 320, 2560); double q = Math.Max(0.2, Math.Min(0.95, r.Num("quality", 0.6)));
            var b = Display();
            if (on)
            {
                double age; bool other; lock (L) { age = Clock.Elapsed.TotalMilliseconds - latestAt; other = latest == null || latestFrame != b; }
                if (other || age > 250) Push(b); // always act on what is on screen now
                lock (L)
                {
                    double changed = 1; bool hasSince = r.Has("since_seq");
                    if (hasSince)
                    {
                        int since = (int)r.Num("since_seq", 0);
                        var old = thumbs.FirstOrDefault(t => t.Key == since);
                        if (old.Value != null) changed = Diff(old.Value, thumbs[thumbs.Count - 1].Value);
                        if (changed <= r.Num("reuse_below", 0)) return D("unchanged", true, "seq", since, "changed_fraction", Math.Round(changed, 4), "source", "stream");
                    }
                    if (cacheSeq != seq || cacheQ != q) { cacheB64 = Jpeg(latest, q, out cacheBytes); cacheSeq = seq; cacheQ = q; }
                    var o = Result(cacheB64, cacheBytes, latest.Width, latest.Height, latestFrame);
                    o["source"] = "stream"; o["seq"] = seq; if (hasSince) o["changed_fraction"] = Math.Round(changed, 4);
                    return o;
                }
            }
            using (var bmp = Capture(b, mw)) { int n; var s = Jpeg(bmp, q, out n); var o = Result(s, n, bmp.Width, bmp.Height, b); o["source"] = "oneshot"; return o; }
        }
    }

    // ─── keyboard and mouse ───
    // Tells whether a key press changed anything in the front window, so a stuck game or list can be noticed.
    static class Watch
    {
        const int N = 48, DIFF = 10, SETTLE_MS = 220;
        static byte[] last; static IntPtr lastWindow;

        // The window's own picture on a small grey grid; other windows lying over it do not count.
        static byte[] Grab(IntPtr h)
        {
            Native.RECT r; Native.GetWindowRect(h, out r);
            int w = r.R - r.L, t = r.B - r.T;
            if (w < 50 || t < 50) return null;
            using (var full = new Bitmap(w, t, PixelFormat.Format24bppRgb))
            using (var small = new Bitmap(N, N, PixelFormat.Format24bppRgb))
            {
                using (var g = Graphics.FromImage(full)) { var dc = g.GetHdc(); bool ok = Native.PrintWindow(h, dc, 2); g.ReleaseHdc(dc); if (!ok) return null; }
                using (var g = Graphics.FromImage(small)) { g.InterpolationMode = InterpolationMode.HighQualityBilinear; g.DrawImage(full, new Rectangle(0, 0, N, N)); }
                var o = new byte[N * N];
                for (int y = 0; y < N; y++) for (int x = 0; x < N; x++) { var c = small.GetPixel(x, y); o[y * N + x] = (byte)((c.R * 3 + c.G * 6 + c.B) / 10); }
                return o.All(v => v == o[0]) ? null : o; // a blank picture means the window cannot be read this way
            }
        }
        public static object Press(Req r)
        {
            if (r.Dry) return Input.Press(r);
            var h = Native.GetForegroundWindow();
            var before = Grab(h);
            var res = (Dictionary<string, object>)Input.Press(r);
            Pause(SETTLE_MS);
            var after = Native.GetForegroundWindow() == h ? Grab(h) : null;
            if (before != null && after != null)
            {
                int changed = 0;
                for (int i = 0; i < after.Length; i++)
                {
                    // Cells that moved while no key was pressed are adverts or animations.
                    bool noisy = last != null && lastWindow == h && Math.Abs(last[i] - before[i]) > DIFF;
                    if (!noisy && Math.Abs(after[i] - before[i]) > DIFF) changed++;
                }
                res["changed"] = changed;
            }
            last = after; lastWindow = h;
            return res;
        }
    }

    static class Input
    {
        static readonly Dictionary<string, ushort> Keys = new Dictionary<string, ushort> {
            {"return",0x0D},{"enter",0x0D},{"tab",9},{"space",0x20},{"spacebar",0x20},{"escape",0x1B},{"esc",0x1B},{"backspace",8},{"bs",8},
            // On a Mac the key called "delete" is Backspace and "forwarddelete" is Delete; commands.ts follows that naming.
            {"delete",8},{"forwarddelete",0x2E},{"del",0x2E},{"insert",0x2D},{"home",0x24},{"end",0x23},{"pageup",0x21},{"pgup",0x21},{"page_up",0x21},
            {"pagedown",0x22},{"pgdn",0x22},{"page_down",0x22},{"left",0x25},{"up",0x26},{"right",0x27},{"down",0x28},
            {"arrowleft",0x25},{"arrowup",0x26},{"arrowright",0x27},{"arrowdown",0x28},{"win",0x5B},{"menu",0x5D},{"printscreen",0x2C},
            {"minus",0xBD},{"equal",0xBB},{"equals",0xBB},{"plus",0xBB},{"comma",0xBC},{"period",0xBE},{"dot",0xBE},{"slash",0xBF},{"backslash",0xDC},{"semicolon",0xBA},{"quote",0xDE},{"backtick",0xC0},{"grave",0xC0} };
        static readonly HashSet<ushort> Extended = new HashSet<ushort> { 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D, 0x2C };

        public static void Raw(params Native.INPUT[] i)
        {
            if (Native.SendInput((uint)i.Length, i, Marshal.SizeOf(typeof(Native.INPUT))) != i.Length)
                throw new CuaError("input_blocked", "Windows blocked the input (an administrator window or the lock screen is in front)");
        }
        static Native.INPUT Key(ushort vk, bool up)
        {
            return new Native.INPUT { type = 1, u = new Native.UNION { ki = new Native.KEYBDINPUT { vk = vk, flags = (up ? 2u : 0u) | (Extended.Contains(vk) ? 1u : 0u) } } };
        }
        // Mac chords the model may still produce, translated to what they mean on Windows.
        static string Translate(string s)
        {
            switch (s.ToLowerInvariant().Replace(" ", ""))
            {
                case "cmd+space": case "command+space": return "win";
                case "cmd+tab": case "command+tab": return "alt+tab";
                case "cmd+q": case "command+q": return "alt+f4";
                case "cmd+shift+z": case "command+shift+z": return "ctrl+y";
                case "cmd+left": return "home"; case "cmd+right": return "end";
                case "cmd+up": return "ctrl+home"; case "cmd+down": return "ctrl+end";
                default: return s;
            }
        }
        public static bool IsExtended(ushort vk) { return Extended.Contains(vk); }
        public static List<ushort> Parse(string raw)
        {
            var s = Translate(raw.Trim());
            var parts = (s.EndsWith("++") ? s.Substring(0, s.Length - 2).Split('+').Concat(new[] { "=" }) : s == "+" ? new[] { "=" }.AsEnumerable() : s.Split('+')).Select(p => p.Trim()).Where(p => p != "").ToList();
            if (parts.Count == 0) throw new CuaError("bad_args", "empty keys");
            var outp = new List<ushort>();
            foreach (var m in parts.Take(parts.Count - 1))
            {
                ushort vk;
                switch (m.ToLowerInvariant())
                {
                    case "cmd": case "command": case "ctrl": case "control": vk = 0x11; break;
                    case "alt": case "option": case "opt": vk = 0x12; break;
                    case "shift": vk = 0x10; break;
                    case "win": case "windows": case "super": case "meta": vk = 0x5B; break;
                    default: throw new CuaError("bad_args", "unknown modifier '" + m + "' in '" + raw + "'");
                }
                if (!outp.Contains(vk)) outp.Add(vk);
            }
            var k = parts[parts.Count - 1]; var kl = k.ToLowerInvariant(); ushort code; int fn;
            if (Keys.TryGetValue(kl, out code)) outp.Add(code);
            else if (kl.Length > 1 && kl[0] == 'f' && int.TryParse(kl.Substring(1), out fn) && fn >= 1 && fn <= 24) outp.Add((ushort)(0x6F + fn));
            else if (k.Length == 1)
            {
                short v = Native.VkKeyScan(kl[0]);
                if (v == -1) throw new CuaError("bad_args", "unknown key '" + k + "'");
                if ((v & 0x100) != 0 && !outp.Contains(0x10)) outp.Add(0x10);
                outp.Add((ushort)(v & 0xFF));
            }
            else throw new CuaError("bad_args", "unknown key '" + k + "' in '" + raw + "'");
            return outp;
        }
        public static void Combo(string s)
        {
            CheckHalt();
            var ks = Parse(s);
            Raw(ks.Select(k => Key(k, false)).ToArray());
            Thread.Sleep(12);
            Raw(Enumerable.Reverse(ks).Select(k => Key(k, true)).ToArray());
        }
        public static object Press(Req r)
        {
            var keys = r.ReqStr("keys"); int n = r.Int("repeat", 1, 1, 50);
            var o = D("spec", keys, "codes", Parse(keys).Select(x => (int)x).ToArray(), "repeat", n);
            if (r.Dry) return r.DryResult(o);
            for (int i = 0; i < n; i++) { Combo(keys); if (n > 1) Pause(15); }
            return o;
        }
        public static void TypeText(string text)
        {
            foreach (var ch in text.Replace("\r\n", "\n"))
            {
                CheckHalt();
                if (ch == '\n' || ch == '\t') { ushort vk = ch == '\n' ? (ushort)0x0D : (ushort)9; Raw(Key(vk, false), Key(vk, true)); Thread.Sleep(10); continue; }
                Raw(new Native.INPUT { type = 1, u = new Native.UNION { ki = new Native.KEYBDINPUT { scan = ch, flags = 4 } } },
                    new Native.INPUT { type = 1, u = new Native.UNION { ki = new Native.KEYBDINPUT { scan = ch, flags = 6 } } });
                Thread.Sleep(3);
            }
        }
        public static object Type(Req r)
        {
            var t = r.Str("text"); if (t == null) throw new CuaError("bad_args", "missing text");
            if (r.Dry) return r.DryResult(D("chars", t.Length, "text", t));
            TypeText(t);
            return D("chars", t.Length);
        }

        static void MouseEv(uint flags, uint data) { Raw(new Native.INPUT { type = 0, u = new Native.UNION { mi = new Native.MOUSEINPUT { flags = flags, data = data } } }); }
        static void MoveTo(double x, double y)
        {
            int vx = Native.GetSystemMetrics(76), vy = Native.GetSystemMetrics(77), vw = Native.GetSystemMetrics(78), vh = Native.GetSystemMetrics(79);
            if (x < vx || y < vy || x >= vx + vw || y >= vy + vh) throw new CuaError("bad_args", "point is outside the desktop");
            // +0.5 lands on the pixel centre; without it the 0..65535 mapping can fall one pixel short.
            Raw(new Native.INPUT { type = 0, u = new Native.UNION { mi = new Native.MOUSEINPUT { dx = (int)((x - vx + 0.5) * 65536 / vw), dy = (int)((y - vy + 0.5) * 65536 / vh), flags = 0x0001 | 0x8000 | 0x4000 } } });
        }
        public static void Click(double x, double y, int button, int count)
        {
            CheckHalt();
            uint down = button == 1 ? 8u : button == 2 ? 0x20u : 2u;
            MoveTo(x, y); Pause(15);
            for (int i = 0; i < count; i++) { MouseEv(down, 0); Thread.Sleep(12); MouseEv(down * 2, 0); if (i + 1 < count) Pause(40); }
        }
        public static object Mouse(Req r)
        {
            if (r.Op == "mouse.drag" && r.Has("points"))
            {
                var ps = ((System.Collections.IEnumerable)r.A["points"]).Cast<System.Collections.IEnumerable>().Select(p => p.Cast<object>().Select(Convert.ToDouble).ToArray()).ToList();
                if (ps.Count < 2) throw new CuaError("bad_args", "a drag needs two points"); if (r.Dry) return r.DryResult(D("points", ps.Count));
                CheckHalt(); MoveTo(ps[0][0], ps[0][1]); Pause(15); MouseEv(2, 0);
                try
                {
                    Pause(40);
                    for (int k = 1; k < ps.Count; k++)
                    {
                        double dx = ps[k][0] - ps[k - 1][0], dy = ps[k][1] - ps[k - 1][1]; int n = Math.Max(2, Math.Min(16, (int)(Math.Sqrt(dx * dx + dy * dy) / 12)));
                        for (int i = 1; i <= n; i++) { MoveTo(ps[k - 1][0] + dx * i / n, ps[k - 1][1] + dy * i / n); Pause(8); }
                    }
                    Pause(40);
                }
                finally { MouseEv(4, 0); } // never leave the button held, also when Esc interrupts
                return D("points", ps.Count);
            }
            double x = 0, y = 0; bool at = r.Has("x") && r.Has("y");
            if (r.Op != "mouse.scroll" || at) { x = r.ReqNum("x"); y = r.ReqNum("y"); }
            switch (r.Op)
            {
                case "mouse.move":
                    if (r.Dry) return r.DryResult(D("to", new[] { x, y }));
                    MoveTo(x, y); return D("to", new[] { x, y });
                case "mouse.drag":
                    double x2 = r.ReqNum("x2"), y2 = r.ReqNum("y2");
                    var od = D("from", new[] { x, y }, "to", new[] { x2, y2 });
                    if (r.Dry) return r.DryResult(od);
                    MoveTo(x, y); Pause(15); MouseEv(2, 0);
                    try { Pause(40); for (int i = 1; i <= 16; i++) { MoveTo(x + (x2 - x) * i / 16, y + (y2 - y) * i / 16); Pause(12); } Pause(40); }
                    finally { MouseEv(4, 0); } // never leave the button held, also when Esc interrupts
                    return od;
                case "mouse.scroll":
                    var dir = (r.Str("direction") ?? "down").ToLowerInvariant(); int amount = r.Int("amount", 5, 1, 100);
                    if (dir != "up" && dir != "down" && dir != "left" && dir != "right") throw new CuaError("bad_args", "direction must be up|down|left|right");
                    var os = D("direction", dir, "amount", amount);
                    if (r.Dry) return r.DryResult(os);
                    if (at) { MoveTo(x, y); Pause(15); }
                    int delta = (dir == "up" || dir == "right" ? 1 : -1) * 40; // one macOS line is about a third of a wheel notch
                    for (int i = 0; i < amount; i++) { MouseEv(dir == "up" || dir == "down" ? 0x800u : 0x1000u, unchecked((uint)delta)); Pause(6); }
                    return os;
                default:
                    var bn = (r.Str("button") ?? "left").ToLowerInvariant();
                    int b = r.Op == "mouse.right_click" || bn == "right" ? 1 : bn == "middle" || bn == "center" ? 2 : 0;
                    int n = r.Op == "mouse.double_click" ? 2 : r.Int("count", 1, 1, 3);
                    var oc = D("at", new[] { x, y }, "button", b == 1 ? "right" : b == 2 ? "middle" : "left", "count", n);
                    if (r.Dry) return r.DryResult(oc);
                    Click(x, y, b, n); return oc;
            }
        }
    }

    // ─── applications ───
    static class Apps
    {
        class App { public string Name, Id, Path; }
        static volatile List<App> catalog = new List<App>();
        static readonly ManualResetEvent loaded = new ManualResetEvent(false);
        static readonly Dictionary<string, string> Alias = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase) {
            {"finder","File Explorer"},{"explorer","File Explorer"},{"files","File Explorer"},{"访达","File Explorer"},{"文件资源管理器","File Explorer"},
            {"system settings","Settings"},{"system preferences","Settings"},{"设置","Settings"},{"计算器","Calculator"},{"记事本","Notepad"},{"textedit","Notepad"},
            {"画图","Paint"},{"mspaint","Paint"},{"vscode","Visual Studio Code"},{"vs code","Visual Studio Code"},{"chrome","Google Chrome"},{"edge","Microsoft Edge"},
            {"activity monitor","Task Manager"},{"word","Word"},{"cmd","Command Prompt"} };
        static readonly HashSet<string> Browser = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "browser", "web browser", "default browser", "safari", "浏览器", "默认浏览器" };

        public static void Load()
        {
            try
            {
                var list = new List<App>();
                dynamic shell = Activator.CreateInstance(System.Type.GetTypeFromProgID("Shell.Application"));
                foreach (dynamic it in shell.NameSpace("shell:AppsFolder").Items())
                {
                    string path = null; try { path = it.ExtendedProperty("System.Link.TargetParsingPath") as string; } catch (Exception) { }
                    list.Add(new App { Name = (string)it.Name, Id = (string)it.Path, Path = path ?? "" });
                }
                catalog = list.OrderBy(a => a.Name, StringComparer.CurrentCultureIgnoreCase).ToList();
                Log("app catalog: " + list.Count + " apps");
            }
            finally { loaded.Set(); }
        }
        static List<App> Catalog() { loaded.WaitOne(4000); return catalog; }
        static bool Noise(App a) { return a.Name.IndexOf("uninstall", StringComparison.OrdinalIgnoreCase) >= 0 || a.Id.StartsWith("http", StringComparison.OrdinalIgnoreCase); }
        public static object List() { return Catalog().Where(a => !Noise(a)).Select(a => (object)D("name", a.Name, "bundle_id", a.Id, "path", a.Path)).ToList(); }
        public static string NameForExe(string exe)
        {
            var hit = catalog.FirstOrDefault(a => string.Equals(a.Path, exe, StringComparison.OrdinalIgnoreCase));
            if (hit != null) return hit.Name;
            // Packaged apps live in ...\WindowsApps\<family>_<version>...; their catalog id starts with the same family.
            int at = exe.IndexOf("\\WindowsApps\\", StringComparison.OrdinalIgnoreCase);
            if (at >= 0) { var fam = exe.Substring(at + 13).Split('_')[0]; hit = catalog.FirstOrDefault(a => a.Id.StartsWith(fam + "_", StringComparison.OrdinalIgnoreCase)); if (hit != null) return hit.Name; }
            try { var d = FileVersionInfo.GetVersionInfo(exe).FileDescription; if (!string.IsNullOrWhiteSpace(d)) return d; } catch (Exception) { }
            return Path.GetFileNameWithoutExtension(exe);
        }
        static App Resolve(string q)
        {
            if (q.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) q = Path.GetFileNameWithoutExtension(q);
            string al; if (Alias.TryGetValue(q, out al)) q = al;
            var c = Catalog().Where(a => !Noise(a)).ToList();
            return c.FirstOrDefault(a => a.Name.Equals(q, StringComparison.OrdinalIgnoreCase))
                ?? c.Where(a => a.Name.StartsWith(q, StringComparison.OrdinalIgnoreCase)).OrderBy(a => a.Name.Length).FirstOrDefault()
                ?? c.Where(a => a.Name.IndexOf(q, StringComparison.OrdinalIgnoreCase) >= 0).OrderBy(a => a.Name.Length).FirstOrDefault()
                ?? c.FirstOrDefault(a => a.Path != "" && Path.GetFileNameWithoutExtension(a.Path).Equals(q, StringComparison.OrdinalIgnoreCase));
        }
        static IntPtr FindWindow(App a)
        {
            var found = IntPtr.Zero;
            bool explorer = a.Path.EndsWith("\\explorer.exe", StringComparison.OrdinalIgnoreCase);
            if (a.Path == "" || explorer) return found; // packaged apps reactivate themselves; explorer.exe also owns the desktop and taskbar
            Native.EnumWindows((h, l) =>
            {
                int cloaked; Native.DwmGetInt(h, 14, out cloaked, 4);
                if (!Native.IsWindowVisible(h) || cloaked != 0 || Native.GetWindow(h, 4) != IntPtr.Zero || Title(h) == "") return true;
                if (!string.Equals(ExePath(Pid(h)), a.Path, StringComparison.OrdinalIgnoreCase)) return true;
                found = h; return false;
            }, IntPtr.Zero);
            return found;
        }
        static App Need(string q)
        {
            var a = Resolve(q); if (a != null) return a;
            var near = Catalog().Where(x => !Noise(x) && q.Split(' ').Any(w => w.Length > 2 && x.Name.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0)).Take(5).Select(x => x.Name).ToArray();
            throw new CuaError("app_not_found", q + (near.Length > 0 ? " (did you mean: " + string.Join(", ", near) + "?)" : ""));
        }
        /** An open window of the app, also of a packaged one (its window title or program folder tells). */
        public static IntPtr Existing(string q, out string name)
        {
            var a = Need(q); name = a.Name; var h = FindWindow(a); if (h != IntPtr.Zero) return h;
            var found = IntPtr.Zero; string title = a.Name, family = a.Id.Contains("!") ? a.Id.Split('!')[0].Split('_')[0] : null; if (family == null) return found;
            Native.EnumWindows((w, l) =>
            {
                int cloaked; Native.DwmGetInt(w, 14, out cloaked, 4); if (!Native.IsWindowVisible(w) || cloaked != 0 || Title(w) == "" || Native.GetWindow(w, 4) != IntPtr.Zero) return true;
                var exe = ExePath(Pid(w));
                if (exe.IndexOf("\\" + family + "_", StringComparison.OrdinalIgnoreCase) < 0 && !(exe.EndsWith("\\ApplicationFrameHost.exe", StringComparison.OrdinalIgnoreCase) && Title(w).EndsWith(title, StringComparison.OrdinalIgnoreCase))) return true;
                found = w; return false;
            }, IntPtr.Zero);
            return found;
        }
        /** Recognises a new window of the app the moment it appears. Its title may not be set yet. */
        public static Func<IntPtr, bool> Matcher(string q)
        {
            var a = Need(q); string family = a.Id.Contains("!") ? a.Id.Split('!')[0].Split('_')[0] : null;
            return w =>
            {
                if ((Native.GetWindowLong(w, -16) & 0x00C00000) != 0x00C00000) return false;   // no title bar: not a main window
                var exe = ExePath(Pid(w));
                if (family != null) return exe.IndexOf("\\" + family + "_", StringComparison.OrdinalIgnoreCase) >= 0 || exe.EndsWith("\\ApplicationFrameHost.exe", StringComparison.OrdinalIgnoreCase);
                return a.Path != "" && string.Equals(exe, a.Path, StringComparison.OrdinalIgnoreCase);
            };
        }
        public static void Launch(string q) { Process.Start(new ProcessStartInfo("explorer.exe", "\"shell:AppsFolder\\" + Need(q).Id + "\"") { UseShellExecute = false }); }
        public static object Open(Req r)
        {
            var q = r.ReqStr("name").Trim();
            if (Browser.Contains(q))
            {
                if (r.Dry) return r.DryResult(D("action", "open default browser"));
                Files.Shell("https://www.bing.com"); return D("resolved", D("name", "default browser"));
            }
            var a = Resolve(q);
            if (a == null)
            {
                var near = Catalog().Where(x => !Noise(x) && q.Split(' ').Any(w => w.Length > 2 && x.Name.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0)).Take(5).Select(x => x.Name).ToArray();
                throw new CuaError("app_not_found", q + (near.Length > 0 ? " (did you mean: " + string.Join(", ", near) + "?)" : ""));
            }
            var h = FindWindow(a); var res = D("resolved", D("name", a.Name, "bundle_id", a.Id, "path", a.Path), "was_running", h != IntPtr.Zero);
            if (r.Dry) { res["action"] = h != IntPtr.Zero ? "activate" : "launch"; return r.DryResult(res); }
            if (h != IntPtr.Zero)
            {
                for (int i = 0; i < 20 && Native.GetForegroundWindow() != h; i++) { if (i % 5 == 0) Activate(h); Pause(50); }
                if (Native.GetForegroundWindow() != h) res["behind"] = true;
                return res;
            }
            var before = Native.GetForegroundWindow();
            Process.Start(new ProcessStartInfo("explorer.exe", "\"shell:AppsFolder\\" + a.Id + "\"") { UseShellExecute = false });
            // Wait for the new window so the next observe sees it. Windows often opens it behind the current one, so bring it forward.
            for (int i = 0; i < 60; i++)
            {
                Pause(50);
                var now = Native.GetForegroundWindow(); var w = FindWindow(a);
                if (w != IntPtr.Zero && string.Equals(ExePath(Pid(now)), a.Path, StringComparison.OrdinalIgnoreCase)) { res["pid"] = Pid(now); return res; }
                if (w != IntPtr.Zero) { if (i % 4 == 0) Activate(w); continue; }
                if (now != before && now != IntPtr.Zero && Title(now) != "") { res["pid"] = Pid(now); return res; }
            }
            if (FindWindow(a) != IntPtr.Zero || Title(Native.GetForegroundWindow()).IndexOf(a.Name, StringComparison.OrdinalIgnoreCase) < 0) res["behind"] = true;
            res["pending"] = true; return res;
        }
    }

    // ─── files and links ───
    static class Files
    {
        static readonly HashSet<string> Blocked = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { ".exe", ".com", ".scr", ".pif", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse",
            ".wsf", ".wsh", ".hta", ".msi", ".msp", ".msix", ".appx", ".reg", ".cpl", ".jar", ".py", ".pyw", ".lnk", ".url", ".inf", ".application", ".chm", ".sh", ".msc", ".scf" };
        public static void Shell(string target) { Process.Start(new ProcessStartInfo(target) { UseShellExecute = true }); }

        public static object OpenUrl(Req r)
        {
            var s = r.ReqStr("url").Trim(); if (s.IndexOf("://") < 0 && !s.StartsWith("mailto:")) s = "https://" + s;
            Uri u; if (!Uri.TryCreate(s, UriKind.Absolute, out u) || (u.Scheme != "http" && u.Scheme != "https" && u.Scheme != "mailto")) throw new CuaError("bad_args", "only http, https and mailto links can be opened");
            if (r.Dry) return r.DryResult(D("url", u.AbsoluteUri));
            Shell(u.AbsoluteUri); return D("url", u.AbsoluteUri);
        }
        static int Rank(string name, string q)
        {
            if (name.Equals(q, StringComparison.OrdinalIgnoreCase) || Path.GetFileNameWithoutExtension(name).Equals(q, StringComparison.OrdinalIgnoreCase)) return 0;
            if (name.StartsWith(q, StringComparison.OrdinalIgnoreCase)) return 1;
            return name.IndexOf(q, StringComparison.OrdinalIgnoreCase) >= 0 ? 2 : 99;
        }
        public static object Open(Req r)
        {
            var q = r.ReqStr("name").Trim(); var home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            var dirs = new List<string> { Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), Path.Combine(home, "Downloads"),
                Environment.GetFolderPath(Environment.SpecialFolder.MyPictures), Environment.GetFolderPath(Environment.SpecialFolder.MyMusic), Environment.GetFolderPath(Environment.SpecialFolder.MyVideos) };
            var bare = q.TrimEnd('/', '\\'); if (bare.StartsWith("~")) bare = home + bare.Substring(1);
            bare = bare.Replace('/', '\\');
            string hit = null;
            if (Path.IsPathRooted(bare)) { if (bare.StartsWith("\\\\")) throw new CuaError("refused", "network paths are not opened"); if (File.Exists(bare) || Directory.Exists(bare)) hit = bare; }
            else
            {
                hit = dirs.FirstOrDefault(d => Path.GetFileName(d).Equals(bare, StringComparison.OrdinalIgnoreCase));
                if (hit == null) hit = dirs.Concat(new[] { home }).Where(Directory.Exists).SelectMany(d => { try { return Directory.GetFileSystemEntries(d); } catch (Exception) { return new string[0]; } })
                    .Select(p => new { p, rank = Rank(Path.GetFileName(p), bare) }).Where(x => x.rank < 99).OrderBy(x => x.rank).ThenBy(x => x.p.Length).Select(x => x.p).FirstOrDefault();
            }
            if (hit == null) throw new CuaError("file_not_found", q);
            if (File.Exists(hit) && Blocked.Contains(Path.GetExtension(hit))) throw new CuaError("refused", "programs and scripts are not run by voice: " + Path.GetFileName(hit));
            if (r.Dry) return r.DryResult(D("path", hit));
            Shell(hit); return D("path", hit);
        }
    }
}
