using System;
using System.IO;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text.RegularExpressions;
using System.Collections.Generic;

namespace CS2Toolkit.GameBar
{
    [DataContract]
    public sealed class BridgeState
    {
        [DataMember(Name = "schema", IsRequired = true)] public int Schema;
        [DataMember(Name = "session", IsRequired = true)] public string Session;
        [DataMember(Name = "revision", IsRequired = true)] public long Revision;
        [DataMember(Name = "published_at_ms", IsRequired = true)] public long PublishedAt;
        [DataMember(Name = "valid_until_ms", IsRequired = true)] public long ValidUntil;
        [DataMember(Name = "enabled", IsRequired = true)] public bool Enabled;
        [DataMember(Name = "canvas", IsRequired = true)] public CanvasSize Canvas;
        [DataMember(Name = "preload")] public string[] Preload;
        [DataMember(Name = "channels", IsRequired = true)] public ChannelState[] Channels;
    }
    [DataContract]
    public sealed class CanvasSize
    {
        [DataMember(Name = "width", IsRequired = true)] public int Width;
        [DataMember(Name = "height", IsRequired = true)] public int Height;
        // Physical-pixel screen origin of the game client area. Present states use
        // the local kill viewport; states from older toolkits omit it and keep the
        // legacy full-canvas behaviour.
        [DataMember(Name = "origin", EmitDefaultValue = false)] public int[] Origin;
    }
    [DataContract]
    public sealed class ChannelState
    {
        [DataMember(Name = "id", IsRequired = true)] public string Id;
        [DataMember(Name = "visible", IsRequired = true)] public bool Visible;
        [DataMember(Name = "opacity", IsRequired = true)] public double Opacity;
        [DataMember(Name = "geometry", IsRequired = true)] public double[] Geometry;
        [DataMember(Name = "media")] public MediaState Media;
        [DataMember(Name = "parts", EmitDefaultValue = false)] public ChannelState[] Parts;
    }
    [DataContract]
    public sealed class MediaState
    {
        [DataMember(Name = "kind", IsRequired = true)] public string Kind;
        [DataMember(Name = "paths", IsRequired = true)] public string[] Paths;
        [DataMember(Name = "duration_ms", IsRequired = true)] public long Duration;
        [DataMember(Name = "started_at_ms", IsRequired = true)] public long StartedAt;
        [DataMember(Name = "frame_durations_ms")] public int[] FrameDurations;
    }
    [DataContract]
    public sealed class ConsumerState
    {
        [DataMember(Name = "schema")] public int Schema = 1;
        [DataMember(Name = "session")] public string Session;
        [DataMember(Name = "updated_at_ms")] public long UpdatedAt;
        [DataMember(Name = "pinned")] public bool Pinned;
        [DataMember(Name = "click_through")] public bool ClickThrough;
        [DataMember(Name = "ready")] public bool Ready;
        [DataMember(Name = "error")] public string Error;
        [DataMember(Name = "applied_revision")] public long AppliedRevision = -1;
    }

