using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.Serialization.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Gaming.XboxGameBar;
using Microsoft.Graphics.Canvas;
using Microsoft.Graphics.Canvas.UI.Xaml;
using Windows.Foundation;
using Windows.Graphics.Display;
using Windows.Storage;
using Windows.System.Threading;
using Windows.UI;
using Windows.UI.Core;
using Windows.UI.Xaml;
using Windows.UI.Xaml.Controls;
using Windows.UI.Xaml.Media;

namespace CS2Toolkit.GameBar
{
    public sealed class OverlayPage : Page
    {
        private sealed class Layer
        {
            public Image Image;
            public Grid Host;
            public MediaElement Video;
            public string Path;
            public string Pending;
            public string Failed;
            public string ContentKey;
            public string DesiredKey;
            public long FailedAt;
            public int Request;
        }
        private readonly XboxGameBarWidget widget;
        private readonly Canvas canvas = new Canvas();
        private sealed class CanvasChannel
        {
            public string Id;
            public CanvasBitmap Bitmap;
            public string Path;
            public string Loading;
            public int Request;
            public Rect Rect;
            public double Opacity = 1;
            public bool Draw;
        }
        private readonly Canvas killCanvas = new Canvas { IsHitTestVisible = false };
        private readonly Viewbox canvasHost;
        // Win2D draws localized image/sequence content on one surface. Swapping
        // XAML Image.Source every GIF frame was what crashed the XAML compositor.
        private readonly CanvasControl overlayControl;
        private readonly CanvasChannel killChannel = new CanvasChannel { Id = "kill" };
        private readonly CanvasChannel[] killParts = new[] {
            new CanvasChannel { Id = "kill" }, new CanvasChannel { Id = "kill" },
            new CanvasChannel { Id = "kill" }, new CanvasChannel { Id = "kill" } };
        private readonly CanvasChannel mvpChannel = new CanvasChannel { Id = "mvp" };
        private readonly Dictionary<string, CanvasBitmap> canvasBitmaps = new Dictionary<string, CanvasBitmap>(StringComparer.Ordinal);
        private long canvasBitmapBytes;
        private readonly Dictionary<string, Layer> layers = new Dictionary<string, Layer>();
        private readonly Border instructions;
        private readonly TextBlock status;
        private readonly string directory;
        private readonly ImageCache cache;
        private readonly DispatcherTimer renderTimer;
        private ThreadPoolTimer pollTimer;
        private BridgeState state;
        private string lastSession = "";
        private long lastRevision = -1;
        private long appliedRevision = -1;
        private long lastStamp = -1;
        private long lastLength = -1;
        private long lastFeedback;
        private string error = "waiting_for_toolkit";
        private readonly ResizeGate resize = new ResizeGate();
        private readonly SizeSearch sizeSearch = new SizeSearch();
        private readonly Dictionary<string, string> boundsDiagnostics = new Dictionary<string, string>();
        private long sizeSearchRetryAt;
        private bool localLayout;
        private double viewScale = 1;
        private bool widgetPinned;
        private bool widgetClickThrough;
        private bool widgetPinnedOnly;
        private int polling;
        private int generation;
        private volatile bool stopped;
        private volatile bool suspended;
        private bool preloading;
        private string preloadKey;

        public OverlayPage(XboxGameBarWidget widget)
        {
            this.widget = widget;
            directory = Path.Combine(ApplicationData.Current.LocalFolder.Path, "ToolkitBridge");
            Directory.CreateDirectory(Path.Combine(directory, "assets"));
            Background = new SolidColorBrush(Colors.Transparent);
            var root = new Grid { Background = new SolidColorBrush(Colors.Transparent) };
            canvasHost = new Viewbox { Child = canvas, Stretch = Stretch.Fill, IsHitTestVisible = false };
            root.Children.Add(canvasHost);
            root.Children.Add(killCanvas);
            foreach (string id in new[] { "flash", "kill", "mvp" })
            {
                var image = new Image { Stretch = Stretch.Fill, IsHitTestVisible = false, Visibility = Visibility.Collapsed };
                var host = new Grid { IsHitTestVisible = false };
                host.Children.Add(image);
                canvas.Children.Add(host);
                layers.Add(id, new Layer { Image = image, Host = host });
            }
            overlayControl = new CanvasControl
            {
                IsHitTestVisible = false,
                Visibility = Visibility.Collapsed,
                ClearColor = Colors.Transparent
            };
            overlayControl.Draw += DrawOverlay;
            overlayControl.CreateResources += (sender, args) =>
            {
                // Called on first use and after device loss; cached device
                // bitmaps are no longer valid afterwards.
                foreach (var bitmap in canvasBitmaps.Values) bitmap.Dispose();
                canvasBitmaps.Clear();
                canvasBitmapBytes = 0;
                ResetKillCanvas();
                ResetCanvasChannel(mvpChannel);
            };
            root.Children.Add(overlayControl);
            status = new TextBlock { TextWrapping = TextWrapping.Wrap, Foreground = new SolidColorBrush(Colors.White), FontSize = 14 };
            instructions = new Border
            {
                Background = new SolidColorBrush(Color.FromArgb(235, 25, 29, 35)), Padding = new Thickness(16),
                HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top,
                MaxWidth = 450, Child = status
            };
            root.Children.Add(instructions);
            Content = root;
            cache = new ImageCache(directory, () => new HashSet<string>(layers.Values.SelectMany(l => new[] { l.Path, l.Pending }).Where(p => p != null), StringComparer.Ordinal));
            // Win2D draws the frames on one surface, so the refresh rate is no
            // longer limited by XAML Image.Source churn; run at 60 fps.
            renderTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
            renderTimer.Tick += (s, e) => Render();
            if (widget != null)
            {
                widget.GameBarDisplayModeChanged += OnWidgetStateChanged;
                widget.PinnedChanged += OnWidgetStateChanged;
                widget.ClickThroughEnabledChanged += OnWidgetStateChanged;
                Resume();
            }
            UpdateInstructions();
        }

        private async void OnWidgetStateChanged(XboxGameBarWidget sender, object args)
        {
            if (stopped) return;
            try
            {
                await Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () =>
                {
                    if (stopped || suspended) return;
                    UpdateInstructions(); RequestSize(); Render(); lastFeedback = 0;
                });
            }
            catch (Exception) { }
        }

