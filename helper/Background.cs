// Works in a window that is not in front: reads it with UI Automation, pictures it with PrintWindow, acts through UI Automation
// patterns and window messages. The user's mouse, keyboard focus and front window stay as they are.
// A small second cursor shows where the action happens. Used by the harness (../harness/desktop.py).
using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Automation;
using System.Windows.Forms;

static class NativeBg
{
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X, Y; }
    [StructLayout(LayoutKind.Sequential)] public struct GUI { public int size, flags; public IntPtr active, focus, capture, menu, move, caret; public Native.RECT r; }
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr SendMessageTimeout(IntPtr h, uint m, IntPtr w, IntPtr l, uint flags, uint ms, out IntPtr res);
    [DllImport("user32.dll")] public static extern bool IsHungAppWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr h, ref POINT p);
    [DllImport("user32.dll")] public static extern IntPtr ChildWindowFromPointEx(IntPtr h, POINT p, uint flags);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
    [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint f);
    [DllImport("user32.dll")] public static extern bool GetGUIThreadInfo(uint t, ref GUI g);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool on);
    [DllImport("user32.dll")] public static extern bool SetKeyboardState(byte[] s);
    [DllImport("user32.dll")] public static extern bool GetKeyboardState(byte[] s);
    [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint c, uint t);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int t, uint flags);
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsZoomed(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr h, int c);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, string cls, string title);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern int GetSystemMetrics(int i);
    // A simulated pen: real pointer input for apps that ignore window messages, apart from the user's mouse.
    [StructLayout(LayoutKind.Sequential)] public struct PENINFO
    {
        public uint type, id, frame, flags; public IntPtr source, target; public POINT px, himetric, pxRaw, himetricRaw; public uint time, history; public int data; public uint keys; public ulong perf; public uint button, padding;
        public uint penFlags, penMask, pressure, rotation; public int tiltX, tiltY;
    }
    [StructLayout(LayoutKind.Explicit, Size = 152)] public struct POINTERINFO { [FieldOffset(0)] public uint type; [FieldOffset(8)] public PENINFO pen; }
    [DllImport("user32.dll", SetLastError = true)] public static extern IntPtr CreateSyntheticPointerDevice(uint type, uint max, uint feedback);
    [DllImport("user32.dll", SetLastError = true)] public static extern bool InjectSyntheticPointerInput(IntPtr dev, [In] ref POINTERINFO p, uint n);
    [DllImport("user32.dll", SetLastError = true)] public static extern bool LockSetForegroundWindow(uint code);
    [DllImport("user32.dll")] public static extern int SetWindowLong(IntPtr h, int i, int v);
    public delegate void WinEvent(IntPtr hook, uint ev, IntPtr h, int obj, int child, uint thread, uint time);
    [DllImport("user32.dll")] public static extern IntPtr SetWinEventHook(uint min, uint max, IntPtr mod, WinEvent f, uint pid, uint thread, uint flags);
}

static partial class Program
{
    static class Bg
    {
        static readonly Dictionary<IntPtr, AutomationElement> lastUsed = new Dictionary<IntPtr, AutomationElement>();
        static readonly Dictionary<IntPtr, IntPtr> keyTarget = new Dictionary<IntPtr, IntPtr>();   // top window -> child that was clicked last

        static IntPtr Win(Req r)
        {
            var h = new IntPtr((long)r.ReqNum("window"));
            if (!NativeBg.IsWindow(h) || !Native.IsWindowVisible(h)) throw new CuaError("window_gone", "the window was closed; open the app again");
            return h;
        }
        static uint ThreadOf(IntPtr h) { uint p; return Native.GetWindowThreadProcessId(h, out p); }

        // ─── keeping out of sight ───
        // Windows the agent opened: ordinary windows, always behind the user's. Never hidden.
        static readonly HashSet<IntPtr> parked = new HashSet<IntPtr>();
        static readonly HashSet<int> pids = new HashSet<int>();        // apps being worked on
        static NativeBg.WinEvent eventRef; static IntPtr userFront; static long actedAt = -60000; static volatile Func<IntPtr, bool> launching;
        const int GRACE_MS = 1200;