    public static class Protocol
    {
        public const int MaxStateBytes = 65536;
        public const int MaxFrames = 512;
        public const long MaxLeaseMilliseconds = 2500;
        private static readonly Regex AssetName = new Regex(@"\Aassets/[a-fA-F0-9]{64}(?:_[0-9]{1,6})?\.(?:png|jpg|jpeg|gif|mp4|webm)\z", RegexOptions.CultureInvariant);
        public static bool IsSafeAsset(string path) { return path != null && AssetName.IsMatch(path); }
        public static long NowMilliseconds { get { return (long)(DateTime.UtcNow - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalMilliseconds; } }
        private static bool Finite(double n) { return !double.IsInfinity(n) && !double.IsNaN(n); }

        public static int FrameIndex(MediaState media, long elapsed)
        {
            elapsed = Math.Max(0, Math.Min(media.Duration - 1, elapsed));
            if (media.Kind != "sequence") return 0;
            if (media.FrameDurations == null) return Math.Min(media.Paths.Length - 1, (int)(elapsed * media.Paths.Length / media.Duration));
            long cumulative = 0;
            for (int i = 0; i < media.FrameDurations.Length; i++) { cumulative += media.FrameDurations[i]; if (elapsed < cumulative) return i; }
            return media.Paths.Length - 1;
        }

        public static bool TryParse(byte[] bytes, long now, out BridgeState state, out string error)
        {
            state = null;
            error = "invalid_state";
            if (bytes == null || bytes.Length == 0 || bytes.Length > MaxStateBytes) { error = "state_size"; return false; }
            try
            {
                var serializer = new DataContractJsonSerializer(typeof(BridgeState), new DataContractJsonSerializerSettings { MaxItemsInObjectGraph = 8192 });
                using (var stream = new MemoryStream(bytes)) state = (BridgeState)serializer.ReadObject(stream);
                Guid session;
                if (state == null || (state.Schema != 1 && state.Schema != 2) || !Guid.TryParseExact(state.Session, "D", out session) || state.Revision < 0) return false;
                if (state.PublishedAt < 0 || state.PublishedAt > now + 1000 || state.ValidUntil <= now || state.ValidUntil <= state.PublishedAt || state.ValidUntil - state.PublishedAt > MaxLeaseMilliseconds)
                { error = "state_expired"; return false; }
                if (state.Canvas == null || state.Canvas.Width < 1 || state.Canvas.Height < 1 || state.Canvas.Width > 16384 || state.Canvas.Height > 16384) return false;
                if (state.Canvas.Origin != null)
                {
                    if (state.Canvas.Origin.Length != 2) return false;
                    foreach (int coordinate in state.Canvas.Origin)
                        if (coordinate < -65536 || coordinate > 65536) return false;
                }
                if (state.Channels == null || state.Channels.Length > 3) return false;
                var ids = new HashSet<string>(StringComparer.Ordinal);
                foreach (var channel in state.Channels)
                {
                    if (channel == null || (channel.Id != "flash" && channel.Id != "kill" && channel.Id != "mvp") || !ids.Add(channel.Id)) return false;
                    if (!Finite(channel.Opacity) || channel.Opacity < 0 || channel.Opacity > 1 || channel.Geometry == null || channel.Geometry.Length != 4) return false;
                    foreach (double n in channel.Geometry) if (!Finite(n) || Math.Abs(n) > 65536) return false;
                    if (channel.Geometry[2] <= 0 || channel.Geometry[3] <= 0) return false;
                    if (channel.Parts != null)
                    {
                        if (state.Schema != 2 || channel.Id != "kill" || channel.Parts.Length < 1 || channel.Parts.Length > 4) return false;
                        var partIds = new HashSet<string>(StringComparer.Ordinal);
                        foreach (var part in channel.Parts)
                            if (!ValidPart(part, now) || !partIds.Add(part.Id)) return false;
                    }
                    if (!channel.Visible) continue;
                    var media = channel.Media;
                    if (media == null || media.Paths == null || media.Paths.Length == 0 || media.Paths.Length > MaxFrames || media.Duration < 1 || media.Duration > 600000 || media.StartedAt < 0 || media.StartedAt > now + 1000) return false;
                    if (media.Kind != "image" && media.Kind != "sequence" && media.Kind != "gif" && media.Kind != "video") return false;
                    if (media.Kind != "sequence" && media.Paths.Length != 1) return false;
                    if (media.FrameDurations != null)
                    {
                        if (media.Kind != "sequence" || media.FrameDurations.Length != media.Paths.Length) return false;
                        long total = 0;
                        foreach (int delay in media.FrameDurations) { if (delay <= 0 || delay > 30000) return false; total += delay; }
                        if (total > 30000 || total != media.Duration) return false;
                    }
                    foreach (string path in media.Paths) if (!IsSafeAsset(path)) return false;
                    string ext = Path.GetExtension(media.Paths[0]);
                    if (media.Kind == "video" && ext != ".mp4" && ext != ".webm") return false;
                    if (media.Kind != "video") foreach (string path in media.Paths) if (path.EndsWith(".mp4", StringComparison.Ordinal) || path.EndsWith(".webm", StringComparison.Ordinal)) return false;
                }
                if (state.Preload == null) state.Preload = new string[0];
                if (state.Preload.Length > MaxFrames) return false;
                foreach (string path in state.Preload) if (!IsSafeAsset(path)) return false;
                error = "";
                return true;
            }
            catch (Exception) { state = null; return false; }
        }

        private static bool ValidPart(ChannelState part, long now)
        {
            if (part == null || part.Parts != null || part.Id == null ||
                !Regex.IsMatch(part.Id, @"\Apart[0-3]\z", RegexOptions.CultureInvariant) ||
                !Finite(part.Opacity) || part.Opacity < 0 || part.Opacity > 1 ||
                part.Geometry == null || part.Geometry.Length != 4) return false;
            foreach (double coordinate in part.Geometry) if (!Finite(coordinate) || Math.Abs(coordinate) > 65536) return false;
            if (part.Geometry[2] <= 0 || part.Geometry[3] <= 0) return false;
            var media = part.Media;
            if (media == null || (media.Kind != "image" && media.Kind != "sequence") ||
                media.Paths == null || media.Paths.Length < 1 || media.Paths.Length > MaxFrames ||
                media.Duration < 1 || media.Duration > 30000 || media.StartedAt < 0 || media.StartedAt > now + 1000) return false;
            if (media.Kind == "image" && media.Paths.Length != 1) return false;
            foreach (string path in media.Paths)
                if (!IsSafeAsset(path) || path.EndsWith(".mp4", StringComparison.Ordinal) || path.EndsWith(".webm", StringComparison.Ordinal)) return false;
            if (media.FrameDurations != null)
            {
                if (media.Kind != "sequence" || media.FrameDurations.Length != media.Paths.Length) return false;
                long total = 0;
                foreach (int delay in media.FrameDurations) { if (delay <= 0 || delay > 30000) return false; total += delay; }
                if (total != media.Duration) return false;
            }
            return true;
        }
    }
}
