using System;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using Windows.Storage;

namespace CS2Toolkit.GameBar
{
    internal static class WidgetDiagnostics
    {
        private static readonly object Gate = new object();
        private const int MaxBytes = 128 * 1024;
        public static string CurrentStage = "process_start";

        private static string Json(string value)
        {
            var result = new StringBuilder("\"");
            foreach (char c in value ?? "")
            {
                if (c == '"' || c == '\\') { result.Append('\\'); result.Append(c); }
                else if (c < 32) result.Append("\\u" + ((int)c).ToString("x4", CultureInfo.InvariantCulture));
                else result.Append(c);
            }
            return result.Append('"').ToString();
        }

        private static string Limit(string value) { return value == null || value.Length <= 6000 ? value : value.Substring(0, 6000); }

        public static void Record(string stage, string message = "", Exception exception = null)
        {
            CurrentStage = stage;
            try
            {
                var line = new StringBuilder("{\"at_utc\":").Append(Json(DateTime.UtcNow.ToString("o", CultureInfo.InvariantCulture)))
                    .Append(",\"stage\":").Append(Json(stage)).Append(",\"thread\":").Append(Environment.CurrentManagedThreadId)
                    .Append(",\"message\":").Append(Json(Limit(message)));
                if (exception != null)
                {
                    line.Append(",\"exception_type\":").Append(Json(exception.GetType().FullName))
                        .Append(",\"hresult\":").Append(Json("0x" + exception.HResult.ToString("X8", CultureInfo.InvariantCulture)))
                        .Append(",\"exception_message\":").Append(Json(Limit(exception.Message)))
                        .Append(",\"stack\":").Append(Json(Limit(exception.StackTrace)));
                    if (exception.InnerException != null)
                        line.Append(",\"inner_type\":").Append(Json(exception.InnerException.GetType().FullName))
                            .Append(",\"inner_hresult\":").Append(Json("0x" + exception.InnerException.HResult.ToString("X8", CultureInfo.InvariantCulture)))
                            .Append(",\"inner_message\":").Append(Json(Limit(exception.InnerException.Message)));
                }
                byte[] bytes = Encoding.UTF8.GetBytes(line.Append("}\n").ToString());
                lock (Gate)
                {
                    string directory = Path.Combine(ApplicationData.Current.LocalFolder.Path, "ToolkitBridge");
                    Directory.CreateDirectory(directory);
                    using (var stream = new FileStream(Path.Combine(directory, "widget-diagnostics.jsonl"), FileMode.OpenOrCreate, FileAccess.Write, FileShare.ReadWrite))
                    {
                        if (stream.Length + bytes.Length > MaxBytes) stream.SetLength(0);
                        stream.Position = stream.Length;
                        stream.Write(bytes, 0, bytes.Length);
                        stream.Flush();
                    }
                }
            }
            catch (Exception loggingError)
            {
                // Diagnostic failure must never replace the original activation exception.
                System.Diagnostics.Debug.WriteLine("Widget diagnostics: " + loggingError.GetType().Name);
            }
        }
    }
}
