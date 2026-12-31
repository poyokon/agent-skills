# Agent Skills

[![Test](https://github.com/poyokon/agent-skills/actions/workflows/test.yml/badge.svg)](https://github.com/poyokon/agent-skills/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

提供 10 个 Agent Skill，覆盖工程设计取舍、项目目标、实证研究、工作区整理、凭据查找与管理、前端设计契约与门禁、公开文本检查和 Gitea 工作流。5 个带脚本的 Skill 与命令行工具共用一套仅依赖 Python 标准库的实现。

[English](README.md)

## Skill 目录

| Skill | 用途 | Skill 内的脚本 | Python CLI 源码 |
| --- | --- | --- | --- |
| [design-principles](skills/design-principles/SKILL.md) | 判断职责、状态归属、依赖与兼容迁移，附模块模板和岗位分工 | 指引和模板 | — |
| [project-goals](skills/project-goals/SKILL.md) | 从用户结果确定优先级、子系统成功标准和停止条件 | 指引和模板 | — |
| [empirical-research](skills/empirical-research/SKILL.md) | 用对照、反证和真实观察检验方案与指标 | 指引和参考 | — |
| [organize-workspace](skills/organize-workspace/SKILL.md) | 规划开发与运维目录、判断任务记录和手册的归属、验收迁移 | 仅含指引 | — |
| [credentials](skills/credentials/SKILL.md) | 通过 credentials MCP 按项目或用途选择授权集合，跨集合搜索公开标题，从已授权来源查重、导入登录并回读 | 仅含指引 | — |
| [gitea-review](skills/gitea-review/SKILL.md) | 评审或复审 PR，默认提交正式评审并回读验证。明确要求只读或内部评审时不提交。 | [scripts/review.py](skills/gitea-review/scripts/review.py) | [review.py](src/agent_skills/review.py) |
| [gitea-merge](skills/gitea-merge/SKILL.md) | 校验门禁并合并普通 PR | [scripts/merge.py](skills/gitea-merge/scripts/merge.py) | [merge.py](src/agent_skills/merge.py) |
| [gitea-release](skills/gitea-release/SKILL.md) | 通过 Release Please 发布并核验版本 | [scripts/release.py](skills/gitea-release/scripts/release.py) | [release.py](src/agent_skills/release.py) |
| [public-text](skills/public-text/SKILL.md) | 发布前检查提交说明、PR 草稿、事件与评审正文，拦截内部归因、本机路径、内网地址及可选本地词表 | [scripts/public_text.py](skills/public-text/scripts/public_text.py) | [public_text.py](src/agent_skills/public_text.py) |
| [frontend-design](skills/frontend-design/SKILL.md) | 初始化、编译与校验跨模型 `.design/` 三文件设计契约、三道防返工门禁及错题闭环，适配 Web、移动端、桌面与宿主插件 | [scripts/frontend_design.py](skills/frontend-design/scripts/frontend_design.py) | [frontend_design.py](src/agent_skills/frontend_design.py) |

这三个工程技能可独立使用。目标或优先级不清时用 `project-goals`，设计有取舍时用 `design-principles`，判断需要证据时用 `empirical-research`。常规小改沿用项目现有流程。

### 单独安装一个 Skill

请完整克隆仓库并启用符号链接。每个带脚本的 Skill 的入口及共享模块都通过相对链接指向 [src/agent_skills](src/agent_skills)。以下示例会**复制链接指向的文件**，让安装后的 Skill 可以脱离仓库独立运行。

在仓库根目录执行，可按需更换 `name` 与目标目录。目标已存在时会停止，保留原安装。

```bash
python3 - <<'PY'
from pathlib import Path
from shutil import copytree

name = "gitea-review"
copytree(Path("skills") / name, Path.home() / ".agents" / "skills" / name)
PY
```

各份指引中的 `<skill-dir>` 指对应的 Skill 目录。例如，可运行 `"$HOME/.agents/skills/gitea-review/scripts/review.py" --help` 检查安装。`organize-workspace` 和 `credentials` 仅需指引和界面元数据。

## 安装 Python CLI

Python 包提供 `gitea-review`、`gitea-merge`、`gitea-release`、`public-text` 和 `frontend-design` 五个命令行入口。Skill 需单独安装。

```bash
uv tool install .
# 或：pipx install .
# 或：python -m pip install .
```

也可以从仓库根目录直接运行源码。

```bash
src/agent_skills/review.py --help
src/agent_skills/merge.py --repo /path/to/checkout --pr 123 --dry-run
src/agent_skills/release.py --repo /path/to/checkout --release-pr 124 --dry-run
src/agent_skills/public_text.py --help
src/agent_skills/frontend_design.py --help
```

## 命令行工具

- `gitea-review`（`src/agent_skills/review.py`）通过 API 对 PR 分级并缓存有限范围的 diff，在认证前检查评审正文中的私有信息，核对 head 后提交并回读评审。正文须为多行，最多 4,000 字符。
- `gitea-merge`（`src/agent_skills/merge.py`）校验 CI 和评审门禁、选择合并策略并校验 squash 标题。合并后默认清理特性分支，传入 `--keep-branch` 可保留。
- `gitea-release`（`src/agent_skills/release.py`）：Release Please PR 校验、合并及发布工作流/Tag/Gitea Release 核验。
- `public-text`（`src/agent_skills/public_text.py`）检查待发布的提交说明、Git `commit-msg` 钩子文件、PR 草稿、GitHub `pull_request` 事件与正式评审正文，报错不回显被拦内容。
- `frontend-design`（`src/agent_skills/frontend_design.py`）初始化 `.design/{design.lock.json,tokens.json,DESIGN_CONTRACT.md}` 三文件设计契约，按组件与门禁阶段确定性编译 ≤ 120 行的紧凑契约（含 Top-5 错题），并校验契约完整性。

## Gitea Skill 和命令行工具的环境要求

- 需要 Git 和 Python 3.11 及以上版本。优先使用 [Gitea CLI（`gt` 2.0+）](https://gitea.com/gitea/cli)，缺少 `gt` 或没有匹配目标实例的登录时自动回退至 [Tea](https://gitea.com/gitea/tea)。匹配账号后遇到网络或权限错误会停止操作，不会切换工具。
- 凭据保留在 `gt` 系统钥匙串/本地凭据存储（或 Tea 本地存储）中，严禁向仓库提交 Token、密码或私钥。

## 检查待发布文本

[正文检查脚本](src/agent_skills/public_text.py)（同时提供 `public-text` Skill、CLI 命令以及兼容入口 [scripts/check_pr_text.py](scripts/check_pr_text.py)）只读取指定的待发布文本。它不会遍历仓库，也不会扫描代码差异、Skill 指令、规则定义或测试样例。显式指定为草稿的文件会按正文全文检查，不按路径豁免。行内评论只检查 JSON 数组中每条评论的 `body` 字段。

```bash
src/agent_skills/public_text.py --commit HEAD
src/agent_skills/public_text.py --commit-file commit-message.txt
src/agent_skills/public_text.py --commit-hook .git/COMMIT_EDITMSG
src/agent_skills/public_text.py --title 'fix: 对齐表格行' --body-file draft.md
src/agent_skills/public_text.py --review-file review.md --comments-file comments.json
```

检查 PR 草稿时，可用 `--base` 和 `--head` 传入完整提交号，一并检查该范围内所有新增提交的说明。使用 `--event` 传入 GitHub 的 `pull_request` 事件时，脚本检查当前标题、描述和同一范围的提交说明。仓库卫生检查和密钥扫描独立运行。

## 开发与测试

运行检查前，请确保 `PATH` 中已有 `shellcheck`。

```bash
python -m pip install '.[dev]'
go install mvdan.cc/sh/v3/cmd/shfmt@v3.13.1
scripts/check.sh
PYTHONPATH=src python -m unittest discover -s tests -v
```

运行隔离 Docker Gitea 集成测试（仅使用临时本地实例）：

```bash
tests/integration/run.sh
```

## 贡献与支持

详见 [CONTRIBUTING.md](CONTRIBUTING.md)、[RELEASING.md](RELEASING.md)、[SUPPORT.md](SUPPORT.md) 与 [SECURITY.md](SECURITY.md)。本项目使用 [MIT License](LICENSE)。