        /** Reacts at once when a window appears or comes to the front. */
        public static void Watch()
        {
            AppDomain.CurrentDomain.ProcessExit += (s, e) => { if (calmed != IntPtr.Zero) Calm(calmed, false); if (pinned != IntPtr.Zero) Pin(pinned, false); };
            var ready = new ManualResetEvent(false);
            var t = new Thread(() =>
            {
                eventRef = OnEvent; userFront = Native.GetForegroundWindow();
                NativeBg.SetWinEventHook(3, 3, IntPtr.Zero, eventRef, 0, 0, 2);               // front window changed
                NativeBg.SetWinEventHook(0x8000, 0x8002, IntPtr.Zero, eventRef, 0, 0, 2);     // window created, shown
                NativeBg.SetWinEventHook(0x16, 0x16, IntPtr.Zero, eventRef, 0, 0, 2);         // window minimised
                NativeBg.SetWinEventHook(0x8018, 0x8018, IntPtr.Zero, eventRef, 0, 0, 2);     // window uncloaked
                ready.Set(); Native.MSG m; while (Native.GetMessage(out m, IntPtr.Zero, 0, 0) > 0) { }
            }) { IsBackground = true, Name = "windows", Priority = ThreadPriority.Highest };
            t.Start(); ready.WaitOne(2000);
        }
        static bool UserActive(int ms) { return Clock.ElapsedMilliseconds - Interlocked.Read(ref userAt) < ms; }
        /** Did the user just ask for this window: a click on it or on the taskbar, Alt+Tab, the Windows key? Moving the mouse or typing does not count. */
        static bool UserWants(IntPtr h)
        {
            if (Clock.ElapsedMilliseconds - Interlocked.Read(ref wantAt) > 1000) return false;
            if (wantKey) return true;
            var at = wantWindow; var c = Class(at);              // what was clicked then: by now another window can lie there
            return at == h || Pid(at) == Pid(h) || c.Contains("TrayWnd") || c.Contains("TaskList") || c.StartsWith("Xaml") || c.Contains("MultitaskingView") || c.StartsWith("Windows.UI.Core");
        }
        public static IntPtr At(int x, int y) { return NativeBg.GetAncestor(NativeBg.WindowFromPoint(new NativeBg.POINT { X = x, Y = y }), 2); }
        public static bool InShell() { var c = Class(Native.GetForegroundWindow()); return c.StartsWith("Windows.UI.Core") || c.StartsWith("Xaml") || c.Contains("TrayWnd"); }
        static bool Inner(IntPtr h) { var c = Class(h); return c.StartsWith("InputSite") || c.StartsWith("Microsoft.UI.Content"); }
        static string Class(IntPtr h) { var s = new StringBuilder(200); NativeBg.GetClassName(h, s, 200); return s.ToString(); }
        /** Menus, fly-outs and tool tips: part of the app's window, not a window to move on to. They close by themselves. */
        static bool Light(IntPtr h) { var c = Class(h); return c.Contains("Popup") || c == "#32768" || c.StartsWith("tooltips") || h != calmed && (Native.GetWindowLong(h, -20) & 0x08000000) != 0; }
        public static List<IntPtr> Popups(IntPtr top)
        {
            var found = new List<IntPtr>(); int pid = Pid(top);
            Native.EnumWindows((h, l) =>
            {
                int cloaked; if (h == top || Pid(h) != pid || !Native.IsWindowVisible(h) || !Light(h)) return true;
                Native.DwmGetInt(h, 14, out cloaked, 4); var f = Frame(h);
                if (cloaked == 0 && f.Width > 20 && f.Height > 12 && NativeBg.GetAncestor(h, 3) == NativeBg.GetAncestor(top, 3)) found.Add(h);
                return true;
            }, IntPtr.Zero);
            return found;
        }
        static readonly bool Trace = Environment.GetEnvironmentVariable("CUA_TEST") == "1";
        static bool Acting() { return Clock.ElapsedMilliseconds - Interlocked.Read(ref actedAt) < GRACE_MS; }
        static void OnEvent(IntPtr hook, uint ev, IntPtr h, int obj, int child, uint thread, uint time)
        {
            if (h == IntPtr.Zero || obj != 0 || child != 0) return;
            try
            {
                if (ev == 0x16) { bool mine; lock (parked) mine = pids.Contains(Pid(h)); if (mine) Interlocked.Exchange(ref wantAt, -60000); return; }   // put away: the click was not a wish to see it
                if (ev != 3)
                {
                    if (ev == 0x8001 || NativeBg.GetAncestor(h, 2) != h) return;
                    var look = launching; bool ours = look != null && look(h);
                    if (!ours) { var owner = Native.GetWindow(h, 4); lock (parked) ours = parked.Contains(owner) || Acting() && !UserWants(h) && parked.Any(k => Pid(k) == Pid(h)) && Title(h) != ""; }
                    if (ours && Light(h)) return;
                    if (launching != null && ours) Park(h);
                    if (starting == h && !Cloaked(h)) { starting = IntPtr.Zero; GiveBack(h); }
                    else if (ours) { var own = NativeBg.GetAncestor(h, 3); if (own != h && !UserWants(own) && Native.GetForegroundWindow() != own) Put(h, Above(own), 0x4000); }   // a message box of the app: stays where the app is
                    return;
                }
                if (NativeBg.GetAncestor(h, 2) != h || Inner(h) || Light(h))            // a part of an app took the focus: what counts is its main window
                {
                    var main = Native.GetForegroundWindow(); if (main == IntPtr.Zero || Pid(main) != Pid(h) || Light(main)) main = NativeBg.GetAncestor(h, 3);
                    if (main == IntPtr.Zero || Inner(main)) { int p = Pid(h); main = Windows().FirstOrDefault(x => Pid(x) == p); }
                    if (main == IntPtr.Zero) return; h = main;
                }
                bool agent; lock (parked) agent = (parked.Contains(h) || pids.Contains(Pid(h)) && Acting()) && !UserWants(h);
                var look2 = launching; if (!agent && look2 != null && look2(h) && !UserWants(h)) { agent = true; Park(h); }
                if (Trace) Log("front " + h + " " + Class(h) + " agent=" + agent + " wants=" + UserWants(h) + " launching=" + (look2 != null) + " match=" + (look2 != null && look2(h)) + " user=" + userFront);
                if (!agent)
                {
                    userFront = h; bool other; lock (parked) other = !pids.Contains(Pid(h)); var c = Class(h);
                    if (other && Native.IsWindowVisible(h) && !c.Contains("Tray") && !c.StartsWith("Xaml") && !c.Contains("Multitasking") && !c.StartsWith("Windows.UI.Core")) Interlocked.Exchange(ref wantAt, -60000);   // the user has arrived somewhere else
                    return;
                }
                if (launching != null && Cloaked(h)) { starting = h; return; }          // the front goes back as soon as it is shown, see below
                if (userFront != IntPtr.Zero && Native.IsWindowVisible(userFront) && userFront != h) GiveBack(h);
            }
            catch (Exception e) { Log("window event: " + e.Message); }
        }
        static void GiveBack(IntPtr from)
        {
            if (userFront == IntPtr.Zero || !Native.IsWindowVisible(userFront) || userFront == from) return;
            ThreadPool.QueueUserWorkItem(x => { try { Regain(from); } catch (Exception e) { Log("regain: " + e.Message); } }); Activate(userFront);
        }
        // One attempt can fail while the app is still busy activating itself.
        static void Regain(IntPtr from)
        {
            long t0 = Clock.ElapsedMilliseconds; int calm = 0;
            for (int i = 0; i < 100; i++)                                // a starting app can take the front several times in its first second
            {
                Thread.Sleep(i < 25 ? 10 : 25); var now = Native.GetForegroundWindow(); var user = userFront;
                if (UserWants(from) || !Native.IsWindowVisible(user)) return;
                if (now == user) { if (++calm > 12) return; continue; }
                calm = 0;
                if (now != from && now != IntPtr.Zero && !pids.Contains(Pid(now))) return;      // the user went on to another window
                Hand(user, now);
                if (Trace) Log("hand back " + (Clock.ElapsedMilliseconds - t0) + " ms: " + (Native.GetForegroundWindow() == user));
            }
            Log("could not give the front back");
        }
        /** The window the user is in now. Just after they minimise the app, Windows needs a moment to choose the next one. */
        static IntPtr Elsewhere(IntPtr app)
        {
            for (int i = 0; i < 30; i++)
            {
                var now = Native.GetForegroundWindow();
                if (now != IntPtr.Zero && Pid(now) != Pid(app)) return now;
                Thread.Sleep(10);
            }
            var next = Windows().FirstOrDefault(w => Pid(w) != Pid(app) && !Native.IsIconic(w)); if (next != IntPtr.Zero) userFront = next;
            return next;
        }
        static void Keep(IntPtr user, IntPtr app)
        {
            var now = Native.GetForegroundWindow();
            if (user != IntPtr.Zero && now != user && Pid(user) != Pid(app) && (now == IntPtr.Zero || Pid(now) == Pid(app)) && !UserWants(app) && Native.IsWindowVisible(user) && !Native.IsIconic(user)) Hand(user, now);
        }
        // Windows may refuse a plain request while an app is starting. Sharing the input state of the window in front for a moment gets it through.
        static void Hand(IntPtr user, IntPtr now)
        {
            Activate(user); if (Native.GetForegroundWindow() == user) return;
            uint mine = NativeBg.GetCurrentThreadId(), other = now == IntPtr.Zero ? 0 : ThreadOf(now);
            bool joined = other != 0 && other != mine && NativeBg.AttachThreadInput(mine, other, true);
            try { Native.SetForegroundWindow(user); } finally { if (joined) NativeBg.AttachThreadInput(mine, other, false); }
        }
        static void AddPids(IntPtr h)
        {
            pids.Add(Pid(h));
            var core = NativeBg.FindWindowEx(h, IntPtr.Zero, "Windows.UI.Core.CoreWindow", null); if (core != IntPtr.Zero) pids.Add(Pid(core)); // the app inside a frame window
        }

