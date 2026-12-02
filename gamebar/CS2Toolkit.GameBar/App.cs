using System;
using System.Threading;
using Microsoft.Gaming.XboxGameBar;
using Windows.ApplicationModel.Activation;
using Windows.UI;
using Windows.UI.Xaml;
using Windows.UI.Xaml.Controls;
using Windows.UI.Xaml.Media;

namespace CS2Toolkit.GameBar
{
    internal static class Program
    {
        [MTAThread]
        public static void Main(string[] args)
        {
            WidgetDiagnostics.Record("main_enter");
            try
            {
                WidgetDiagnostics.Record("application_start_call");
                Application.Start(p =>
                {
                    try
                    {
                        WidgetDiagnostics.Record("application_start_callback");
                        // Match the SDK-generated App.g.i.cs startup: XAML creates App
                        // before activation supplies a CoreWindow. Do not query it here.
                        new App();
                        WidgetDiagnostics.Record("application_constructed");
                    }
                    catch (Exception exception)
                    {
                        WidgetDiagnostics.Record("start_callback_exception", "last_stage=" + WidgetDiagnostics.CurrentStage, exception);
                        throw;
                    }
                });
            }
            catch (Exception exception)
            {
                WidgetDiagnostics.Record("main_exception", "last_stage=" + WidgetDiagnostics.CurrentStage, exception);
                throw;
            }
        }
    }

    public sealed partial class App : Application
    {
        // Retain the SDK connection throughout this CoreWindow's lifetime.
        private XboxGameBarWidget widget;
        private OverlayPage overlay;

        public App()
        {
            WidgetDiagnostics.Record("app_ctor_enter");
            WidgetDiagnostics.Record("initialize_component_begin");
            InitializeComponent();
            WidgetDiagnostics.Record("initialize_component_complete");
            WidgetDiagnostics.Record("unhandled_registration_begin");
            UnhandledException += (s, e) =>
            {
                WidgetDiagnostics.Record("xaml_unhandled_exception", "last_stage=" + WidgetDiagnostics.CurrentStage, e.Exception);
                // A broken widget must fall back to the toolkit's Qt overlay, not
                // take the whole Game Bar component process down with it.
                e.Handled = true;
                try { if (overlay != null) overlay.Stop(); } catch (Exception) { }
            };
            WidgetDiagnostics.Record("unhandled_registration_complete");
            Suspending += (s, e) => { if (overlay != null) overlay.Suspend(); };
            Resuming += (s, e) => { if (overlay != null) overlay.Resume(); };
            WidgetDiagnostics.Record("app_ctor_exit");
        }

        protected override void OnActivated(IActivatedEventArgs args)
        {
            WidgetDiagnostics.Record("on_activated_enter");
            try
            {
            var widgetArgs = args as XboxGameBarWidgetActivatedEventArgs;
            WidgetDiagnostics.Record("widget_activation_cast", "is_null=" + (widgetArgs == null));
            if (widgetArgs == null) { ShowInstructions(); return; }
            WidgetDiagnostics.Record("widget_activation_kind", "is_launch=" + widgetArgs.IsLaunchActivation);
            if (!widgetArgs.IsLaunchActivation) return;
            if (overlay != null) overlay.Stop();
            WidgetDiagnostics.Record("frame_create_begin");
            var frame = new Frame { Background = new SolidColorBrush(Colors.Transparent) };
            WidgetDiagnostics.Record("frame_created");
            Window.Current.Content = frame;
            WidgetDiagnostics.Record("window_content_assigned");
            widget = new XboxGameBarWidget(widgetArgs, Window.Current.CoreWindow, frame);
            WidgetDiagnostics.Record("sdk_widget_constructed");
            overlay = new OverlayPage(widget);
            WidgetDiagnostics.Record("overlay_page_constructed");
            frame.Content = overlay;
            WidgetDiagnostics.Record("frame_content_assigned");
            Window.Current.Closed += (s, e) => { if (overlay != null) overlay.Stop(); overlay = null; widget = null; };
            Window.Current.Activate();
            WidgetDiagnostics.Record("on_activated_exit");
            }
            catch (Exception exception)
            {
                WidgetDiagnostics.Record("activation_exception", "last_stage=" + WidgetDiagnostics.CurrentStage, exception);
                throw;
            }
        }

        protected override void OnLaunched(LaunchActivatedEventArgs args) { WidgetDiagnostics.Record("on_launched_enter"); ShowInstructions(); }

        private void ShowInstructions()
        {
            WidgetDiagnostics.Record("show_instructions_enter");
            if (widget != null) return;
            if (overlay != null) overlay.Stop();
            overlay = new OverlayPage(null);
            Window.Current.Content = new Frame { Content = overlay };
            Window.Current.Activate();
            WidgetDiagnostics.Record("show_instructions_exit");
        }
    }
}
