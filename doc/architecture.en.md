# How Bevy and Tauri share a window

English · [中文](architecture.md)

This example puts a native 3D scene and HTML controls in one desktop window. Tauri owns the window, event loop, and WebView. Bevy renders the scene to the window’s native surface. React handles the form, greeting, and frame-rate display. A window handle connects Bevy to the surface, Tauri drives frame updates, and Tauri commands connect React to Rust.

## From startup to the first frame

1. The [Rust entry point](../src-tauri/src/main.rs) reads the command-line arguments. It starts the Bevy example by default. Passing `--use-wgpu` selects the standalone wgpu example.
2. The [Bevy example](../src-tauri/src/bevy.rs) creates a Bevy app, registers the scene’s startup system, and gives [TauriPlugin](../src-tauri/src/tauri_plugin.rs) a function that builds the Tauri app. The plugin supplies Bevy’s runner so Tauri can drive the event loop.
3. When Tauri emits its Ready event, the plugin gets the main window’s native handle, binds Bevy’s primary window to it, and initializes Bevy’s default plugins. Disabling `WinitPlugin` prevents Bevy from creating a second window and event loop.
4. On the first update, the startup system creates the camera, lights, and animated entities. Animation curves control their translation and rotation. Subsequent updates advance the animation and render the scene. When the window size or scale factor changes, the plugin updates Bevy’s window state.

## How input reaches Rust and returns to React

A user types a name in the WebView and submits the form by clicking the button or pressing Enter. The [React component](../src/App.tsx) calls `invoke("greet", { name })`. Tauri passes the name to the Rust command, which returns the greeting that React displays. The frame-rate display uses the same IPC mechanism. The plugin records the average frame rate, and React calls `get_average_frame_rate` once per second to read it. The scene advances independently of that polling interval.

## How each platform overlays the UI

- **Windows** layers a native transparent WebView above the scene. The WebView receives form input.
- **macOS** places the transparent WebView above the Metal layer that wgpu adds. AppKit processes events continuously, Bevy updates at up to 60 Hz, and WebKit handles page loads and input between frames.
- **Linux** uses a [WebKit snapshot compositor](../src-tauri/src/linux_overlay.rs). It captures the transparent page asynchronously, converts Cairo’s premultiplied ARGB pixels to straight-alpha RGBA, and draws the result as a full-window Bevy UI texture. The original WebView continues to handle input and IPC. The compositor requests up to about 30 snapshots per second, keeps at most one request in flight, and skips the upload when the pixels are unchanged. The texture resizes with the window. CPU readback and upload costs grow with the pixel count.

## The standalone wgpu example

The [wgpu example](../src-tauri/src/wgpu.rs) creates a GPU surface for the Tauri window, configures the device and render pipeline, and draws a triangle with embedded WGSL shaders. It shows how to manage rendering resources directly without Bevy’s scene or entity component system. The Linux snapshot compositor belongs to the default Bevy example.

## How CI verifies the desktop output

The [desktop workflow](../.github/workflows/desktop-smoke.yml) builds the frontend, runs the Python and Rust unit tests, and builds an executable with embedded web assets using the `custom-protocol` and `ci-smoke` features. It launches the default Bevy example and uses operating-system input to type, click, press Enter, and resize the window. Desktop screenshots verify that the React logo and Bevy cube are visible together and that the cube moves between frames. When a check fails, the screenshots, application log, and probe reports help trace the failure to rendering, input, or IPC. [Local test instructions and runner requirements](../scripts/README.md)
