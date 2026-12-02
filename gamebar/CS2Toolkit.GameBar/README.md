# CS2 工具箱 · 击杀图标

Independent UWP widget hosted by Xbox Game Bar. No injection, network listener, GSI receiver, audio playback, or full-trust process. The existing toolkit remains the producer. This widget renders the kill-icon channel in a local, negotiated viewport; flash and MVP stay on the toolkit's Qt windows.

Build with Visual Studio 2022 Build Tools, `Microsoft.VisualStudio.Workload.UniversalBuildTools`, and Windows SDK 10.0.26100.0. Use full-framework MSBuild from Visual Studio, not `dotnet build`:

```powershell
$env:TEMP = 'E:\CS2Toolkit-BuildTools\Temp'
$env:TMP = $env:TEMP
$env:NUGET_PACKAGES = 'E:\CS2Toolkit-BuildTools\NuGet'
$buildRoot = 'E:\CS2Toolkit-BuildTools\GameBarBuild'
$configuration = 'Release' # Debug uses CoreCLR; Release uses .NET Native.
& 'E:\CS2Toolkit-BuildTools\VS2022\MSBuild\Current\Bin\MSBuild.exe' .\CS2Toolkit.GameBar.csproj `
  /restore /t:Build /p:Platform=x64 "/p:Configuration=$configuration" `
  /p:GenerateAppxPackageOnBuild=true /p:AppxPackageSigningEnabled=false `
  "/p:BaseIntermediateOutputPath=$buildRoot\obj\$configuration\" `
  "/p:MSBuildProjectExtensionsPath=$buildRoot\obj\$configuration\" `
  "/p:OutputPath=$buildRoot\bin\$configuration\" `
  "/p:AppxPackageDir=$buildRoot\packages\$configuration\"
```

Create the temporary directory before building. Output is an unsigned `.msix`; local signing/trust and package installation are separate operations. No certificates are stored in this project. Release x64 requires Microsoft.NET.Native.Framework.2.2, Microsoft.NET.Native.Runtime.2.2 and Microsoft.VCLibs.140.00; matching dependency packages are emitted under the package's `Dependencies\x64`. Debug additionally uses CoreRuntime/CoreFramework.Debug and VCLibs.Debug. Protocol and resize validation tests run with `Tests\Test-Protocol.ps1` using the Windows .NET Framework compiler.

Run `Tests\Test-Manifest.ps1` before packaging. It checks every COM interface registration against the SDK 7.3.2511061 `Private.winmd` GuidAttribute values and rejects duplicate interface names/IIDs. That SDK's readme registration example differs from its metadata for ActivityHost, Host10 and NotificationHost; this project's manifest follows the actual metadata.

Press **Win + G → 小组件菜单 → CS2 工具箱 · 击杀图标 → 固定**, then enable Game Bar mouse click-through. These settings belong to the user. The instructions panel only appears while Game Bar is in the foreground. Actual exclusive fullscreen rendering must be checked in the target game; compilation alone does not establish that result.

Protocol schemas 1 and 2 live in the widget's `LocalState\ToolkitBridge`: atomically published `state.json`, `assets\`, and atomic `consumer.json` feedback. State is bounded to 64 KiB, three channel records, 512 frames per sequence, and 512 preload paths. Schema 2 optionally carries up to four independent kill HUD parts; this product only delegates the kill channel. A lease lasts at most 2.5 seconds. Feedback includes `session`, `ready`, `pinned`, `click_through`, and `applied_revision`; missing/invalid assets make `ready=false` until recovered. Readiness also requires a successfully negotiated window size. With a `canvas.origin` present, the widget searches downward from the game canvas until `TryResizeWindowAsync` succeeds, settles on the actual client size, and maps game physical coordinates into that local window (clamping icons that would fall outside). Without `origin`, older producers keep the full-canvas contract: actual window dimensions must match the physical canvas divided by the display's DPI scale, retrying at most once per second.

Images and PNG/JPEG sequences are supported. Optional sequence `frame_durations_ms` must match the path count, contain positive values, sum to `duration_ms`, and total at most 30 seconds. GIF input renders its first frame; the producer exports animated GIFs to timed PNG sequences. MP4/WebM uses a muted native `MediaElement`, seeks to the event elapsed time, and reports `ready=false` with `unsupported_video` if Windows cannot decode that file. Encoded video files are limited to 32 MiB. Decoded image cache estimates are bounded to 64 MiB, excluding transient decoder allocations, native video, and XAML/GPU overhead.
