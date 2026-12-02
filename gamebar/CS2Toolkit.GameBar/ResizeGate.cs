using System;

namespace CS2Toolkit.GameBar
{
    // Dispatcher-owned state, separated from the Game Bar API for deterministic checks.
    internal sealed class ResizeGate
    {
        private string key;
        private double width;
        private double height;
        private bool accepted;
        private bool pending;
        private int token;
        private long retryAt;

        public bool SetTarget(string value, double requestedWidth, double requestedHeight)
        {
            if (key == value && width == requestedWidth && height == requestedHeight) return false;
            key = value; width = requestedWidth; height = requestedHeight;
            accepted = false; pending = false; retryAt = 0; ++token;
            return true;
        }

        public bool IsConfirmed(double actualWidth, double actualHeight)
        {
            return key != null && accepted && !pending && !double.IsNaN(actualWidth) && !double.IsNaN(actualHeight) &&
                Math.Abs(actualWidth - width) <= 1 && Math.Abs(actualHeight - height) <= 1;
        }

        public bool TryBegin(long now, double actualWidth, double actualHeight, out int request)
        {
            request = token;
            if (key == null || pending || now < retryAt || IsConfirmed(actualWidth, actualHeight)) return false;
            pending = true; accepted = false; retryAt = now + 1000;
            request = ++token;
            return true;
        }

        public bool IsCurrent(int request) { return request == token; }

        public void Complete(int request, bool success, long now)
        {
            if (!IsCurrent(request)) return;
            pending = false; accepted = success;
            retryAt = Math.Max(retryAt, now + 1000);
        }

        public void Reset()
        {
            key = null; accepted = false; pending = false; retryAt = 0; ++token;
        }
    }
}