        public void Resume()
        {
            if (!Dispatcher.HasThreadAccess)
            {
                try { var ignored = Dispatcher.RunAsync(CoreDispatcherPriority.Normal, Resume); } catch (Exception) { }
                return;
            }
            if (stopped || widget == null) return;
            suspended = false;
            if (pollTimer == null) pollTimer = ThreadPoolTimer.CreatePeriodicTimer(t => Poll(), TimeSpan.FromMilliseconds(50));
            renderTimer.Start();
        }

        public void Suspend()
        {
            // Package updates raise Suspending from a non-UI thread; touching the
            // XAML tree there is RPC_E_WRONG_THREAD. Marshal onto the dispatcher.
            if (!Dispatcher.HasThreadAccess)
            {
                try { var ignored = Dispatcher.RunAsync(CoreDispatcherPriority.Normal, Suspend); } catch (Exception) { }
                return;
            }
            suspended = true;
            if (pollTimer != null) { pollTimer.Cancel(); pollTimer = null; }
            renderTimer.Stop();
            resize.Reset();
            state = null;
            ClearLayers();
            try
            {
                ResetKillCanvas();
                ResetCanvasChannel(mvpChannel);
                overlayControl.Visibility = Visibility.Collapsed;
            }
            catch (Exception) { }
            WriteStoppedFeedback();
        }

        public void Stop()
        {
            if (stopped) return;
            stopped = true;
            Suspend();
            try
            {
                if (widget != null)
                {
                    widget.GameBarDisplayModeChanged -= OnWidgetStateChanged;
                    widget.PinnedChanged -= OnWidgetStateChanged;
                    widget.ClickThroughEnabledChanged -= OnWidgetStateChanged;
                }
            }
            catch (Exception)
            {
                // The host may have released the widget before Window.Closed.
            }
        }

        private async void WriteStoppedFeedback()
        {
            var feedback = new ConsumerState { Session = lastSession, UpdatedAt = Protocol.NowMilliseconds, Ready = false, Error = "widget_inactive" };
            await Task.Run(() => WriteFeedback(feedback));
        }

        private async void Poll()
        {
            if (Interlocked.Exchange(ref polling, 1) != 0) return;
            try
            {
                if (stopped || suspended) return;
                BridgeState next = null;
                string readError = null;
                bool changed = false;
                long stamp = -1, length = -1;
                try
                {
                    string path = Path.Combine(directory, "state.json");
                    var info = new FileInfo(path);
                    stamp = info.LastWriteTimeUtc.Ticks;
                    length = info.Length;
                    changed = stamp != lastStamp || length != lastLength;
                    if (changed)
                    {
                        using (var input = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                        {
                            if (input.Length < 1 || input.Length > Protocol.MaxStateBytes) readError = "state_size";
                            else
                            {
                                var data = new byte[(int)input.Length];
                                int offset = 0, count;
                                while (offset < data.Length && (count = input.Read(data, offset, data.Length - offset)) > 0) offset += count;
                                if (offset != data.Length || input.ReadByte() != -1) readError = "state_changed";
                                else if (!Protocol.TryParse(data, Protocol.NowMilliseconds, out next, out readError)) next = null;
                            }
                        }
                    }
                }
                catch (IOException) { readError = "waiting_for_toolkit"; changed = true; }
                catch (UnauthorizedAccessException) { readError = "bridge_access"; changed = true; }

                ConsumerState feedback = null;
                await Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () =>
                {
                    if (stopped || suspended) return;
                    try
                    {
                        if (changed)
                        {
                            lastStamp = stamp; lastLength = length;
                            if (next != null && (next.Session != lastSession || next.Revision >= lastRevision))
                            {
                                if (next.Session != lastSession) { lastRevision = -1; appliedRevision = -1; ClearLayers(); }
                                state = next; lastSession = next.Session; lastRevision = next.Revision;
                                error = "";
                                Preload();
                            }
                            else if (next == null) { state = null; error = readError ?? "invalid_state"; ClearLayers(); }
                        }
                        RequestSize();
                        Render();
                        long now = Protocol.NowMilliseconds;
                        if (now - lastFeedback >= 250)
                        {
                            lastFeedback = now;
                            feedback = new ConsumerState
                            {
                                Session = lastSession, UpdatedAt = now, Pinned = widgetPinned,
                                ClickThrough = widgetClickThrough,
                                Ready = IsReady(now), AppliedRevision = appliedRevision,
                                Error = error
                            };
                        }
                    }
                    catch (Exception exception)
                    {
                        // The pinned widget can be released while a poll iteration is
                        // in flight; never let that become an unhandled native crash.
                        if (stopped || suspended) return;
                        state = null; error = "widget_released"; feedback = null;
                        try { ClearLayers(); } catch (Exception) { }
                        string key = exception.GetType().FullName + ":" + exception.HResult;
                        string previous;
                        if (!boundsDiagnostics.TryGetValue("poll_error", out previous) || previous != key)
                        {
                            boundsDiagnostics["poll_error"] = key;
                            WidgetDiagnostics.Record("poll_error", key, exception);
                        }
                    }
                });
                if (feedback != null) { if (stopped || suspended) feedback.Ready = false; WriteFeedback(feedback); }
            }
            catch (Exception)
            {
                // A failed iteration must release the gate so the next producer update can recover.
                if (!stopped) try { await Dispatcher.RunAsync(CoreDispatcherPriority.Normal, () => { state = null; error = "bridge_error"; ClearLayers(); }); } catch (Exception) { }
            }
            finally { Interlocked.Exchange(ref polling, 0); }
        }

