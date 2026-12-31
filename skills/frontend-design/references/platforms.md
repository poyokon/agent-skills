# 四端平台规范与三类技术栈适配指南

平台适配器 ID 统一去版本号，具体目标系统版本记录在 `.design/design.lock.json` 的元数据中，避免系统升级破坏目录与路径。

## 一、四端统一骨架（共享令牌命名空间）

- **四层表面深度**：`L0 画布底板` → `L1 结构容器/侧栏` → `L2 内容卡片/面板` → `L3 瞬态浮层（Popover / Modal / Toast）`。
- **语义色彩契约**：`bg.canvas / bg.surface / bg.elevated`、`fg.primary / fg.secondary / fg.muted`、`border.subtle / border.strong`、`accent.primary`、`status.success / warning / danger / info`。单一主强调色面积占比 ≤ 10%。
- **动效物理**：微反馈 `80–150ms`，面板/抽屉切换 `180–260ms`，禁止阻断操作的 > 400ms 装饰动画；始终响应 `prefers-reduced-motion`。

## 二、六类平台适配器速查

| Platform ID | 适用形态与视口基准 | 导航与密度范式 | 平台材质、原生边界与克制要点 |
| --- | --- | --- | --- |
| **`web-modern`** | 桌面与响应式 Web（基准 `1280–1440px`，兼容 `375–1920px`） | 文档/门户顶栏 ≤ 6 项；工作台用可折叠左侧栏（`220–260px`）+ 面包屑 + `⌘K/Ctrl+K` | 克制中性画布 + 1px 发丝边框 + 等宽数字（`tabular-nums`）；尊重浏览器前进后退、URL 态与文本选中；不伪造系统红绿灯 |
| **`plugin-host`** | 浏览器 Side Panel（`~360px`，底线 `300px`）、Popup（≤ `400×600px`）、IDE Webview 与宿主插件（`240–320px` 窄栏到 `1440px` 宽屏） | 零深层导航；顶部 Segmented/Tab ≤ 3 项；窄屏自动退化为单栏，按**实际容器宽度**切栏 | **强制宿主融色**：继承宿主主题变量，禁止写死浅/深背景；不劫持宿主快捷键；面板随时可能重建，必须持久化未提交草稿 |
| **`macos-native`** | macOS 桌面应用（`1024×640` 至 4K 多窗/分屏） | 全高侧栏 + 统一标题工具栏 + 原生菜单栏 + 快捷键提示 | 遵循最新动态折射材质（Liquid Glass 含 Clear/Tinted 透明度区间）与同心圆角；折射材质**仅限控制/导航浮层**，严禁用于内容区与玻璃叠加；预留底部滚动边距并支持降低透明度回退 |
| **`win-fluent2`** | Windows 桌面生产力软件（`1024×640` 至高分屏） | `NavigationView` 左侧栏 + 融合标题栏（保留原生 Snap Layouts 热区） | **Mica / Mica Alt** 仅用于长驻窗口底板，**Acrylic** 仅用于瞬态轻关闭浮层，严禁互换；4px 栅格，密集桌面工具启用 Compact 尺寸；圆角严格分层（窗口 8px / 控件 4px / 表格单元格 0px） |
| **`ios-native`** | iPhone / iPad 原生与跨端 App（`375–430pt` 单列优先） | 底部 Tab Bar（3–5 项浮岛胶囊）+ 顶部栈返回；拇指热区在下 1/3 | 触控热区 ≥ `44×44pt`，间距 ≥ 8pt；遵守 Safe Area、键盘避让与 Dynamic Type 缩放；控制浮层遵循 Liquid Glass Tinted 可读性底线 |
| **`android-m3e`** | Android 原生与大屏/折叠屏 App（Compose / Material 3 Expressive） | 底部 Navigation Bar / 大屏 Navigation Rail 自适应 Scaffold | 区分 `Expressive`（仅限主 CTA 与关键状态切换）与 `Standard`（数据列表与生产力表单）两套动效方案；触控热区 ≥ `48×48dp`；遵循系统返回手势与色阶对比度 |

## 三、三类技术栈适配模式（Stack Adapters）

为避免设计体系绑定单一 Web 框架，`.design/tokens.json` 作为单一语义真理源，按项目的 `stack_adapter` 落地：

### 1. `web-css`（Web / CSS Variables / Tailwind）
- **令牌编译**：将 `.design/tokens.json` 编译为 CSS 自定义属性（如 `--bg-canvas`、`--fg-primary`、`--accent-primary`、`--radius-control`），浅/深主题通过根属性或 `prefers-color-scheme` 切换。
- **防漂移锁定**：在样式框架中清空或禁用业务层对原始色板和散乱圆角/间距的直接调用，仅暴露语义令牌。
- **静态检查（Gate 2）**：配合 Stylelint / ESLint 拦截令牌文件外的裸 Hex/RGB/HSL 色值、重复选择器与媒体查询顺序倒置。

### 2. `host-theme`（宿主插件 / IDE Webview / 跨端非 DOM 框架）
适用于无法使用标准 CSS/Tailwind、必须继承宿主主题对象或宿主 CSS 变量的插件/跨端应用：
- **派生主题令牌**：以宿主注入的主题色板（如宿主 `PluginTheme` 或 `--vscode-*` 变量）作为输入，通过单一 `tokens` 模块派生语义令牌（包含 `surface`、`fg`、`border`、`accent`、`accentSoft`、`status`、`font`、`space`、`radius`、`stroke` 与统一顶栏高度等骨架尺寸）。
- **对比度自动回退**：在令牌模块内置 WCAG ≥ 4.5:1 的前景色自动计算函数，确保任意自定义主题或高亮表面下文字与图标可读。
- **受控原语与双向棘轮（Gate 2）**：在仓库静态/AST 不变量测试中校验：
  1. `.design/tokens.json` 与代码令牌模块的键名、数值、骨架高度及受控原语导出 1:1 对齐；
  2. 禁止业务目录新增脱离令牌模块的裸色值（存量历史文件用精确基线封顶，超限失败、清零收紧）；
  3. 禁止绕过受控按钮/弹窗原语直接导入底层裸控件，强制自定义可点击容器声明无障碍角色，并拦截同一容器内主操作与破坏性按钮直接相邻。

### 3. `native`（SwiftUI / WinUI 3 / Compose / 桌面原生壳）
- **令牌映射**：将 `.design/tokens.json` 映射为平台原生常量或资源字典（SwiftUI `Color`/Environment、WinUI `ResourceDictionary`、Compose `CompositionLocal`），优先调用系统语义色以自动兼容高对比度与深浅模式。
- **窗口与输入边界**：显式处理多显示器 DPI 缩放、失焦窗口退让、键盘焦点环及系统文件对话框/拖放行为。
- **硬件项豁免**：对仅能在真实物理环境验证的原生能力（如多屏坐标、系统级全局键盘钩子、透明硬件视频层），在 `.design/design.lock.json` 的 `waivers` 中明确登记并在发版前执行真机补测。
