using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Windows.Graphics.Imaging;
using Windows.Storage;
using Windows.UI.Xaml.Media;
using Windows.UI.Xaml.Media.Imaging;

namespace CS2Toolkit.GameBar
{
    // Accessed on the XAML dispatcher. Decoder work is asynchronous; one decode is in flight.
    internal sealed class ImageCache
    {
        private sealed class Entry { public ImageSource Source; public long Bytes; public long Used; }
        private const long Budget = 64L * 1024 * 1024;
        private readonly Dictionary<string, Entry> entries = new Dictionary<string, Entry>(StringComparer.Ordinal);
        private readonly SemaphoreSlim gate = new SemaphoreSlim(1, 1);
        private readonly string directory;
        private readonly Func<HashSet<string>> protectedPaths;
        private long bytes;
        private long clock;
        public ImageCache(string directory, Func<HashSet<string>> protectedPaths) { this.directory = directory; this.protectedPaths = protectedPaths; }

        public async Task<ImageSource> GetAsync(string path)
        {
            if (!Protocol.IsSafeAsset(path)) throw new InvalidOperationException("invalid_asset");
            await gate.WaitAsync();
            try
            {
                Entry existing;
                if (entries.TryGetValue(path, out existing)) { existing.Used = ++clock; return existing.Source; }
                var file = await StorageFile.GetFileFromPathAsync(System.IO.Path.Combine(directory, path.Replace('/', '\\')));
                using (var stream = await file.OpenReadAsync())
                {
                    // Encoded file bound also prevents arbitrary large malformed image inputs.
                    if (stream.Size > 32UL * 1024 * 1024) throw new InvalidOperationException("asset_size");
                    var decoder = await BitmapDecoder.CreateAsync(stream);
                    long estimate = (long)decoder.PixelWidth * decoder.PixelHeight * 4;
                    if (decoder.PixelWidth == 0 || decoder.PixelHeight == 0 || decoder.PixelWidth > 8192 || decoder.PixelHeight > 8192 || estimate > Budget)
                        throw new InvalidOperationException("asset_dimensions");
                    var pinned = protectedPaths();
                    while (bytes + estimate > Budget)
                    {
                        var candidate = entries.Where(p => !pinned.Contains(p.Key)).OrderBy(p => p.Value.Used).FirstOrDefault();
                        if (candidate.Key == null) throw new InvalidOperationException("cache_full");
                        bytes -= candidate.Value.Bytes;
                        entries.Remove(candidate.Key);
                    }
                    // Decode exactly the first frame. Animated formats are exported as bounded sequences.
                    using (var bitmap = await decoder.GetSoftwareBitmapAsync(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Premultiplied))
                    {
                        var source = new SoftwareBitmapSource();
                        await source.SetBitmapAsync(bitmap);
                        entries.Add(path, new Entry { Source = source, Bytes = estimate, Used = ++clock });
                        bytes += estimate;
                        return source;
                    }
                }
            }
            finally { gate.Release(); }
        }
    }
}
