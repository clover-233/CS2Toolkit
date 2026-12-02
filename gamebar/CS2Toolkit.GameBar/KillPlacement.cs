using System;

namespace CS2Toolkit.GameBar
{
    internal struct KillViewportPlacement
    {
        public double Left;
        public double Top;
        public double Width;
        public double Height;
        public bool Clamped;
    }

    // Pure mapping from game physical pixels to widget-local DIP. Halving the
    // widget window must not shrink the icon: only the widget origin offset
    // changes. An icon that falls outside the negotiated viewport is clamped
    // into view at its configured size rather than scaling the whole canvas.
    internal static class KillPlacement
    {
        public static KillViewportPlacement Compute(
            double gameOriginX, double gameOriginY,
            double iconX, double iconY, double iconWidth, double iconHeight,
            double viewOriginXDip, double viewOriginYDip,
            double viewWidthDip, double viewHeightDip,
            double pixelsPerDip, bool clamp = true)
        {
            double scale = pixelsPerDip > 0 && !double.IsNaN(pixelsPerDip) && !double.IsInfinity(pixelsPerDip) ? pixelsPerDip : 1;
            double width = Math.Max(1, iconWidth / scale);
            double height = Math.Max(1, iconHeight / scale);
            double left = (gameOriginX + iconX) / scale - viewOriginXDip;
            double top = (gameOriginY + iconY) / scale - viewOriginYDip;
            double maxLeft = Math.Max(0, viewWidthDip - width);
            double maxTop = Math.Max(0, viewHeightDip - height);
            bool outside = left < -0.5 || top < -0.5 || left > maxLeft + 0.5 || top > maxTop + 0.5;
            bool largerThanViewport = width > viewWidthDip + 0.5 || height > viewHeightDip + 0.5;
            return new KillViewportPlacement
            {
                // Full-canvas content (flash-style probes) must stay aligned with
                // the game canvas and be cropped by the window, not shifted.
                Left = clamp ? Math.Max(0, Math.Min(maxLeft, left)) : left,
                Top = clamp ? Math.Max(0, Math.Min(maxTop, top)) : top,
                Width = width,
                Height = height,
                Clamped = outside || largerThanViewport
            };
        }
    }
}
