using System;

namespace CS2Toolkit.GameBar
{
    // The Game Bar host only reports whether TryResizeWindowAsync succeeded, not
    // the largest size it permits. This class probes width and height separately
    // so a long, narrow or short, wide viewport is found when the exact full
    // canvas is rejected. It is dispatcher-owned and free of SDK calls so the
    // sequence can be verified by plain tests.
    internal sealed class SizeSearch
    {
        // {widthRatio, heightRatio}. Full canvas first, then shapes that keep one
        // axis at full size, then uniform shrinking.
        internal static readonly double[,] Candidates =
        {
            { 1.00, 1.00 },
            { 1.00, 0.95 }, { 0.95, 1.00 },
            { 1.00, 0.90 }, { 0.90, 1.00 },
            { 0.90, 0.90 },
            { 0.85, 0.90 }, { 0.90, 0.85 },
            { 0.85, 0.85 },
            { 0.75, 0.75 }, { 0.65, 0.65 }, { 0.50, 0.50 },
            { 0.35, 0.35 }, { 0.25, 0.25 }
        };
        private const double ToleranceDip = 2.0;

        private string key;
        private double desiredWidth;
        private double desiredHeight;
        private int index;
        private int token;
        private bool pending;
        private bool settled;
        private bool exhausted;
        private int acceptedIndex = -1;
        private double acceptedWidthRatio = 1.0;
        private double acceptedHeightRatio = 1.0;
        private double requestWidth;
        private double requestHeight;
        private double settledWidth;
        private double settledHeight;

        public bool Settled { get { return settled; } }
        public bool Exhausted { get { return exhausted; } }
        public double Width { get { return settledWidth; } }
        public double Height { get { return settledHeight; } }
        public double RequestWidth { get { return requestWidth; } }
        public double RequestHeight { get { return requestHeight; } }
        public double AcceptedScale { get { return Math.Min(acceptedWidthRatio, acceptedHeightRatio); } }
        public int Attempt { get { return index; } }

        // Returns true when the game canvas or DPI changed and the search restarted.
        public bool SetTarget(string value, double canvasWidth, double canvasHeight)
        {
            if (key == value && desiredWidth == canvasWidth && desiredHeight == canvasHeight) return false;
            key = value;
            desiredWidth = Math.Max(1, canvasWidth);
            desiredHeight = Math.Max(1, canvasHeight);
            settled = false;
            exhausted = false;
            pending = false;
            settledWidth = settledHeight = 0;
            index = FirstIndex();
            ++token;
            return true;
        }

        private int FirstIndex()
        {
            return acceptedIndex >= 0 && acceptedIndex < Candidates.GetLength(0) ? acceptedIndex : 0;
        }

        public bool TryBegin(long now, out int request, out double width, out double height)
        {
            request = token;
            width = height = 0;
            if (key == null || pending || settled || exhausted) return false;
            if (index >= Candidates.GetLength(0)) { exhausted = true; return false; }
            width = Math.Max(1, Math.Round(desiredWidth * Candidates[index, 0], 3));
            height = Math.Max(1, Math.Round(desiredHeight * Candidates[index, 1], 3));
            requestWidth = width;
            requestHeight = height;
            pending = true;
            request = ++token;
            return true;
        }

        public bool IsCurrent(int request) { return request == token; }

        public void Complete(int request, bool success, double actualWidth, double actualHeight)
        {
            if (!IsCurrent(request)) return;
            pending = false;
            bool usable = actualWidth > 0 && actualHeight > 0;
            if (success && usable && Math.Abs(actualWidth - requestWidth) <= ToleranceDip &&
                Math.Abs(actualHeight - requestHeight) <= ToleranceDip)
            {
                Settle(requestWidth, requestHeight);
                Accept(index);
                return;
            }
            if (success && usable)
            {
                // The host accepted the request but clamped the window. Trust the
                // actual client size instead of pretending the request was applied.
                Settle(actualWidth, actualHeight);
                acceptedWidthRatio = actualWidth / desiredWidth;
                acceptedHeightRatio = actualHeight / desiredHeight;
                acceptedIndex = index;
                return;
            }
            ++index;
            if (index >= Candidates.GetLength(0)) exhausted = true;
        }

        private void Accept(int candidate)
        {
            acceptedIndex = candidate;
            acceptedWidthRatio = Candidates[candidate, 0];
            acceptedHeightRatio = Candidates[candidate, 1];
        }

        private void Settle(double width, double height)
        {
            settled = true;
            settledWidth = width;
            settledHeight = height;
        }

        public void Reset()
        {
            key = null;
            settled = false;
            exhausted = false;
            pending = false;
            settledWidth = settledHeight = 0;
            index = 0;
            ++token;
        }

        // Used after a long exhausted pause so a transient host failure can recover.
        public void RetryFromStart()
        {
            if (!exhausted) return;
            exhausted = false;
            index = FirstIndex();
        }
    }
}
