# Bevy + Tauri 的实现思路

中文 · [English](architecture.en.md)

这个示例把原生 3D 场景和 HTML 控件放进同一个桌面窗口。Tauri 管理窗口、事件循环和 WebView，Bevy 把场景画到窗口的原生渲染表面。React 负责表单、问候消息和帧率显示。三者通过窗口句柄、帧更新和 Tauri 命令连接起来。

## 从启动到第一帧

1. [Rust 入口](../src-tauri/src/main.rs)读取启动参数。默认进入 Bevy 示例，传入 `--use-wgpu` 则进入独立的 wgpu 示例。
2. [Bevy 示例](../src-tauri/src/bevy.rs)创建 App，注册场景启动系统，并把创建 Tauri 应用的逻辑交给 [TauriPlugin](../src-tauri/src/tauri_plugin.rs)。插件接管 Bevy 的 runner，让 Tauri 驱动事件循环。
3. Tauri 发出 Ready 事件后，插件取得主窗口的原生句柄，绑定 Bevy 主窗口并初始化默认插件。禁用 `WinitPlugin` 可避免 Bevy 再创建一个窗口和事件循环。
4. Bevy 首次更新时，启动系统创建相机、光源和动画实体。动画曲线驱动实体的平移和旋转。后续更新推进动画并渲染，窗口尺寸或缩放因子变化时，插件同步 Bevy 的窗口信息。

## 一次输入如何往返

用户在 WebView 中输入名字，用鼠标或回车提交表单。[React 组件](../src/App.tsx)调用 `invoke("greet", { name })`；Tauri 将参数交给 Rust 命令，React 收到返回字符串后更新页面。帧率沿同一条 IPC 路径传递：插件记录平均帧率，React 每秒调用一次 `get_average_frame_rate` 读取它。场景更新频率与页面轮询频率彼此独立。

## 三个平台如何叠加画面

- **Windows** 使用原生透明 WebView 叠加在场景上，WebView 接收表单输入。
- **macOS** 将透明 WebView 放在 wgpu 添加的 Metal 图层之上。AppKit 持续处理事件，Bevy 以最高 60 Hz 更新，WebKit 在两帧之间处理加载和输入。
- **Linux** 通过 [WebKit 快照合成器](../src-tauri/src/linux_overlay.rs)异步抓取透明页面，将 Cairo 的预乘 ARGB 转换为直通 alpha 的 RGBA，再作为 Bevy 全窗口 UI 纹理绘制。原 WebView 继续处理输入和 IPC。快照上限约为每秒 30 次，同时最多一个请求；像素未变化时跳过上传。窗口大小变化时同步调整纹理。这个路径的 CPU 读回和上传成本随像素数增加。

## 独立的 wgpu 示例

[wgpu 示例](../src-tauri/src/wgpu.rs)直接为 Tauri 窗口建立 GPU surface，配置设备和渲染管线，用内嵌 WGSL 着色器绘制三角形。它展示了跳过 Bevy 场景与 ECS 后，如何直接管理渲染资源。Linux 的 Bevy UI 快照合成只用于默认示例。

## 如何验证最终画面

[桌面 CI](../.github/workflows/desktop-smoke.yml)先构建前端并运行 Python 和 Rust 单元测试，再启用 `custom-protocol` 和 `ci-smoke` 构建包含页面资源的可执行文件。测试启动默认 Bevy 示例，通过操作系统输入文字、点击按钮、按回车并调整窗口大小。桌面截图用于检查 React 标志和 Bevy 方块能否同时看见，以及方块是否随时间移动。排查失败时可以结合截图、应用日志和探针报告判断问题出在渲染、输入还是 IPC。[本地复现步骤及 runner 要求](../scripts/README.md)