        // Keys the user presses in the instant the agent's app holds the focus are kept from it and typed into the user's window.
        static readonly Queue<Native.KBDLL> held = new Queue<Native.KBDLL>(); static readonly AutoResetEvent more = new AutoResetEvent(false); static int pending; static Thread typist;
        public static bool Divert(Native.KBDLL k)
        {
            if (userFront == IntPtr.Zero || pending == 0 && !Acting() && launching == null) return false;
            if (pending == 0)
            {
                var g = new NativeBg.GUI { size = Marshal.SizeOf(typeof(NativeBg.GUI)) }; NativeBg.GetGUIThreadInfo(0, ref g);
                int a = Pid(Native.GetForegroundWindow()), b = g.focus == IntPtr.Zero ? 0 : Pid(g.focus);
                if (!pids.Contains(a) && !pids.Contains(b) || pids.Contains(Pid(userFront))) return false;
            }
            Interlocked.Increment(ref pending); lock (held) held.Enqueue(k);
            if (typist == null) { typist = new Thread(Deliver) { IsBackground = true, Priority = ThreadPriority.Highest }; typist.Start(); }
            more.Set(); return true;
        }
        static void Deliver()
        {
            while (true)
            {
                more.WaitOne();
                while (true)
                {
                    for (int i = 0; i < 300 && starting != IntPtr.Zero; i++) Thread.Sleep(5);      // the keys wait until the app has appeared
                    Native.KBDLL k; lock (held) { if (held.Count == 0) break; k = held.Dequeue(); }
                    try { for (int i = 0; i < 60 && Native.GetForegroundWindow() != userFront; i++) { if (i % 6 == 0) Activate(userFront); Thread.Sleep(5); } } catch (Exception e) { Log("deliver: " + e.Message); }
                    uint fl = ((k.flags & 1) != 0 ? 1u : 0) | ((k.flags & 0x80) != 0 ? 2u : 0);
                    try { Input.Raw(new Native.INPUT { type = 1, u = new Native.UNION { ki = new Native.KEYBDINPUT { vk = (ushort)k.vk, scan = (ushort)k.scan, flags = fl } } }); } catch (CuaError) { }
                    Interlocked.Decrement(ref pending); Interlocked.Increment(ref diverted);
                }
            }
        }
        static int diverted; public static int Diverted { get { return diverted; } }

        /** Catches a window of a starting app before it can cover anything. Ready() then shows it behind the user's windows. */
        public static void Park(IntPtr h)
        {
            lock (parked) { parked.Add(h); AddPids(h); }
            // Never wait for the app here: it may be busy starting, and this runs on the thread that must react at once.
            if (!Native.IsIconic(h) && !Cloaked(h)) NativeBg.ShowWindowAsync(h, 7); // SW_SHOWMINNOACTIVE
        }
        /** Windows has the window but does not show it yet. Apps from the Store are like that until they have had the front once: without it they never appear. */
        static bool Cloaked(IntPtr h) { int c; Native.DwmGetInt(h, 14, out c, 4); return c != 0; }
        static IntPtr starting;                        // such a window that has the front now
        /** Windows shows nothing of a minimised app, not even to us. While working in it, it is an ordinary window behind all others. */
        public static object Ready(Req r)
        {
            var h = Win(r); if (r.Dry || !Native.IsIconic(h)) return D("changed", false);
            lock (parked) AddPids(h);
            Interlocked.Exchange(ref actedAt, Clock.ElapsedMilliseconds);
            var user = Elsewhere(h);
            Covered(user, () =>
            {
                Native.ShowWindow(h, 4); Back(h);
                for (int i = 0; i < 70; i++) { Thread.Sleep(5); Keep(user, h); }     // Windows does not always report that the app took the front here
                if (!UserWants(h)) Back(h);
            });
            return D("changed", true);
        }
        /** Work is over. The windows stay where they are, behind the user's. */
        public static object Rest() { lock (parked) { raised.Clear(); parked.Clear(); pids.Clear(); } return D("released", true); }
        static readonly HashSet<IntPtr> raised = new HashSet<IntPtr>();
        /** From now on the app may come up for the moment of a stroke, without the focus. Only after the user agreed. */
        public static object Raise(Req r)
        {
            var h = Win(r); if (r.Dry) return r.DryResult(null); lock (parked) raised.Add(h);
            return D("raised", true);
        }
        // Keeps the user's window on top for a moment, so that an app that pushes itself forward cannot be seen doing it.
        static void Covered(IntPtr user, Action act)
        {
            EndGuard(); Own.Gap(); bool pin = Pinnable(user); if (pin) Pin(user, true);
            try { act(); } finally { if (pin) Pin(user, false); }
        }

        static IntPtr calmed;
        /** While this is on, the pen does not activate the app. Else it would jump in front and the user's title bar would turn grey, a flicker at every stroke. */
        static bool Calm(IntPtr h, bool on)
        {
            int style = Native.GetWindowLong(h, -20); if (on && (style & 0x08000000) != 0) return false;
            calmed = on ? h : IntPtr.Zero; NativeBg.SetWindowLong(h, -20, on ? style | 0x08000000 : style & ~0x08000000); return true;
        }

