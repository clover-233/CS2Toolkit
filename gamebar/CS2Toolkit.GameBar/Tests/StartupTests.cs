using System;

namespace Windows.UI.Xaml
{
    public static class Application
    {
        public static void Start(Action<object> callback) { callback(null); }
    }
}
namespace Windows.UI.Core
{
    public enum CoreDispatcherPriority { Normal }
    public sealed class CoreDispatcher
    {
        public object RunAsync(CoreDispatcherPriority priority, Action callback) { callback(); return null; }
    }
    public sealed class CoreWindow
    {
        public static int Lookups;
        // Real Game Bar activation enters Application.Start before the CoreWindow exists.
        public static CoreWindow GetForCurrentThread() { Lookups++; return null; }
        public CoreDispatcher Dispatcher { get { return null; } }
    }
}
namespace CS2Toolkit.GameBar
{
    public sealed class App
    {
        public static int Instances;
        public App() { Instances++; }
    }
    internal static class WidgetDiagnostics
    {
        public static string CurrentStage = "test";
        public static void Record(string stage, string message = "", Exception exception = null) { CurrentStage = stage; }
    }
    internal static class StartupTests
    {
        public static int Main()
        {
            try
            {
                Program.Main(new string[0]);
                if (App.Instances != 1 || Windows.UI.Core.CoreWindow.Lookups != 0)
                    throw new InvalidOperationException("Startup must construct App without querying a pre-activation CoreWindow.");
                Console.WriteLine("PASS startup constructs App while CoreWindow is unavailable.");
                return 0;
            }
            catch (Exception exception) { Console.WriteLine("FAIL startup lifecycle: " + exception.GetType().Name + " " + exception.Message); return 1; }
        }
    }
}