        private void WriteFeedback(ConsumerState feedback)
        {
            try
            {
                if (stopped || suspended) feedback.Ready = false;
                string path = Path.Combine(directory, "consumer.json");
                string temporary = path + ".tmp";
                using (var output = new FileStream(temporary, FileMode.Create, FileAccess.Write, FileShare.None))
                    new DataContractJsonSerializer(typeof(ConsumerState)).WriteObject(output, feedback);
                if (File.Exists(path)) File.Replace(temporary, path, null);
                else File.Move(temporary, path);
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        private bool BoundsConfirmed()
        {
            var bounds = Window.Current.Bounds;
            return resize.IsConfirmed(bounds.Width, bounds.Height);
        }

        private static string Dimensions(double width, double height)
        {
            return width.ToString("0.###", CultureInfo.InvariantCulture) + "x" + height.ToString("0.###", CultureInfo.InvariantCulture);
        }

        private static string Rectangle(Rect rect)
        {
            return rect.X.ToString("0.###", CultureInfo.InvariantCulture) + "," + rect.Y.ToString("0.###", CultureInfo.InvariantCulture) + ":" + Dimensions(rect.Width, rect.Height);
        }

        private void TraceBounds(string stage, Size desired, bool? success = null, Exception exception = null)
        {
            try
            {
                var client = Window.Current.Bounds;
                var host = widget.WindowBounds;
                var minimum = widget.MinWindowSize;
                var maximum = widget.MaxWindowSize;
                string message = "desired_dip=" + Dimensions(desired.Width, desired.Height) +
                    ";canvas_px=" + (state != null && state.Canvas != null ? Dimensions(state.Canvas.Width, state.Canvas.Height) : Dimensions(canvas.Width, canvas.Height)) +
                    ";origin_px=" + (state != null && state.Canvas != null && state.Canvas.Origin != null ? state.Canvas.Origin[0] + "," + state.Canvas.Origin[1] : "none") +
                    ";raw_pixels_per_dip=" + DisplayInformation.GetForCurrentView().RawPixelsPerViewPixel.ToString("0.###", CultureInfo.InvariantCulture) +
                    ";client_dip=" + Rectangle(client) + ";widget_bounds=" + Rectangle(host) +
                    ";page_actual_dip=" + Dimensions(ActualWidth, ActualHeight) +
                    ";minimum=" + Dimensions(minimum.Width, minimum.Height) + ";maximum=" + Dimensions(maximum.Width, maximum.Height) +
                    ";pinned=" + widget.Pinned + ";click_through=" + widget.ClickThroughEnabled + ";mode=" + widget.GameBarDisplayMode +
                    ";search_settled=" + sizeSearch.Settled + ";search_attempt=" + sizeSearch.Attempt +
                    ";search_size=" + Dimensions(sizeSearch.Width, sizeSearch.Height) +
                    ";search_accepted_scale=" + sizeSearch.AcceptedScale.ToString("0.###", CultureInfo.InvariantCulture) +
                    ";confirmed=" + resize.IsConfirmed(client.Width, client.Height) + ";try_resize_success=" + (success.HasValue ? success.Value.ToString() : "not_applicable");
                if (exception != null) message += ";exception=" + exception.GetType().FullName + ":" + exception.HResult;
                string previous;
                if (boundsDiagnostics.TryGetValue(stage, out previous) && previous == message) return;
                boundsDiagnostics[stage] = message;
                WidgetDiagnostics.Record(stage, message, exception);
            }
            catch (Exception diagnosticError)
            {
                WidgetDiagnostics.Record("bounds_diagnostic_error", stage, diagnosticError);
            }
        }

        private bool LocalLayout()
        {
            return state != null && state.Canvas != null && state.Canvas.Origin != null;
        }

        private void UpdateViewScale()
        {
            try
            {
                double scale = DisplayInformation.GetForCurrentView().RawPixelsPerViewPixel;
                if (scale > 0 && !double.IsNaN(scale) && !double.IsInfinity(scale)) viewScale = scale;
            }
            catch (Exception)
            {
                // The view can be released during teardown; keep the last scale.
            }
        }

        // Cache SDK properties on the poll/event path. The 16 ms render timer must
        // not touch the widget object: the host can release it while closing, and
        // a call on a released WinRT object surfaces as a native CO_E_RELEASED
        // stowed exception that terminates the process.
        private void UpdateWidgetFlags()
        {
            try
            {
                widgetPinned = widget.Pinned;
                widgetClickThrough = widget.ClickThroughEnabled;
                widgetPinnedOnly = widget.GameBarDisplayMode == XboxGameBarDisplayMode.PinnedOnly;
            }
            catch (Exception)
            {
                widgetPinned = widgetClickThrough = widgetPinnedOnly = false;
            }
        }

        // PinnedOnly is the only mode where the widget may draw over the game.
        // Foreground (the Win+G editor) and any non-pinned state use the small
        // instruction size so the widget cannot cover the Game Bar window.
        private bool Displayable()
        {
            return widget != null && state != null && state.Enabled &&
                widgetPinned && widgetClickThrough && widgetPinnedOnly;
        }

        private bool ViewportReady()
        {
            if (state == null || stopped || suspended || widget == null) return false;
            var bounds = Window.Current.Bounds;
            if (!(bounds.Width > 0) || !(bounds.Height > 0)) return false;
            if (LocalLayout())
            {
                // A window that collapsed back to the setup size must not draw a
                // clamped icon until the local viewport is negotiated again.
                return sizeSearch.Settled &&
                    bounds.Width >= sizeSearch.Width * 0.9 && bounds.Height >= sizeSearch.Height * 0.9;
            }
            return resize.IsConfirmed(bounds.Width, bounds.Height);
        }

        private void RequestSize()
        {
            if (state == null || widget == null) return;
            UpdateViewScale();
            UpdateWidgetFlags();
            double scale = viewScale;
            if (LocalLayout())
            {
                canvas.Width = 0; canvas.Height = 0;
            }
            else
            {
                canvas.Width = state.Canvas.Width; canvas.Height = state.Canvas.Height;
            }
            if (!Displayable())
            {
                // Instructions page, Game Bar editor, or the game is not focused:
                // keep a small window instead of a 90% overlay that blocks the
                // editor or stays on top of other windows.
                Size setup = new Size(640, 360);
                if (resize.SetTarget("setup", setup.Width, setup.Height)) lastFeedback = 0;
                var setupBounds = Window.Current.Bounds;
                TraceBounds("setup_snapshot", setup);
                int setupRequest;
                if (resize.TryBegin(Protocol.NowMilliseconds, setupBounds.Width, setupBounds.Height, out setupRequest))
                    ApplySetupSize(setupRequest, setup);
                return;
            }
            if (!LocalLayout())
            {
                // Older toolkit state without a screen origin keeps the original
                // full-canvas contract so an updated widget is not left blank.
                Size legacy = new Size(state.Canvas.Width / scale, state.Canvas.Height / scale);
                if (resize.SetTarget(state.Canvas.Width + "x" + state.Canvas.Height + "@" + scale, legacy.Width, legacy.Height)) lastFeedback = 0;
                var bounds = Window.Current.Bounds;
                bool confirmed = resize.IsConfirmed(bounds.Width, bounds.Height);
                TraceBounds("bounds_snapshot", legacy);
                if (!confirmed) error = "widget_bounds";
                else if (error == "widget_bounds") error = "";
                int request;
                if (resize.TryBegin(Protocol.NowMilliseconds, bounds.Width, bounds.Height, out request)) ApplyLegacySize(request, legacy);
                return;
            }

            // The Viewbox canvas is collapsed (and zero-sized) in local mode, so
            // the desired viewport must come from the protocol canvas, not from
            // the unused XAML canvas element.
            double canvasWidth = state.Canvas.Width;
            double canvasHeight = state.Canvas.Height;
            string key = state.Canvas.Width + "x" + state.Canvas.Height + "@" + scale.ToString("0.###", CultureInfo.InvariantCulture);
            if (sizeSearch.SetTarget(key, canvasWidth / scale, canvasHeight / scale)) lastFeedback = 0;
            long now = Protocol.NowMilliseconds;
            var localBounds = Window.Current.Bounds;
            if (sizeSearch.Settled && (localBounds.Width < sizeSearch.Width * 0.9 || localBounds.Height < sizeSearch.Height * 0.9))
            {
                // The host collapsed the pinned window while we were suspended.
                sizeSearch.Reset();
                sizeSearch.SetTarget(key, canvasWidth / scale, canvasHeight / scale);
            }
            if (sizeSearch.Exhausted && now >= sizeSearchRetryAt)
            {
                sizeSearch.RetryFromStart();
                sizeSearchRetryAt = now + 30000;
            }
            TraceBounds("bounds_snapshot", new Size(canvasWidth / scale, canvasHeight / scale));
            if (!sizeSearch.Settled) error = "widget_bounds";
            else if (error == "widget_bounds") error = "";
            int searchRequest;
            double targetWidth, targetHeight;
            if (sizeSearch.TryBegin(now, out searchRequest, out targetWidth, out targetHeight))
                ApplySearchSize(searchRequest, new Size(targetWidth, targetHeight));
        }

        private async void ApplySetupSize(int request, Size desired)
        {
            bool success = false;
            try
            {
                TraceBounds("resize_request", desired);
                success = await widget.TryResizeWindowAsync(desired);
                TraceBounds("resize_completed", desired, success);
            }
            catch (Exception exception) { success = false; TraceBounds("resize_exception", desired, success, exception); }
            if (stopped || suspended || !resize.IsCurrent(request)) return;
            resize.Complete(request, success, Protocol.NowMilliseconds);
            lastFeedback = 0;
        }

        private async void ApplyLegacySize(int request, Size desired)
        {
            bool success = false;
            try
            {
                TraceBounds("resize_request", desired);
                success = await widget.TryResizeWindowAsync(desired);
                TraceBounds("resize_completed", desired, success);
                if (success && !stopped && !suspended && resize.IsCurrent(request) && widget.Pinned && widget.ClickThroughEnabled)
                    await TryCenter(desired);
            }
            catch (Exception exception) { success = false; TraceBounds("resize_exception", desired, success, exception); }
            if (stopped || suspended || !resize.IsCurrent(request)) return;
            resize.Complete(request, success, Protocol.NowMilliseconds);
            TraceBounds("resize_gate_completed", desired, success);
            if (!success || !BoundsConfirmed()) error = "widget_bounds";
            else if (error == "widget_bounds") error = "";
            lastFeedback = 0;
        }

        private async void ApplySearchSize(int request, Size desired)
        {
            bool success = false;
            try
            {
                TraceBounds("resize_request", desired);
                success = await widget.TryResizeWindowAsync(desired);
                TraceBounds("resize_completed", desired, success);
                if (success && !stopped && !suspended && sizeSearch.IsCurrent(request) && widget.Pinned && widget.ClickThroughEnabled)
                    await TryCenter(desired);
            }
            catch (Exception exception) { success = false; TraceBounds("resize_exception", desired, success, exception); }
            if (stopped || suspended || !sizeSearch.IsCurrent(request)) return;
            try
            {
                // Bounds can lag the resize completion by a frame or two. Give the
                // host a short window to report the applied size before deciding.
                var applied = Window.Current.Bounds;
                for (int attempt = 0; attempt < 20; attempt++)
                {
                    if (Math.Abs(applied.Width - desired.Width) <= 2 && Math.Abs(applied.Height - desired.Height) <= 2) break;
                    if (!success) break;
                    await Task.Delay(50);
                    if (stopped || suspended || !sizeSearch.IsCurrent(request)) return;
                    applied = Window.Current.Bounds;
                }
                sizeSearch.Complete(request, success, applied.Width, applied.Height);
                TraceBounds("size_search_completed", desired, success);
                if (sizeSearch.Exhausted && !sizeSearch.Settled) sizeSearchRetryAt = Protocol.NowMilliseconds + 30000;
                if (!sizeSearch.Settled) error = "widget_bounds";
                else if (error == "widget_bounds") error = "";
                lastFeedback = 0;
            }
            catch (Exception exception)
            {
                // The host released the widget while the bounds were settling.
                sizeSearch.Complete(request, false, 0, 0);
                if (!stopped && !suspended)
                {
                    error = "widget_released";
                    WidgetDiagnostics.Record("size_search_error", "hresult=" + exception.HResult, exception);
                }
            }
        }

        private async Task TryCenter(Size desired)
        {
            try
            {
                // KillConfirm5 waits for the host's resize animation before
                // centering; centering immediately races the window manager.
                await Task.Delay(120);
                if (stopped || suspended) return;
                await widget.CenterWindowAsync();
                TraceBounds("center_completed", desired, true);
            }
            catch (Exception exception)
            {
                // Centering is a convenience after a successful resize; a host
                // that refuses it must not fail the size negotiation.
                TraceBounds("center_failed", desired, true, exception);
            }
        }

        private void SetLocalLayout(bool local)
        {
            if (localLayout == local) return;
            localLayout = local;
            var host = layers["kill"].Host;
            var parent = host.Parent as Panel;
            if (parent != null) parent.Children.Remove(host);
            (local ? (Panel)killCanvas : canvas).Children.Add(host);
            // In local mode the full-canvas Viewbox is unused; collapsing it avoids
            // a second large composition surface over the game.
            if (canvasHost != null) canvasHost.Visibility = local ? Visibility.Collapsed : Visibility.Visible;
        }

        private void Render()
        {
            if (stopped || suspended) return;
            try { RenderCore(); }
            catch (Exception exception) { HandleRenderFailure(exception); }
        }

        private void HandleRenderFailure(Exception exception)
        {
            try { ClearLayers(); error = "render_error"; UpdateInstructions(); } catch (Exception) { }
            string key = exception.GetType().FullName + ":" + exception.HResult;
            string previous;
            if (!boundsDiagnostics.TryGetValue("render_error", out previous) || previous != key)
            {
                boundsDiagnostics["render_error"] = key;
                WidgetDiagnostics.Record("render_error", key, exception);
            }
        }

        private void RenderCore()
        {
            long now = Protocol.NowMilliseconds;
            SetLocalLayout(LocalLayout());
            if (state == null || !state.Enabled || state.ValidUntil <= now)
            {
                if (state != null && !state.Enabled && state.ValidUntil > now) appliedRevision = state.Revision;
                if (state != null && state.ValidUntil <= now) { state = null; error = "state_expired"; }
                ClearLayers(); UpdateInstructions(); return;
            }
            if (!Displayable() || !ViewportReady())
            {
                ClearLayers(); UpdateInstructions(); return;
            }
            if (localLayout)
            {
                foreach (var layer in layers.Values) Hide(layer);
                RenderLocalChannels(now);
            }
            else
            {
                overlayControl.Visibility = Visibility.Collapsed;
                ResetKillCanvas();
                ResetCanvasChannel(mvpChannel);
                foreach (var pair in layers) RenderLayer(pair.Value, pair.Key, now, false);
            }
            if (IsReady(now)) appliedRevision = state.Revision;
            UpdateInstructions();
        }

        private void RenderLayer(Layer layer, string id, long now, bool localPosition)
        {
            var channel = state.Channels.FirstOrDefault(c => c.Id == id);
            if (channel == null || !channel.Visible || now < channel.Media.StartedAt || now - channel.Media.StartedAt >= channel.Media.Duration)
            { Hide(layer); return; }
            var geometry = channel.Geometry;
            if (localPosition)
                PositionLocalKill(layer, geometry);
            else
            {
                Canvas.SetLeft(layer.Host, geometry[0]); Canvas.SetTop(layer.Host, geometry[1]);
                layer.Host.Width = geometry[2]; layer.Host.Height = geometry[3];
            }
            layer.Host.Opacity = channel.Opacity;
            layer.DesiredKey = ContentKey(channel.Media);
            if (channel.Media.Kind == "video")
            {
                if (layer.Video != null && layer.ContentKey == layer.DesiredKey) return;
                string videoPath = channel.Media.Paths[0];
                if (layer.Pending == null && (layer.Failed != videoPath || now - layer.FailedAt > 1000)) LoadVideo(layer, channel.Media);
                return;
            }
            if (layer.Video != null) { Hide(layer); layer.DesiredKey = ContentKey(channel.Media); }
            int index = Protocol.FrameIndex(channel.Media, now - channel.Media.StartedAt);
            string path = channel.Media.Paths[index];
            if (layer.ContentKey != layer.DesiredKey && layer.Path != path && layer.Image.Source != null)
            { Hide(layer); layer.DesiredKey = ContentKey(channel.Media); }
            if (layer.Path == path) { layer.Image.Visibility = Visibility.Visible; layer.ContentKey = layer.DesiredKey; layer.Failed = null; }
            else if (layer.Pending == null && (layer.Failed != path || now - layer.FailedAt > 1000)) LoadLayer(layer, path, ContentKey(channel.Media));
        }

        // Image and sequence content is drawn with Win2D on one shared surface.
        // Video keeps the muted MediaElement layer because Win2D cannot play it.
        private void RenderLocalChannels(long now)
        {
            overlayControl.Visibility = Visibility.Visible;
            killChannel.Draw = false;
            mvpChannel.Draw = false;
            var kill = state.Channels.FirstOrDefault(c => c.Id == "kill");
            if (kill != null && kill.Visible && kill.Parts != null)
            {
                HideCanvasChannel(killChannel);
                for (int i = 0; i < killParts.Length; i++)
                {
                    if (i < kill.Parts.Length) RenderLocalChannel(killParts[i], now, kill.Parts[i]);
                    else HideCanvasChannel(killParts[i]);
                }
            }
            else
            {
                foreach (var part in killParts) HideCanvasChannel(part);
                RenderLocalChannel(killChannel, now);
            }
            RenderLocalChannel(mvpChannel, now);
            overlayControl.Invalidate();
        }

        private void RenderLocalChannel(CanvasChannel canvasChannel, long now, ChannelState scenePart = null)
        {
            var channel = scenePart ?? state.Channels.FirstOrDefault(c => c.Id == canvasChannel.Id);
            var layer = layers[canvasChannel.Id];
            if (channel == null || !channel.Visible || now < channel.Media.StartedAt || now - channel.Media.StartedAt >= channel.Media.Duration)
            { HideCanvasChannel(canvasChannel); Hide(layer); return; }
            if (channel.Media.Kind == "video")
            {
                HideCanvasChannel(canvasChannel);
                RenderLayer(layer, canvasChannel.Id, now, true);
                return;
            }
            Hide(layer);
            var placement = LocalPlacement(canvasChannel.Id, channel.Geometry);
            canvasChannel.Rect = new Rect(placement.Left, placement.Top, placement.Width, placement.Height);
            canvasChannel.Opacity = channel.Opacity;
            int index = Protocol.FrameIndex(channel.Media, now - channel.Media.StartedAt);
            string path = channel.Media.Paths[index];
            if (canvasChannel.Path == path && canvasChannel.Bitmap != null)
                canvasChannel.Draw = true;
            else
            {
                // Do not leave the previous GIF frame on screen while decoding.
                canvasChannel.Draw = false;
                BeginCanvasFrame(canvasChannel, path);
            }
        }

        private void DrawOverlay(CanvasControl sender, CanvasDrawEventArgs args)
        {
            DrawCanvasChannel(args.DrawingSession, killChannel);
            foreach (var part in killParts) DrawCanvasChannel(args.DrawingSession, part);
            DrawCanvasChannel(args.DrawingSession, mvpChannel);
        }

        private static void DrawCanvasChannel(CanvasDrawingSession session, CanvasChannel channel)
        {
            var bitmap = channel.Bitmap;
            if (!channel.Draw || bitmap == null) return;
            var rect = channel.Rect;
            if (rect.Width <= 0 || rect.Height <= 0) return;
            double opacity = Math.Max(0, Math.Min(1, channel.Opacity));
            session.DrawImage(bitmap, rect,
                new Rect(0, 0, bitmap.Size.Width, bitmap.Size.Height), (float)opacity);
        }

        private void BeginCanvasFrame(CanvasChannel canvasChannel, string path)
        {
            if (canvasChannel.Loading == path) return;
            canvasChannel.Loading = path;
            ++canvasChannel.Request;
            LoadCanvasFrame(canvasChannel, path, canvasChannel.Request, lastSession);
        }

        private async void LoadCanvasFrame(CanvasChannel canvasChannel, string path, int request, string session)
        {
            try
            {
                CanvasBitmap bitmap;
                if (!canvasBitmaps.TryGetValue(path, out bitmap))
                {
                    bitmap = await DecodeCanvasBitmap(path);
                    var pixels = bitmap.SizeInPixels;
                    long size = (long)pixels.Width * pixels.Height * 4;
                    if (request != canvasChannel.Request || stopped || suspended || state == null || state.Session != session)
                    { bitmap.Dispose(); return; }
                    CanvasBitmap warmed;
                    if (canvasBitmaps.TryGetValue(path, out warmed)) { bitmap.Dispose(); bitmap = warmed; }
                    else if (!CacheCanvasBitmap(path, bitmap, size)) { bitmap.Dispose(); throw new InvalidOperationException("canvas_budget"); }
                }
                if (request != canvasChannel.Request || stopped || suspended || state == null || state.Session != session) return;
                canvasChannel.Bitmap = bitmap;
                canvasChannel.Path = path;
                canvasChannel.Loading = null;
                if (error == "asset_unavailable" || error == "canvas_frame") error = "";
                canvasChannel.Draw = true;
                overlayControl.Visibility = Visibility.Visible;
                overlayControl.Invalidate();
            }
            catch (Exception exception)
            {
                if (request != canvasChannel.Request) return;
                canvasChannel.Loading = null;
                error = "asset_unavailable";
                WidgetDiagnostics.Record("canvas_frame_failed", path, exception);
            }
        }

        private async Task<CanvasBitmap> DecodeCanvasBitmap(string path)
        {
            var file = await StorageFile.GetFileFromPathAsync(Path.Combine(directory, path.Replace('/', '\\')));
            using (var stream = await file.OpenReadAsync())
            {
                if (stream.Size > 32UL * 1024 * 1024) throw new InvalidOperationException("asset_size");
                var bitmap = await CanvasBitmap.LoadAsync(overlayControl, stream);
                var pixels = bitmap.SizeInPixels;
                if (pixels.Width == 0 || pixels.Height == 0 || pixels.Width > 8192 || pixels.Height > 8192)
                    throw new InvalidOperationException("asset_dimensions");
                return bitmap;
            }
        }

        // Decode sequence frames into the Win2D cache before they are needed.
        // Awaited by the preload loop so 174 MVP frames do not all decode at once.
        private async Task WarmCanvasBitmapAsync(string path)
        {
            try
            {
                if (canvasBitmaps.ContainsKey(path)) return;
                var bitmap = await DecodeCanvasBitmap(path);
                var pixels = bitmap.SizeInPixels;
                long size = (long)pixels.Width * pixels.Height * 4;
                if (stopped || suspended || canvasBitmaps.ContainsKey(path) || !CacheCanvasBitmap(path, bitmap, size)) bitmap.Dispose();
            }
            catch (Exception)
            {
                // Preload is best effort; the on-demand path reports failures.
            }
        }

        private bool CacheCanvasBitmap(string path, CanvasBitmap bitmap, long size)
        {
            const long limit = 256L * 1024 * 1024;
            if (size > limit) return false;
            if (canvasBitmapBytes + size > limit)
            {
                // Event text produces fresh images. Reclaim past scenes while
                // keeping the complete current scene and in-flight draws alive.
                var retained = new HashSet<string>(StringComparer.Ordinal);
                if (state != null)
                {
                    foreach (var channel in state.Channels)
                    {
                        if (channel.Media != null) foreach (var item in channel.Media.Paths) retained.Add(item);
                        if (channel.Parts != null) foreach (var part in channel.Parts)
                            foreach (var item in part.Media.Paths) retained.Add(item);
                    }
                }
                foreach (var channel in new[] { killChannel, mvpChannel }.Concat(killParts))
                    if (channel.Path != null) retained.Add(channel.Path);
                foreach (var key in canvasBitmaps.Keys.ToArray())
                {
                    if (retained.Contains(key)) continue;
                    var old = canvasBitmaps[key]; var pixels = old.SizeInPixels;
                    canvasBitmapBytes -= (long)pixels.Width * pixels.Height * 4;
                    canvasBitmaps.Remove(key); old.Dispose();
                    if (canvasBitmapBytes + size <= limit) break;
                }
            }
            if (canvasBitmapBytes + size > limit) return false;
            canvasBitmaps[path] = bitmap; canvasBitmapBytes += size; return true;
        }

        private static void ResetCanvasChannel(CanvasChannel channel)
        {
            ++channel.Request;
            channel.Bitmap = null;
            channel.Path = null;
            channel.Loading = null;
            channel.Draw = false;
        }

        private void ResetKillCanvas()
        {
            ResetCanvasChannel(killChannel);
            foreach (var part in killParts) ResetCanvasChannel(part);
        }

        private void HideCanvasChannel(CanvasChannel channel)
        {
            if (channel.Path == null && channel.Loading == null && channel.Bitmap == null && !channel.Draw) return;
            ResetCanvasChannel(channel);
        }

        // Place the kill layer in widget-local DIP. The game origin is physical
        // pixels on the game monitor; subtracting the widget's screen origin keeps
        // the icon at its configured size and position instead of stretching the
        // whole canvas into the (smaller) host window.
        private void PositionLocalKill(Layer layer, double[] geometry)
        {
            var placement = LocalPlacement("kill", geometry);
            Canvas.SetLeft(layer.Host, placement.Left);
            Canvas.SetTop(layer.Host, placement.Top);
            layer.Host.Width = placement.Width;
            layer.Host.Height = placement.Height;
        }

        private KillViewportPlacement LocalPlacement(string id, double[] geometry)
        {
            var bounds = Window.Current.Bounds;
            var origin = state.Canvas.Origin;
            // Window.Current.Bounds carries the client's screen DIP origin while
            // pinned (verified in the 1.0.0.7 diagnostics). Do not touch the SDK
            // widget object from the refresh timer: it can be released while the
            // host is closing, which is a native CO_E_RELEASED crash.
            double viewX = bounds.X, viewY = bounds.Y;
            // Full-canvas images (flash probes) must be cropped by the window
            // instead of clamped, so their center lines up with the game.
            bool fullCanvas = geometry[2] >= state.Canvas.Width * 0.99 && geometry[3] >= state.Canvas.Height * 0.99;
            var placement = KillPlacement.Compute(
                origin[0], origin[1], geometry[0], geometry[1], geometry[2], geometry[3],
                viewX, viewY, bounds.Width, bounds.Height, viewScale, !fullCanvas);
            string trace = "channel=" + id + ";" +
                "origin_px=" + origin[0] + "," + origin[1] +
                ";geometry_px=" + geometry[0].ToString("0.###", CultureInfo.InvariantCulture) + "," +
                geometry[1].ToString("0.###", CultureInfo.InvariantCulture) + ":" + Dimensions(geometry[2], geometry[3]) +
                ";scale=" + viewScale.ToString("0.###", CultureInfo.InvariantCulture) +
                ";viewport_dip=" + Rectangle(bounds) +
                ";view_origin_dip=" + Dimensions(viewX, viewY) +
                ";local_dip=" + Dimensions(placement.Left, placement.Top) + ":" + Dimensions(placement.Width, placement.Height) +
                ";clamped=" + placement.Clamped;
            string key = id + "_placement";
            string previous;
            if (!boundsDiagnostics.TryGetValue(key, out previous) || previous != trace)
            {
                boundsDiagnostics[key] = trace;
                WidgetDiagnostics.Record(key, trace, null);
            }
            return placement;
        }

        private static string ContentKey(MediaState media) { return media.Kind + ":" + media.StartedAt + ":" + string.Join("|", media.Paths); }

        private bool IsReady(long now)
        {
            if (state == null || state.ValidUntil <= now || stopped || suspended || widget == null) return false;
            if (!Displayable() || !ViewportReady()) return false;
            if (!state.Enabled) return true;
            if (LocalLayout())
            {
                foreach (var channel in state.Channels)
                {
                    if (!channel.Visible || now < channel.Media.StartedAt ||
                        now - channel.Media.StartedAt >= channel.Media.Duration) continue;
                    if (channel.Parts != null)
                    {
                        for (int i = 0; i < channel.Parts.Length; i++)
                        {
                            var part = channel.Parts[i];
                            if (!part.Visible || now < part.Media.StartedAt || now - part.Media.StartedAt >= part.Media.Duration) continue;
                            if (killParts[i].Bitmap == null || killParts[i].Path == null ||
                                Array.IndexOf(part.Media.Paths, killParts[i].Path) < 0) return false;
                        }
                        continue;
                    }
                    CanvasChannel canvasChannel = channel.Id == "kill" ? killChannel
                        : channel.Id == "mvp" ? mvpChannel : null;
                    if (canvasChannel == null) continue;
                    if (channel.Media.Kind == "video")
                    {
                        Layer video = layers[channel.Id];
                        if (video.Failed != null || video.Video == null || video.Path == null) return false;
                        continue;
                    }
                    // Frame loads are transient; keeping ready=true across them
                    // prevents the toolkit from unmasking Qt pixels and flashing
                    // a duplicate between GIF frames.
                    if (canvasChannel.Bitmap == null || canvasChannel.Path == null) return false;
                    if (Array.IndexOf(channel.Media.Paths, canvasChannel.Path) < 0) return false;
                }
                return true;
            }
            foreach (var channel in state.Channels)
            {
                if (!channel.Visible || now < channel.Media.StartedAt || now - channel.Media.StartedAt >= channel.Media.Duration) continue;
                Layer layer = layers[channel.Id];
                if (layer.Failed != null || layer.ContentKey != ContentKey(channel.Media) || (channel.Media.Kind == "video" ? layer.Video == null || layer.Path == null : layer.Image.Source == null)) return false;
            }
            return true;
        }

        private async void LoadLayer(Layer layer, string path, string contentKey)
        {
            int request = ++layer.Request;
            int currentGeneration = generation;
            layer.Pending = path;
            try
            {
                var source = await cache.GetAsync(path);
                if (request != layer.Request || currentGeneration != generation || layer.DesiredKey != contentKey || stopped || suspended || state == null || state.ValidUntil <= Protocol.NowMilliseconds) return;
                layer.Path = path; layer.Image.Source = source; layer.Failed = null; layer.ContentKey = contentKey;
                if (error == "asset_unavailable") error = "";
                layer.Image.Visibility = Visibility.Visible;
            }
            catch (Exception)
            {
                if (request == layer.Request) { layer.Failed = path; layer.FailedAt = Protocol.NowMilliseconds; Hide(layer); error = "asset_unavailable"; }
            }
            finally { if (request == layer.Request) layer.Pending = null; }
        }

        private async void LoadVideo(Layer layer, MediaState media)
        {
            Hide(layer);
            string path = media.Paths[0];
            string contentKey = ContentKey(media);
            layer.DesiredKey = contentKey;
            layer.Pending = path;
            int request = ++layer.Request;
            try
            {
                var file = await StorageFile.GetFileFromPathAsync(Path.Combine(directory, path.Replace('/', '\\')));
                var properties = await file.GetBasicPropertiesAsync();
                if (properties.Size > 32UL * 1024 * 1024) throw new InvalidOperationException("asset_size");
                if (stopped || suspended || request != layer.Request || layer.DesiredKey != contentKey || state == null || state.ValidUntil <= Protocol.NowMilliseconds) return;
                var player = new MediaElement { IsMuted = true, Volume = 0, AutoPlay = false, IsLooping = false, AreTransportControlsEnabled = false, Stretch = Stretch.Fill, IsHitTestVisible = false };
                layer.Video = player;
                player.MediaOpened += (sender, args) =>
                {
                    if (request != layer.Request) { player.Stop(); return; }
                    try
                    {
                        if (layer.DesiredKey != contentKey || state == null || !state.Enabled || state.ValidUntil <= Protocol.NowMilliseconds || !Displayable()) { Hide(layer); return; }
                        long elapsed = Math.Max(0, Protocol.NowMilliseconds - media.StartedAt);
                        if (elapsed >= media.Duration) { Hide(layer); return; }
                        if (player.CanSeek) player.Position = TimeSpan.FromMilliseconds(elapsed);
                        layer.Pending = null; layer.Path = path; layer.ContentKey = contentKey; layer.Failed = null;
                        if (error == "unsupported_video" || error == "asset_unavailable") error = "";
                        player.Play();
                    }
                    catch (Exception) { Hide(layer); layer.Failed = path; layer.FailedAt = Protocol.NowMilliseconds; error = "unsupported_video"; }
                };
                player.MediaFailed += (sender, args) =>
                {
                    if (request != layer.Request) return;
                    Hide(layer); layer.Failed = path; layer.FailedAt = Protocol.NowMilliseconds; error = "unsupported_video";
                };
                layer.Host.Children.Add(player);
                player.Source = new Uri("ms-appdata:///local/ToolkitBridge/" + path);
            }
            catch (Exception)
            {
                if (request == layer.Request) { Hide(layer); layer.Failed = path; layer.FailedAt = Protocol.NowMilliseconds; error = "asset_unavailable"; }
            }
            finally { if (request == layer.Request && layer.Video == null) layer.Pending = null; }
        }

        private string[] PreloadPaths()
        {
            if (state == null) return new string[0];
            return state.Channels.Where(channel => channel.Media != null)
                .SelectMany(channel => channel.Media.Paths).Concat(state.Preload)
                .Distinct(StringComparer.Ordinal).Take(512).ToArray();
        }

        private async void Preload()
        {
            if (preloading || state == null) return;
            var paths = PreloadPaths();
            string key = state.Session + ":" + string.Join("|", paths);
            if (key == preloadKey) return;
            preloadKey = key;
            preloading = true;
            int currentGeneration = generation;
            try
            {
                foreach (string path in paths)
                {
                    if (stopped || suspended || generation != currentGeneration || state == null || state.ValidUntil <= Protocol.NowMilliseconds || key != state.Session + ":" + string.Join("|", PreloadPaths())) break;
                    if (path.EndsWith(".mp4", StringComparison.Ordinal) || path.EndsWith(".webm", StringComparison.Ordinal)) continue;
                    if (LocalLayout()) { await WarmCanvasBitmapAsync(path); continue; }
                    try { await cache.GetAsync(path); } catch (Exception) { }
                }
            }
            finally { preloading = false; }
        }

        private static void Hide(Layer layer)
        {
            // The local Win2D path hides the XAML kill layer every refresh tick;
            // keep that a no-op once it is already clean.
            if (layer.Path == null && layer.Pending == null && layer.Video == null &&
                layer.Image.Source == null && layer.Image.Visibility == Visibility.Collapsed)
                return;
            if (layer.Path != null || layer.Pending != null) ++layer.Request;
            if (layer.Video != null) { layer.Video.Stop(); layer.Video.Source = null; layer.Host.Children.Remove(layer.Video); layer.Video = null; }
            layer.Image.Visibility = Visibility.Collapsed; layer.Image.Source = null; layer.Path = null; layer.Pending = null; layer.ContentKey = null; layer.DesiredKey = null;
        }

        private void ClearLayers()
        {
            if (layers.Values.Any(l => l.Path != null || l.Pending != null)) ++generation;
            foreach (var layer in layers.Values) Hide(layer);
            ResetKillCanvas();
            ResetCanvasChannel(mvpChannel);
            overlayControl.Invalidate();
        }

        private void UpdateInstructions()
        {
            try { UpdateInstructionsCore(); }
            catch (Exception) { instructions.Visibility = Visibility.Collapsed; }
        }

        private void UpdateInstructionsCore()
        {
            bool foreground = widget == null || !widgetPinnedOnly;
            instructions.Visibility = foreground ? Visibility.Visible : Visibility.Collapsed;
            if (!foreground) return;
            status.Text = "CS2 工具箱 · 击杀图标覆盖\n\n1. 按 Win + G 打开 Game Bar。\n2. 打开小组件菜单，选择「CS2 工具箱 · 击杀图标」。\n3. 点击标题栏的固定图标。\n4. 在 Game Bar 顶部启用鼠标穿透。\n5. 返回游戏，再按 Win + G 收起设置。\n\n本组件显示击杀图标和 MVP 横幅；闪光、死亡画面等整屏效果请使用无边框窗口模式。\n请在工具箱的视觉设置中启用 Game Bar 击杀图标。\n\n" +
                (widget == null ? "请从 Game Bar 打开此组件。" : "固定: " + widgetPinned + " · 鼠标穿透: " + widgetClickThrough + "\n" + (string.IsNullOrEmpty(error) ? "已连接工具箱" : error));
        }
    }
}