        static Thread guard; static readonly ManualResetEvent guardEnds = new ManualResetEvent(false);
        /** The next action protects the user's window itself, so the watch of the last one ends. Called on the thread that takes the requests. */
        public static void EndGuard()
        {
            if (guard == null) return;
            guardEnds.Set(); guard.Join(); guard = null; guardEnds.Reset();
        }
        static IntPtr pinned;
        static void Pin(IntPtr user, bool on) { pinned = on ? user : IntPtr.Zero; NativeBg.SetWindowPos(user, new IntPtr(on ? -1 : -2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x4000); }
        static bool Pinnable(IntPtr user) { return user != IntPtr.Zero && Native.IsWindowVisible(user) && (Native.GetWindowLong(user, -20) & 8) == 0 && !pids.Contains(Pid(user)); }

        /** Runs an action and gives the front back to the user if the app grabbed it. The watch for that goes on after the action, while the agent already looks at the result. */
        static void KeepFront(IntPtr target, Action act, int watchMs, bool pin = true)
        {
            var user = Native.GetForegroundWindow(); int pid = Pid(target);
            if (user == IntPtr.Zero || Pid(user) == pid) { act(); return; }   // the user is in this app: nothing to protect
            Own.Gap(); lock (parked) AddPids(target);
            var root = NativeBg.GetAncestor(target, 3); var place = Above(root);
            Interlocked.Exchange(ref actedAt, Clock.ElapsedMilliseconds);
            pin = pin && Pinnable(user); if (pin) Pin(user, true);               // a pen needs to reach the window: no pin then
            bool locked = NativeBg.LockSetForegroundWindow(1);
            try { act(); } catch { if (pin) Pin(user, false); throw; } finally { if (locked) NativeBg.LockSetForegroundWindow(2); }
            Interlocked.Exchange(ref actedAt, Clock.ElapsedMilliseconds);
            guard = new Thread(() =>
            {
                try
                {
                for (int t = 0; t < watchMs && !guardEnds.WaitOne(25); t += 25)   // the event handler is quicker; this is the safety net
                {
                    var now = Native.GetForegroundWindow();
                    if (now != user && now != IntPtr.Zero && pids.Contains(Pid(now)) && !UserWants(now) && Native.IsWindowVisible(user)) { Put(root, place); Activate(user); }
                }
                if (!UserWants(root) && Native.GetForegroundWindow() != root && Above(root) != place) Put(root, place);
                }
                catch (Exception e) { Log("guard: " + e.Message); }
                finally { if (pin) Pin(user, false); }
            }) { IsBackground = true, Name = "guard" };
            guard.Start();
        }
        // The place among the other windows. What the user put in view stays in view; an app that pushes itself forward goes back to where it was.
        static IntPtr Above(IntPtr h) { var p = h; for (int i = 0; i < 500; i++) { p = Native.GetWindow(p, 3); if (p == IntPtr.Zero || Native.IsWindowVisible(p) && Pid(p) != Pid(h) && Class(p) != "tooltips_class32") return p; } return IntPtr.Zero; }
        static void Put(IntPtr h, IntPtr above, uint more = 0)
        {
            if (above != IntPtr.Zero && !NativeBg.IsWindow(above)) return;
            if (above != IntPtr.Zero && (Native.GetWindowLong(above, -20) & 8) != 0) above = IntPtr.Zero;      // below an always-on-top window: the top of the ordinary ones
            NativeBg.SetWindowPos(h, above, 0, 0, 0, 0, 0x0013 | more);
        }
        // Under the user's windows, without activating anything.
        static void Back(IntPtr h) { NativeBg.SetWindowPos(h, new IntPtr(1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010); }

        static object Info(IntPtr h) { int pid = HostPid(Pid(h)); return D("window", h.ToInt64(), "title", Title(h), "pid", pid, "app", ExePath(pid).EndsWith("\\ApplicationFrameHost.exe", StringComparison.OrdinalIgnoreCase) ? Title(h) : Apps.NameForExe(ExePath(pid)), "exe", Path.GetFileName(ExePath(pid)), "front", Native.GetForegroundWindow() == h, "minimized", Native.IsIconic(h)); }

        static List<IntPtr> Windows()
        {
            var found = new List<IntPtr>();
            Native.EnumWindows((h, l) =>
            {
                int cloaked; Native.DwmGetInt(h, 14, out cloaked, 4);
                if (!Native.IsWindowVisible(h) || cloaked != 0 || Title(h) == "" || Title(h) == "Program Manager" || Light(h)) return true;
                var f = Frame(h); if (!Native.IsIconic(h) && (f.Width < 60 || f.Height < 40)) return true;
                found.Add(h); return true;
            }, IntPtr.Zero);
            return found;
        }
        public static object List() { return Windows().Select(Info).ToList(); }

        /** The window to look at now: a message box of the app wins over the app window. */
        public static object Active(Req r)
        {
            var h = new IntPtr((long)r.ReqNum("window")); int pid = (int)r.Num("pid", 0);
            if (NativeBg.IsWindow(h) && Native.IsWindowVisible(h))
            {
                var top = NativeBg.GetAncestor(h, 3); // GA_ROOTOWNER: back from a message box that is still open to its owner, then to the newest one
                if (top != IntPtr.Zero && Light(h)) h = top;
                var pop = Native.GetWindow(top == IntPtr.Zero ? h : top, 6);
                if (pop != IntPtr.Zero && !Light(pop) && pop != h && Native.IsWindowVisible(pop) && Title(pop) != "") return Info(pop);
                return Info(h);
            }
            var next = Windows().FirstOrDefault(w => pid != 0 && HostPid(Pid(w)) == pid);
            if (next == IntPtr.Zero) throw new CuaError("window_gone", "the window was closed; open the app again");
            return Info(next);
        }

        public static object Open(Req r)
        {
            var user = Native.GetForegroundWindow(); int userPid = Pid(user);
            var before = new HashSet<IntPtr>(Windows());
            string name; var h = Apps.Existing(r.ReqStr("name").Trim(), out name);
            if (r.Dry) return r.DryResult(D("name", name, "running", h != IntPtr.Zero));
            if (h == IntPtr.Zero)
            {
                var mine = Apps.Matcher(r.ReqStr("name").Trim());
                launching = w => !before.Contains(w) && Pid(w) != userPid && mine(w);
                try {
                Apps.Launch(r.ReqStr("name").Trim());
                for (int i = 0; i < 160 && h == IntPtr.Zero; i++)
                {
                    Pause(50);
                    string n; var now = Apps.Existing(r.ReqStr("name").Trim(), out n);
                    h = now != IntPtr.Zero ? now : Windows().FirstOrDefault(w => !before.Contains(w) && Pid(w) != userPid);
                }
                if (h == IntPtr.Zero) throw new CuaError("app_not_opened", name + " did not show a window");
                for (int i = 0; i < 40; i++)                              // new apps take the front for a moment
                {
                    Thread.Sleep(25);
                    if (Native.GetForegroundWindow() == user || user == IntPtr.Zero || !Native.IsWindowVisible(user)) continue;
                    if (Pid(Native.GetForegroundWindow()) == Pid(h) && !UserWants(h)) { Back(h); Activate(user); }
                }
                Park(h);
                } finally { launching = null; var late = starting; starting = IntPtr.Zero; if (late != IntPtr.Zero) GiveBack(late); }
            }
            else if (Native.IsIconic(h)) { Native.ShowWindow(h, 4); Back(h); for (int i = 0; i < 60; i++) { Thread.Sleep(5); Keep(user, h); } }
            return Info(h);
        }

        /** Everything the agent sees of an app: which window, its controls and its picture, all of one moment. A minimised window has nothing to see yet. */
        public static object Look(Req r)
        {
            var w = (Dictionary<string, object>)Active(r); if ((bool)w["minimized"]) return D("window", w);
            r.A["window"] = w["window"]; var h = Win(r); w["hung"] = NativeBg.IsHungAppWindow(h);
            var picture = Start(r); var seen = Ui.Observe(r); object shot = null;
            try { shot = picture(); } catch (CuaError) { w["hung"] = NativeBg.IsHungAppWindow(h); }      // not every window can be pictured
            return D("window", w, "seen", seen, "shot", shot);
        }
        public static object Shot(Req r) { return Start(r)(); }
        /** Takes the picture on a thread of its own: an app draws it itself, and one that hangs would never come back. */
        static Func<object> Start(Req r)
        {
            object shot = null; Exception wrong = null;
            if (NativeBg.IsHungAppWindow(Win(r))) return () => { throw new CuaError("not_responding", "the app does not respond at the moment"); };
            var t = new Thread(() => { try { shot = Picture(r); } catch (Exception e) { wrong = e; } }) { IsBackground = true, Name = "picture" }; t.Start();
            return () =>
            {
                if (!t.Join(2000)) throw new CuaError("not_responding", "the app does not respond at the moment");
                if (wrong != null) throw wrong;
                return shot;
            };
        }

        static object Picture(Req r)
        {
            var h = Win(r);
            if (Native.IsIconic(h)) Ready(r);
            Native.RECT o; Native.GetWindowRect(h, out o); var f = Frame(h);
            int w = o.R - o.L, t = o.B - o.T; if (w < 20 || t < 20) throw new CuaError("capture_failed", "the window is too small");
            using (var full = new Bitmap(w, t, PixelFormat.Format24bppRgb))
            {
                using (var g = Graphics.FromImage(full))
                {
                    var dc = g.GetHdc(); bool ok = Native.PrintWindow(h, dc, 2); g.ReleaseHdc(dc);
                    if (!ok) throw new CuaError("capture_failed", "this window cannot be pictured in the background");
                    // Content that lives in a separate window laid over the app (WebView2) is drawn on top.
                    foreach (var v in Enumerable.Reverse(WebViews(h, HostPid(Pid(h)), f)).Concat(Enumerable.Reverse(Popups(h))))
                    {
                        Native.RECT a; Native.GetWindowRect(v, out a); if (a.R - a.L < 20 || a.B - a.T < 20) continue;
                        using (var part = new Bitmap(a.R - a.L, a.B - a.T, PixelFormat.Format24bppRgb))
                        {
                            using (var pg = Graphics.FromImage(part)) { var pdc = pg.GetHdc(); ok = Native.PrintWindow(v, pdc, 2); pg.ReleaseHdc(pdc); }
                            if (ok) g.DrawImage(part, a.L - o.L, a.T - o.T);
                        }
                    }
                }
                var crop = Rectangle.Intersect(new Rectangle(f.X - o.L, f.Y - o.T, f.Width, f.Height), new Rectangle(0, 0, w, t));
                int sw = Math.Min(r.Int("max_width", 1120, 100, 2560), crop.Width), sh = Math.Max(1, crop.Height * sw / crop.Width);
                using (var small = new Bitmap(sw, sh, PixelFormat.Format24bppRgb))
                {
                    using (var g = Graphics.FromImage(small)) { g.InterpolationMode = InterpolationMode.HighQualityBilinear; g.DrawImage(full, new Rectangle(0, 0, sw, sh), crop, GraphicsUnit.Pixel); }
                    using (var ps = new EncoderParameters(1)) using (var ms = new MemoryStream())
                    {
                        ps.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, (long)(100 * r.Num("quality", 0.7)));
                        small.Save(ms, ImageCodecInfo.GetImageEncoders().First(x => x.MimeType == "image/jpeg"), ps);
                        return D("image_base64", Convert.ToBase64String(ms.ToArray()), "image_width", sw, "image_height", sh, "screen_frame", Arr(new Rectangle(o.L + crop.X, o.T + crop.Y, crop.Width, crop.Height)));
                    }
                }
            }
        }

        // UI Automation calls can block while the app shows a message box. Do not wait for them.
        static bool Quick(Action a)
        {
            Exception err = null;
            var t = new Thread(() => { try { a(); } catch (Exception e) { err = e; } }) { IsBackground = true };
            t.SetApartmentState(ApartmentState.MTA); t.Start();
            if (!t.Join(1500)) return true;
            if (err is ElementNotAvailableException) throw new CuaError("element_not_found", "element is gone");
            return err == null;
        }
        static T Pat<T>(AutomationElement e, AutomationPattern p) where T : BasePattern { object o; try { return e.TryGetCurrentPattern(p, out o) ? (T)o : null; } catch (Exception) { return null; } }

        static IntPtr ChildAt(IntPtr top, int x, int y)
        {
            foreach (var v in WebViews(top, HostPid(Pid(top)), Frame(top))) if (Frame(v).Contains(x, y)) { top = v; break; }
            var h = top;
            for (int i = 0; i < 20; i++)
            {
                var p = new NativeBg.POINT { X = x, Y = y }; NativeBg.ScreenToClient(h, ref p);
                var c = NativeBg.ChildWindowFromPointEx(h, p, 1 | 4);    // skip hidden and transparent ones
                if (c == IntPtr.Zero || c == h) break;
                h = c;
            }
            return h;
        }
        static IntPtr Pack(int x, int y) { return new IntPtr((y << 16) | (x & 0xFFFF)); }

        // ─── pen ───
        static IntPtr pen;
        static bool Modern(IntPtr top, int x, int y) { var c = Class(ChildAt(top, x, y)); return c.StartsWith("Microsoft.UI.") || c.StartsWith("Windows.UI.") || c.StartsWith("InputSite") || c == "ApplicationFrameWindow"; }
        static bool Reaches(IntPtr top, NativeBg.POINT p) { var at = NativeBg.GetAncestor(NativeBg.WindowFromPoint(p), 2); return at == top || at != IntPtr.Zero && Popups(top).Contains(at); }
        static bool PenAt(NativeBg.POINT p, uint flags, uint pressure, bool right)
        {
            var i = new NativeBg.POINTERINFO { type = 3 }; i.pen.type = 3; i.pen.flags = flags; i.pen.penMask = 1; i.pen.pressure = pressure; i.pen.penFlags = right ? 1u : 0;
            i.pen.px = new NativeBg.POINT { X = p.X - NativeBg.GetSystemMetrics(76), Y = p.Y - NativeBg.GetSystemMetrics(77) };   // counted from the corner of all screens together
            return NativeBg.InjectSyntheticPointerInput(pen, ref i, 1);
        }
        /** Every point is checked right before it is used, so nothing can land in another window. */
        static void PenPath(IntPtr top, List<NativeBg.POINT> path, bool right, int count = 1)
        {
            if (pen == IntPtr.Zero) pen = NativeBg.CreateSyntheticPointerDevice(3, 1, 3);
            if (pen == IntPtr.Zero) throw new CuaError("pen_unavailable", "Windows did not allow a simulated pen");
            var covered = new CuaError("covered", "another window lies over this spot, and this app only takes such input while it is visible");
            if (Native.IsIconic(top)) throw new CuaError("minimized", "the window was minimised");
            var last = path[0]; bool down = false, up = false, calm = Native.GetForegroundWindow() != top && Calm(top, true); var place = IntPtr.Zero;
            try
            {
                if (path.Any(p => !Reaches(top, p)))
                {
                    lock (parked) up = raised.Contains(top); if (!up) throw covered;
                    place = Above(top); for (int i = 0; i < 20 && path.Any(p => !Reaches(top, p)); i++)
                    {
                        // While a fly-out of the app is open or just closed, Windows can ignore this call without an error unless the fly-out is left out of it (0x200)
                        if (i > 1) NativeBg.SetWindowPos(top, new IntPtr(-2), 0, 0, 0, 0, 0x0213);
                        NativeBg.SetWindowPos(top, new IntPtr(-1), 0, 0, 0, 0, 0x0213);
                        if (Trace) Log("raise try " + i + " top ex " + Native.GetWindowLong(top, -20).ToString("X"));
                        Thread.Sleep(25);
                    }
                    if (Native.IsIconic(top)) throw new CuaError("minimized", "the window was minimised");
                    if (path.Any(p => !Reaches(top, p)))
                    {
                        if (Trace) { var p = path.First(q => !Reaches(top, q)); var w = NativeBg.GetAncestor(NativeBg.WindowFromPoint(p), 2); Log("still covered at " + p.X + "," + p.Y + " by " + w + " " + Class(w) + " '" + Title(w) + "' app " + Frame(top) + " top ex " + Native.GetWindowLong(top, -20).ToString("X") + " cover ex " + Native.GetWindowLong(w, -20).ToString("X") + " front " + Native.GetForegroundWindow() + " visible " + Native.IsWindowVisible(top)); }
                        throw covered;
                    }
                }
                for (int n = 1; n < count; n++) { if (!Reaches(top, last)) throw covered; PenAt(last, 0x20002, 0, right); Thread.Sleep(25); down = PenAt(last, 0x10016, 512, right); Thread.Sleep(45); PenAt(last, 0x40002, 0, right); down = false; Thread.Sleep(10); PenAt(last, 0x20000, 0, right); Thread.Sleep(60); }   // all clicks of a double click while the window is up once
                PenAt(last, 0x20002, 0, right); Thread.Sleep(25);
                if (!Reaches(top, last)) throw covered;
                down = PenAt(last, 0x10016, 512, right); if (!down) throw new CuaError("pen_unavailable", "Windows refused the simulated pen"); Thread.Sleep(25);
                foreach (var p in path.Skip(1)) { CheckHalt(); if (!Reaches(top, p)) throw covered; PenAt(p, 0x20016, 512, right); last = p; Thread.Sleep(6); }
                Thread.Sleep(20);
            }
            finally { if (down) PenAt(last, 0x40002, 0, right); Thread.Sleep(10); if (down) PenAt(last, 0x20000, 0, right); if (up) { NativeBg.SetWindowPos(top, new IntPtr(-2), 0, 0, 0, 0, 0x0013); if (!UserWants(top)) Put(top, place); } if (calm) { Thread.Sleep(30); Calm(top, false); } }
        }
        static List<NativeBg.POINT> Smooth(List<NativeBg.POINT> p)
        {
            var o = new List<NativeBg.POINT> { p[0] };
            for (int i = 1; i < p.Count; i++)
            {
                double dx = p[i].X - p[i - 1].X, dy = p[i].Y - p[i - 1].Y; int n = Math.Max(1, Math.Min(60, (int)(Math.Sqrt(dx * dx + dy * dy) / 10)));
                for (int k = 1; k <= n; k++) o.Add(new NativeBg.POINT { X = (int)(p[i - 1].X + dx * k / n), Y = (int)(p[i - 1].Y + dy * k / n) });
            }
            return o;
        }
        /** Presses at the first point, moves through the others and lets go. */
        public static object Drag(Req r)
        {
            var h = Win(r); var path = new List<NativeBg.POINT>();
            foreach (var p in (System.Collections.IEnumerable)r.A["points"]) { var xy = ((System.Collections.IEnumerable)p).Cast<object>().Select(Convert.ToDouble).ToArray(); path.Add(new NativeBg.POINT { X = (int)xy[0], Y = (int)xy[1] }); }
            if (path.Count < 2) throw new CuaError("bad_args", "a drag needs at least two points");
            if (r.Dry) return r.DryResult(D("points", path.Count));
            path = Smooth(path); var a = path[0]; bool modern = Modern(h, a.X, a.Y);
            KeepFront(h, () =>
            {
                if (modern) { PenPath(h, path, false); return; }
                var c = ChildAt(h, a.X, a.Y); keyTarget[h] = c;
                Func<NativeBg.POINT, IntPtr> at = p => { NativeBg.ScreenToClient(c, ref p); return Pack(p.X, p.Y); };
                NativeBg.PostMessage(c, 0x200, IntPtr.Zero, at(a)); Thread.Sleep(20); NativeBg.PostMessage(c, 0x201, new IntPtr(1), at(a)); Thread.Sleep(25);
                foreach (var p in path.Skip(1)) { CheckHalt(); NativeBg.PostMessage(c, 0x200, new IntPtr(1), at(p)); Thread.Sleep(6); }
                NativeBg.PostMessage(c, 0x202, IntPtr.Zero, at(path[path.Count - 1]));
            }, 350, !modern || path.All(p => Reaches(h, p)));     // nothing in the way: the user's window can stay on top
            Pointer.Show(h, path[path.Count - 1].X, path[path.Count - 1].Y);
            return D("method", modern ? "pen" : "message");
        }

        static void PostClick(IntPtr top, int x, int y, bool right, int count)
        {
            if (Modern(top, x, y)) { PenPath(top, new List<NativeBg.POINT> { new NativeBg.POINT { X = x, Y = y } }, right, count); return; }
            var h = ChildAt(top, x, y); keyTarget[top] = h;
            var p = new NativeBg.POINT { X = x, Y = y }; NativeBg.ScreenToClient(h, ref p); var at = Pack(p.X, p.Y);
            uint down = right ? 0x204u : 0x201u; var held = new IntPtr(right ? 2 : 1);
            NativeBg.PostMessage(h, 0x200, IntPtr.Zero, at); Thread.Sleep(20);
            for (int i = 0; i < count; i++)
            {
                NativeBg.PostMessage(h, i == 1 ? down + 2 : down, held, at); Thread.Sleep(20);
                NativeBg.PostMessage(h, down + 1, IntPtr.Zero, at); Thread.Sleep(30);
            }
        }

        public static object Click(Req r)
        {
            var h = Win(r); bool right = r.Num("right", 0) > 0, twice = r.Num("double", 0) > 0;
            if (!r.Has("element"))
            {
                int x = (int)r.ReqNum("x"), y = (int)r.ReqNum("y"); if (r.Dry) return r.DryResult(D("at", new[] { x, y }));
                Pointer.Show(h, x, y); KeepFront(h, () => PostClick(h, x, y, right, twice ? 2 : 1), 350, !Modern(h, x, y) || Reaches(h, new NativeBg.POINT { X = x, Y = y }));
                return D("method", "message");
            }
            var e = Ui.Get(r); var f = (int[])e.Key["frame"]; int cx = f[0] + f[2] / 2, cy = f[1] + f[3] / 2;
            if (r.Dry) return r.DryResult(D("element", e.Key));
            Pointer.Show(h, cx, cy); lastUsed[h] = e.Value;
            string how = "message"; var el = e.Value;
            KeepFront(h, () =>
            {
                if (!right && !twice)
                {
                    var inv = Pat<InvokePattern>(el, InvokePattern.Pattern); if (inv != null && Quick(inv.Invoke)) { how = "invoke"; return; }
                    var tog = Pat<TogglePattern>(el, TogglePattern.Pattern); if (tog != null && Quick(tog.Toggle)) { how = "toggle"; return; }
                    var sel = Pat<SelectionItemPattern>(el, SelectionItemPattern.Pattern); if (sel != null && Quick(sel.Select)) { how = "select"; return; }
                    var exp = Pat<ExpandCollapsePattern>(el, ExpandCollapsePattern.Pattern);
                    if (exp != null && Quick(() => { if (exp.Current.ExpandCollapseState == ExpandCollapseState.Expanded) exp.Collapse(); else exp.Expand(); })) { how = "expand"; return; }
                }
                PostClick(h, cx, cy, right, twice ? 2 : 1);
            }, 350);
            return D("method", how);
        }

        static string ValueOf(AutomationElement e)
        {
            var v = Pat<ValuePattern>(e, ValuePattern.Pattern); if (v != null) try { return v.Current.Value; } catch (Exception) { }
            var t = Pat<TextPattern>(e, TextPattern.Pattern); if (t != null) try { return t.DocumentRange.GetText(20000); } catch (Exception) { }
            return null;
        }

        public static object TypeInto(Req r)
        {
            var h = Win(r); var e = Ui.Get(r); var text = r.Str("text") ?? ""; bool append = r.Num("append", 0) > 0;
            if (r.Dry) return r.DryResult(D("element", e.Key, "text", text));
            var f = (int[])e.Key["frame"]; int cx = f[0] + f[2] / 2, cy = f[1] + f[3] / 2; string how = "value", old = ValueOf(e.Value) ?? "", want = append ? old + text : text;
            Pointer.Show(h, cx, cy); lastUsed[h] = e.Value;
            Func<bool> took = () => { var now = ValueOf(e.Value); return now != null && Norm(now).Contains(Norm(text)) && (append || Norm(now).Length <= Norm(text).Length + 2); };
            KeepFront(h, () =>
            {
                keyTarget[h] = ChildAt(h, cx, cy);
                var v = Pat<ValuePattern>(e.Value, ValuePattern.Pattern);
                if (v != null && !v.Current.IsReadOnly && Quick(() => v.SetValue(want))) { Thread.Sleep(80); if (took()) return; }
                how = "message"; PostClick(h, cx, cy, false, 1); Thread.Sleep(80);
                var k = KeyWindow(h);
                if (append) Send(h, new List<ushort> { 0x11, 0x23 }); else { Send(h, new List<ushort> { 0x11, 0x41 }); Thread.Sleep(40); if (text == "") Send(h, new List<ushort> { 0x2E }); }
                foreach (var ch in text.Replace("\r\n", "\n")) { CheckHalt(); NativeBg.PostMessage(k, 0x102, new IntPtr(ch == '\n' ? '\r' : ch), new IntPtr(1)); Thread.Sleep(4); }
                Thread.Sleep(120);
            }, 350);
            var got = ValueOf(e.Value);
            return D("method", how, "value", got == null ? null : got.Length > 300 ? got.Substring(0, 300) : got, "accepted", got == null ? (object)null : took());
        }
        static string Norm(string s) { return new string(s.Where(c => !char.IsWhiteSpace(c) && c != '\u200b' && c != '\ufeff').ToArray()); }

        static IntPtr KeyWindow(IntPtr h)
        {
            var g = new NativeBg.GUI { size = Marshal.SizeOf(typeof(NativeBg.GUI)) }; IntPtr k;
            if (keyTarget.TryGetValue(h, out k) && NativeBg.IsWindow(k) && ThreadOf(k) != ThreadOf(h)) return k;   // content in another process
            if (NativeBg.GetGUIThreadInfo(ThreadOf(h), ref g) && g.focus != IntPtr.Zero && NativeBg.GetAncestor(g.focus, 3) == NativeBg.GetAncestor(h, 3)) return g.focus;   // also for a menu of the app
            if (k != IntPtr.Zero && NativeBg.IsWindow(k)) return k;
            k = NativeBg.FindWindowEx(h, IntPtr.Zero, "Windows.UI.Core.CoreWindow", null); return k != IntPtr.Zero ? k : h;      // the app inside a frame window
        }
        // Modifier keys are set in the input state shared with the app's thread, so nothing is pressed on the real keyboard.
        static void Send(IntPtr top, List<ushort> codes)
        {
            var h = KeyWindow(top); uint mine = NativeBg.GetCurrentThreadId(), theirs = ThreadOf(h);
            var mods = codes.Take(codes.Count - 1).ToList(); ushort key = codes[codes.Count - 1];
            byte[] keep = new byte[256], state = new byte[256];
            bool joined = mods.Count > 0 && NativeBg.AttachThreadInput(mine, theirs, true);
            try
            {
                if (joined) { NativeBg.GetKeyboardState(keep); Array.Copy(keep, state, 256); foreach (var m in mods) state[m] = 0x80; if (mods.Contains(0x11)) state[0xA2] = 0x80; if (mods.Contains(0x10)) state[0xA0] = 0x80; NativeBg.SetKeyboardState(state); }
                bool alt = mods.Contains(0x12); uint sc = NativeBg.MapVirtualKey(key, 0); long l = 1 | ((long)sc << 16) | (Input.IsExtended(key) ? 1L << 24 : 0) | (alt ? 1L << 29 : 0);
                NativeBg.PostMessage(h, alt ? 0x104u : 0x100u, new IntPtr(key), new IntPtr(l)); Thread.Sleep(joined ? 90 : 15);
                NativeBg.PostMessage(h, alt ? 0x105u : 0x101u, new IntPtr(key), new IntPtr(unchecked((int)(l | 0xC0000000L)))); Thread.Sleep(joined ? 40 : 10);
            }
            finally { if (joined) { NativeBg.SetKeyboardState(keep); NativeBg.AttachThreadInput(mine, theirs, false); } }
        }
        public static object Keys(Req r)
        {
            var h = Win(r); var codes = Input.Parse(r.ReqStr("keys"));
            if (codes.Contains(0x5B)) throw new CuaError("bad_args", "the Windows key does not work in the background");
            if (r.Dry) return r.DryResult(D("keys", r.Str("keys")));
            KeepFront(h, () =>
            {
                CheckHalt(); AutomationElement el;
                var g = new NativeBg.GUI { size = Marshal.SizeOf(typeof(NativeBg.GUI)) }; NativeBg.GetGUIThreadInfo(ThreadOf(h), ref g);
                if (g.focus == IntPtr.Zero && lastUsed.TryGetValue(h, out el) && Quick(el.SetFocus)) Thread.Sleep(60);   // nothing in the app has the focus yet
                Send(h, codes);
            }, 250);
            return D("keys", r.Str("keys"));
        }

        public static object Scroll(Req r)
        {
            var h = Win(r); var dir = (r.Str("direction") ?? "down").ToLowerInvariant(); double pages = Math.Max(0.1, Math.Min(20, r.Num("pages", 1)));
            if (r.Dry) return r.DryResult(D("direction", dir));
            var f = Frame(h); int x = r.Has("x") ? (int)r.ReqNum("x") : f.X + f.Width / 2, y = r.Has("y") ? (int)r.ReqNum("y") : f.Y + f.Height / 2; string how = null;
            Pointer.Show(h, x, y);
            KeepFront(h, () =>
            {
                ScrollPattern best = null; double area = 0;
                Quick(() =>
                {
                    foreach (AutomationElement e in AutomationElement.FromHandle(h).FindAll(TreeScope.Subtree, new PropertyCondition(AutomationElement.IsScrollPatternAvailableProperty, true)))
                    {
                        var s = Pat<ScrollPattern>(e, ScrollPattern.Pattern); if (s == null || !(dir == "left" || dir == "right" ? s.Current.HorizontallyScrollable : s.Current.VerticallyScrollable)) continue;
                        var b = e.Current.BoundingRectangle; if (!b.IsEmpty && b.Width * b.Height > area) { area = b.Width * b.Height; best = s; }
                    }
                });
                if (best != null && Quick(() =>
                {
                    if (dir == "top" || dir == "bottom") { best.SetScrollPercent(ScrollPattern.NoScroll, dir == "top" ? 0 : 100); return; }
                    var a = dir == "up" || dir == "left" ? ScrollAmount.LargeDecrement : ScrollAmount.LargeIncrement;
                    for (int i = 0; i < Math.Max(1, (int)Math.Round(pages)); i++) if (dir == "up" || dir == "down") best.ScrollVertical(a); else best.ScrollHorizontal(a);
                })) { how = "scroll"; return; }
                how = "message"; var c = ChildAt(h, x, y); int notches = dir == "top" || dir == "bottom" ? 60 : Math.Max(1, (int)(5 * pages)); int delta = dir == "up" || dir == "top" || dir == "right" ? 120 : -120;
                for (int i = 0; i < notches; i++) { NativeBg.PostMessage(c, dir == "left" || dir == "right" ? 0x20Eu : 0x20Au, new IntPtr(delta << 16), Pack(x, y)); Thread.Sleep(8); }
            }, 200);
            return D("method", how);
        }
    }

