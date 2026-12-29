---
name: frontend-design
description: 建立跨模型一致的前端设计契约、三道防返工门禁（Gate 1 规格卡、Gate 2 静态双向棘轮、Gate 3 多视口双主题视觉验收）与错题毕业闭环。适用于新建或重构 Web、移动端、桌面软件及宿主插件界面。不用于纯后端逻辑、非视觉脚本或基础设施运维。
---

# Frontend Design System & Anti-Rework Workflow

使用 [scripts/frontend_design.py](scripts/frontend_design.py) 初始化、编译和校验项目级三文件设计契约（`.design/design.lock.json`、`.design/tokens.json`、`.design/DESIGN_CONTRACT.md`），让不同模型在切换协作时共用同一套确定性约束，避免风格漂移、信息爆炸与重复返工。

该脚本仅依赖 Python 3.11+ 标准库，复制整个技能目录后可独立运行。

## 范围与边界

- 仅用于涉及信息架构、视觉层级、主题令牌、组件原语、响应式布局、交互状态或视觉验收的前端变更。
- 禁止把大段设计规范直接追加到全局系统提示词或根级常驻说明；仅在前端任务中按需读取 `.design/DESIGN_CONTRACT.md`（硬上限 120 行）及对应参考文档。
- 按需查阅参考资料，避免全量塞入上下文：
  - 硬红线总表：[references/redlines.md](references/redlines.md)
  - 四端平台与三类技术栈适配：[references/platforms.md](references/platforms.md)
  - 三道门禁与评分卡：[references/gates-checklist.md](references/gates-checklist.md)
  - 通用错题种子库：[references/anti-patterns.jsonl](references/anti-patterns.jsonl)

## 变更分级（Tier S / M / L）

先判断本次改动规模，避免小修走重流程：

| 级别 | 适用范围 | 必须通过的门禁 |
| --- | --- | --- |
| **Tier S** | 文案修正、局部间距微调、单个低风险样式 Bug | 仅跑 **Gate 2** 静态门禁（秒级完成） |
| **Tier M** | 常规新页面、新增面板/弹窗/表单、单模块交互改版 | **Gate 1** 轻量规格卡 → **Gate 2** 静态门禁 → **Gate 3** 多视口/双主题渲染验收 |
| **Tier L** | 新项目初始化、跨端重构、设计令牌或核心壳层改造 | 先初始化/更新 `.design/` 3 文件契约 → **Gate 1** → **Gate 2** → **Gate 3** 全矩阵验收 |

## 跨模型三文件契约（`.design/`）

项目根目录下的 `.design/` 是所有模型共同遵守的单一设计真理源：

1. `.design/design.lock.json`：锁定平台适配器（`web-modern`、`plugin-host`、`macos-native`、`win-fluent2`、`ios-native`、`android-m3e`）、技术栈适配模式（`web-css`、`host-theme`、`native`）、风格包版本、唯一图标库、字号档位上限（≤ 4 档）与红线阈值。上游规范演进不自动破坏存量项目。
2. `.design/tokens.json`：W3C DTCG 风格的语义令牌映射（背景、前景、边框、单一主强调色、状态色、排版、间距、圆角、壳层尺寸），作为业务样式与主题模块的对照基线。
3. `.design/DESIGN_CONTRACT.md`：由脚本确定性编译的紧凑执行简报（严格 ≤ 120 行），只包含受控原语白名单、生效红线、当前组件相关的 Top-5 高频错题（`DON'T / DO`）与 Gate 3 评分卡。

## 三道防返工门禁

详细模板与判定标准见 [references/gates-checklist.md](references/gates-checklist.md)。

1. **Gate 1（编码前轻量规格卡）**：Tier M/L 动码前必须先收敛布局骨架、单屏密度预算（主 CTA ≤ 1、卡片嵌套 ≤ 1 层）、五必选态（`Default / Loading / Empty / Error / Overflow`）+ 两按需态（`Disabled-NoPermission / Partial-Degraded`）以及切页清选规则。未收敛前禁止编写业务 UI 代码。
2. **Gate 2（编码期静态门禁与双向棘轮）**：将契约对齐与反模式约束下沉到仓库可执行测试/Lint：校验 `.design/` 3 文件合法且与源码令牌/原语一致；禁止新增裸色值、魔法像素或绕过受控原语；禁止破坏性删除按钮与主保存按钮同组紧邻。对历史存量采用**双向棘轮**（新增违规立即阻断，存量下降时同步收紧基线）。
3. **Gate 3（编码后真机渲染与异模型视觉验收）**：纯逻辑单测全绿不能替代真实渲染验证。在预览环境中覆盖宽/窄多视口与浅/深双主题，检查 0 控制台错误、无横向溢出、相邻顶栏基线齐平与对比度达标，并由**与实现隔离上下文的独立视角**按 Rubric（满分 12 分，通过线 ≥ 10 分且无单项 0 分、无 P0/P1 阻断项）实看打分。同一缺陷连续返工 **2 轮仍未收敛即触发熔断**，停止盲修并回退到 Gate 1 重审信息架构或原语边界。

## 错题沉淀与“毕业”闭环

- 每次 Gate 3 打回、连续返工或用户纠偏后，将根因抽象为单条 JSONL 错题（结构参考 [references/anti-patterns.jsonl](references/anti-patterns.jsonl)），禁止记录重复条目（同根因只递增复发频次）。
- **规则向代码毕业**：凡能写成 Gate 2 静态测试或 Gate 3 DOM 断言的错题，优先转化为可执行检查，落地后移出活跃提示词切片，防止上下文无限膨胀。

## 使用 `frontend-design` CLI

从已安装的技能目录（`<skill-dir>`）直接调用脚本，或使用安装后的 `frontend-design` 命令：

```bash
<skill-dir>/scripts/frontend_design.py init \
  --dir . \
  --project my-app \
  --platform web-modern \
  --stack web-css \
  --style linear-dense

<skill-dir>/scripts/frontend_design.py compile \
  --dir . \
  --components button,modal,sidebar \
  --stage gate2 \
  --write

<skill-dir>/scripts/frontend_design.py validate \
  --dir . \
  --max-lines 120
```

- `init`：在目标目录生成 `.design/` 3 文件基线；支持 `--dir`、`--project`、`--platform`、`--stack`、`--style`，已有契约时默认保护不覆盖，显式传入 `--force` 才覆写。
- `compile`：读取 `.design/design.lock.json`、`.design/tokens.json` 与内置及可选 `--anti-patterns` 错题库，按 `--components` 和 `--stage`（`gate1` / `gate2` / `gate3`）确定性筛选 Top-5 错题并输出 ≤ 120 行的紧凑契约；传入 `--write` 时更新 `.design/DESIGN_CONTRACT.md`。
- `validate`：校验 `.design/` 3 文件存在性、JSON 结构、核心锁字段、行数上限（`--max-lines`，默认 `120`）与交叉引用完整性；任一项违规均返回非零退出码并逐条列出缺陷。
- 使用 `--help` 查看子命令与参数说明。
