using System;
using System.Text;
using CS2Toolkit.GameBar;

internal static class ProtocolTests
{
    private static int failures;
    private static readonly long Now = 1800000000000;
    private static string State(string paths, string extra = "")
    {
        return "{\"schema\":1,\"session\":\"c1a4ac47-036b-4c39-852a-720302364001\",\"revision\":1,\"published_at_ms\":" + Now +
            ",\"valid_until_ms\":" + (Now + 2000) + ",\"enabled\":true,\"canvas\":{\"width\":1920,\"height\":1080},\"channels\":[{\"id\":\"kill\",\"visible\":true,\"opacity\":0.8,\"geometry\":[100,200,300,400],\"media\":{\"kind\":\"sequence\",\"paths\":" + paths + ",\"duration_ms\":1000,\"started_at_ms\":" + Now + "}}]" + extra + "}";
    }
    private static void Check(string name, bool expected, string json)
    {
        BridgeState state; string error;
        bool actual = Protocol.TryParse(Encoding.UTF8.GetBytes(json), Now, out state, out error);
        if (actual != expected) { Console.WriteLine("FAIL " + name + ": " + error); failures++; }
        else Console.WriteLine("PASS " + name);
    }
    public static int Main()
    {
        string asset = "assets/" + new string('a', 64) + "_12.png";
        string valid = State("[\"" + asset + "\"]");
        Check("valid sequence and geometry", true, valid);
        string scenePart = "{\"id\":\"part0\",\"visible\":true,\"opacity\":1,\"geometry\":[10,20,100,50],\"media\":{\"kind\":\"image\",\"paths\":[\"" + asset + "\"],\"duration_ms\":1000,\"started_at_ms\":" + Now + "}}";
        string scene = valid.Replace("\"schema\":1", "\"schema\":2").Replace("\"media\":", "\"parts\":[" + scenePart + "],\"media\":");
        Check("accept atomic kill scene", true, scene);
        Check("reject legacy scene masquerading as ordinary channel", false, scene.Replace("\"schema\":2", "\"schema\":1"));
        Check("reject duplicate scene part", false, scene.Replace("\"parts\":[" + scenePart + "]", "\"parts\":[" + scenePart + "," + scenePart + "]"));
        Check("reject scene part traversal", false, scene.Replace(scenePart, scenePart.Replace(asset,"assets/../bad.png")));
        Check("reject nested scene parts", false, scene.Replace(scenePart, scenePart.Replace("\"media\":", "\"parts\":[],\"media\":")));
        Check("reject traversal", false, State("[\"assets/../secret.png\"]"));
        Check("reject untrusted filename", false, State("[\"assets/x.png\"]"));
        Check("reject expired state", false, valid.Replace((Now + 2000).ToString(), (Now - 1).ToString()));
        Check("reject excessive lease", false, valid.Replace((Now + 2000).ToString(), (Now + 10000).ToString()));
        Check("reject invalid session", false, valid.Replace("c1a4ac47-036b-4c39-852a-720302364001", "bad"));
        Check("reject missing canvas", false, valid.Replace("\"canvas\"", "\"unused\""));
        Check("reject unknown channel", false, valid.Replace("\"kill\"", "\"other\""));
        Check("reject invalid opacity", false, valid.Replace("0.8", "1.2"));
        Check("reject negative geometry", false, valid.Replace("300,400", "-1,400"));
        Check("reject wrong schema", false, valid.Replace("\"schema\":1", "\"schema\":99"));
        Check("reject excessive frame count", false, State("[" + string.Join(",", new string[513]).Replace(",", "\"" + asset + "\",") + "\"" + asset + "\"]"));
        Check("reject oversized input", false, valid + new string(' ', 65536));
        Check("reject malformed JSON", false, "{");
        Check("accept disabled empty channels", true, valid.Replace("\"visible\":true", "\"visible\":false").Replace("\"enabled\":true", "\"enabled\":false"));
        string timed = valid.Replace("\"duration_ms\":1000", "\"duration_ms\":1000,\"frame_durations_ms\":[1000]");
        Check("accept per-frame timing", true, timed);
        Check("reject timing length mismatch", false, timed.Replace("[1000]", "[500,500]"));
        Check("reject zero frame timing", false, timed.Replace("[1000]", "[0]"));
        Check("reject excessive frame timing", false, timed.Replace("[1000]", "[30001]"));
        var sequence = new MediaState { Kind = "sequence", Paths = new[] { "a", "b" }, Duration = 100, FrameDurations = new[] { 10, 90 } };
        if (Protocol.FrameIndex(sequence, -1) != 0 || Protocol.FrameIndex(sequence, 9) != 0 || Protocol.FrameIndex(sequence, 10) != 1 || Protocol.FrameIndex(sequence, 500) != 1)
        { Console.WriteLine("FAIL cumulative GIF sampling"); failures++; }
        else Console.WriteLine("PASS cumulative GIF sampling");
        // The optional canvas origin enables the local kill viewport. Absent
        // origin must stay valid for older toolkit EXEs.
        string local = valid.Replace("\"height\":1080}", "\"height\":1080,\"origin\":[0,0]}");
        Check("accept canvas origin", true, local);
        Check("accept negative monitor origin", true, valid.Replace("\"height\":1080}", "\"height\":1080,\"origin\":[-1920,0]}"));
        Check("reject origin with wrong length", false, valid.Replace("\"height\":1080}", "\"height\":1080,\"origin\":[0]}"));
        Check("reject origin outside its range", false, valid.Replace("\"height\":1080}", "\"height\":1080,\"origin\":[70000,0]}"));
        var search = new SizeSearch();
        Require("search starts with a fresh target", search.SetTarget("2560x1440@1", 2560, 1440));
        int searchRequest; double requestWidth, requestHeight;
        Require("search requests the full canvas first", search.TryBegin(1000, out searchRequest, out requestWidth, out requestHeight));
        Require("search full request is the canvas", requestWidth == 2560 && requestHeight == 1440);
        Require("search does not overlap", !search.TryBegin(1001, out searchRequest, out requestWidth, out requestHeight));
        search.Complete(searchRequest, false, 640, 360);
        Require("failed full canvas advances", search.TryBegin(1100, out searchRequest, out requestWidth, out requestHeight));
        Require("second probe keeps full width at ninety-five percent height",
            Math.Abs(requestWidth - 2560) < .01 && Math.Abs(requestHeight - 1368) < .01);
        Require("stale completion cannot settle", !search.IsCurrent(searchRequest - 1));
        search.Complete(searchRequest, false, 640, 360);
        Require("third probe keeps full height at ninety-five percent width",
            search.TryBegin(1200, out searchRequest, out requestWidth, out requestHeight));
        Require("third probe size", Math.Abs(requestWidth - 2432) < .01 && Math.Abs(requestHeight - 1440) < .01);
        search.Complete(searchRequest, false, 640, 360);
        Require("fourth probe keeps full width at ninety percent height",
            search.TryBegin(1300, out searchRequest, out requestWidth, out requestHeight));
        Require("fourth probe size", Math.Abs(requestWidth - 2560) < .01 && Math.Abs(requestHeight - 1296) < .01);
        search.Complete(searchRequest, true, 2560, 1296);
        Require("accepted probe settles", search.Settled && Math.Abs(search.Width - 2560) < .01 && Math.Abs(search.Height - 1296) < .01);
        Require("settled search stops requesting", !search.TryBegin(1400, out searchRequest, out requestWidth, out requestHeight));
        Require("new canvas restarts from the accepted shape", search.SetTarget("1920x1080@1", 1920, 1080));
        Require("restarted search begins at full width, ninety percent height",
            search.TryBegin(1500, out searchRequest, out requestWidth, out requestHeight));
        Require("restarted probe size", Math.Abs(requestWidth - 1920) < .01 && Math.Abs(requestHeight - 972) < .01);
        search.Reset();
        var clamped = new SizeSearch();
        Require("clamped search target", clamped.SetTarget("k", 2560, 1440));
        Require("clamped search begins", clamped.TryBegin(1000, out searchRequest, out requestWidth, out requestHeight));
        clamped.Complete(searchRequest, true, 1600, 900);
        Require("host-clamped size is trusted", clamped.Settled && clamped.Width == 1600 && clamped.Height == 900);
        Require("clamped size stops further requests", !clamped.TryBegin(1100, out searchRequest, out requestWidth, out requestHeight));
        var exhausted = new SizeSearch();
        Require("exhausted search target", exhausted.SetTarget("k", 2560, 1440));
        for (int attempt = 0; attempt < SizeSearch.Candidates.GetLength(0); attempt++)
        {
            if (!exhausted.TryBegin(1000 + attempt*10, out searchRequest, out requestWidth, out requestHeight)) break;
            exhausted.Complete(searchRequest, false, 0, 0);
        }
        Require("rejected ladder exhausts", exhausted.Exhausted && !exhausted.Settled);
        // Local kill viewport mapping: physical game pixels -> widget DIP.
        var placed = KillPlacement.Compute(0, 0, 1000, 800, 120, 120, 0, 0, 1920, 1080, 1);
        Require("placement keeps configured size and position",
            placed.Left == 1000 && placed.Top == 800 && placed.Width == 120 && placed.Height == 120 && !placed.Clamped);
        placed = KillPlacement.Compute(0, 0, 1000, 800, 120, 120, 700, 500, 1200, 800, 1);
        Require("smaller viewport does not shrink the icon", placed.Width == 120 && placed.Height == 120);
        Require("smaller viewport only offsets the origin", placed.Left == 300 && placed.Top == 300 && !placed.Clamped);
        placed = KillPlacement.Compute(0, 0, 2000, 1600, 240, 240, 500, 400, 2560, 1440, 2);
        Require("high DPI converts physical pixels to DIP",
            placed.Left == 500 && placed.Top == 400 && placed.Width == 120 && placed.Height == 120);
        placed = KillPlacement.Compute(-1920, 0, 100, 100, 120, 120, -1920, 0, 1920, 1080, 1);
        Require("negative monitor origin keeps relative position", placed.Left == 100 && placed.Top == 100 && !placed.Clamped);
        placed = KillPlacement.Compute(0, 0, 1900, 1000, 120, 120, 0, 0, 1920, 1080, 1);
        Require("outside viewport clamps position but keeps size",
            placed.Clamped && placed.Left == 1800 && placed.Top == 960 && placed.Width == 120 && placed.Height == 120);
        placed = KillPlacement.Compute(0, 0, -50, -50, 120, 120, 0, 0, 1920, 1080, 1);
        Require("negative position clamps into the viewport", placed.Clamped && placed.Left == 0 && placed.Top == 0);
        placed = KillPlacement.Compute(0, 0, 0, 0, 400, 300, 0, 0, 320, 200, 1);
        Require("oversized icon is not scaled",
            placed.Clamped && placed.Left == 0 && placed.Top == 0 && placed.Width == 400 && placed.Height == 300);
        var resize = new ResizeGate();
        resize.SetTarget("1920x1080@1", 1920, 1080);
        int request;
        Require("resize initially unconfirmed", !resize.IsConfirmed(1920, 1080));
        Require("resize begins once", resize.TryBegin(1000, 640, 360, out request));
        int firstRequest = request;
        Require("resize does not overlap same target", !resize.TryBegin(1100, 640, 360, out request));
        resize.Complete(firstRequest, false, 1200);
        Require("false SDK result never confirms matching bounds", !resize.IsConfirmed(1920, 1080));
        Require("failed resize waits one second", !resize.TryBegin(2199, 640, 360, out request));
        Require("failed resize retries after one second", resize.TryBegin(2200, 640, 360, out request));
        resize.Complete(request, true, 2250);
        Require("successful SDK result requires actual bounds", !resize.IsConfirmed(640, 360));
        Require("matching actual bounds confirms resize", resize.IsConfirmed(1920, 1080));
        Require("confirmed resize is not repeated", !resize.TryBegin(4000, 1920, 1080, out request));
        Require("user resize invalidates readiness", !resize.IsConfirmed(1280, 720));
        Require("mismatched bounds trigger retry", resize.TryBegin(4000, 1280, 720, out request));
        int oldRequest = request;
        resize.SetTarget("2560x1440@2", 1280, 720);
        Require("DPI change resets confirmation", !resize.IsConfirmed(1280, 720));
        Require("new target can request immediately", resize.TryBegin(4001, 1280, 720, out request));
        resize.Complete(oldRequest, true, 4002);
        Require("stale async request cannot confirm new target", !resize.IsConfirmed(1280, 720));
        resize.Complete(request, true, 4003);
        Require("new target confirms on its own success", resize.IsConfirmed(1280, 720));
        Console.WriteLine(failures == 0 ? "All protocol checks passed." : failures + " failures.");
        return failures == 0 ? 0 : 1;
    }
    private static void Require(string name, bool condition)
    {
        Console.WriteLine((condition ? "PASS " : "FAIL ") + name);
        if (!condition) failures++;
    }
}