    /** The agent's own cursor: a picture that lets every click through. Shown only where its window is really visible. */
    static class Pointer
    {
        class Arrow : Form
        {
            public Arrow()
            {
                FormBorderStyle = FormBorderStyle.None; ShowInTaskbar = false; StartPosition = FormStartPosition.Manual; TopMost = true; BackColor = Color.Magenta; TransparencyKey = Color.Magenta; Size = new Size(110, 44);
                Paint += (s, e) =>
                {
                    var shape = new[] { new Point(2, 2), new Point(2, 24), new Point(8, 19), new Point(12, 28), new Point(16, 26), new Point(12, 17), new Point(20, 17) };
                    using (var b = new SolidBrush(Color.FromArgb(124, 92, 255))) { e.Graphics.FillPolygon(b, shape); e.Graphics.FillRectangle(b, 22, 24, 62, 17); }
                    e.Graphics.DrawPolygon(Pens.White, shape);
                    using (var font = new Font("Segoe UI", 8f)) TextRenderer.DrawText(e.Graphics, "MiniCPM", font, new Rectangle(22, 24, 62, 17), Color.White, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
                };
            }
            protected override bool ShowWithoutActivation { get { return true; } }
            protected override CreateParams CreateParams { get { var c = base.CreateParams; c.ExStyle |= 0x08000000 | 0x80 | 0x20 | 0x80000 | 0x8; return c; } }  // no focus, no taskbar, click-through, layered, topmost
        }
        static Arrow form; static readonly ManualResetEvent ready = new ManualResetEvent(false); static System.Windows.Forms.Timer hide;

        public static void Show(IntPtr window, int x, int y)
        {
            if (form == null)
            {
                form = new Arrow();
                var t = new Thread(() =>
                {
                    form = new Arrow(); var force = form.Handle; hide = new System.Windows.Forms.Timer { Interval = 2500 };
                    hide.Tick += (s, e) => { hide.Stop(); form.Hide(); }; ready.Set(); Application.Run();
                }) { IsBackground = true };
                t.SetApartmentState(ApartmentState.STA); t.Start(); ready.WaitOne(3000);
            }
            form.BeginInvoke((Action)(() =>
            {
                var top = NativeBg.GetAncestor(NativeBg.WindowFromPoint(new NativeBg.POINT { X = x, Y = y }), 2);
                if (Pid(top) != Pid(window) && !WebViews(window, HostPid(Pid(window)), Frame(window)).Contains(top)) { form.Hide(); return; }   // clicks pass through the arrow, so it is not what is found here
                form.Location = new Point(x - 2, y - 2); form.Show(); NativeBg.SetWindowPos(form.Handle, new IntPtr(-1), 0, 0, 0, 0, 0x0013); hide.Stop(); hide.Start();
            }));
        }
    }
}
