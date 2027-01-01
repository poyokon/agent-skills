---
name: github-app-review
description: Use a personal GitHub App from macOS Keychain to inspect GitHub PRs, list reviews, or review and re-review a PR. Review requests submit and verify a formal review by default unless the user requests a read-only or internal review.
---

# 用个人 GitHub App 评审 PR

入口为本技能目录下的 `scripts/gh_app_review.py`。将 <skill-dir> 替换为安装后的技能目录。运行环境为 macOS、Python 3.11+、`/usr/bin/security` 和 PATH 中的 OpenSSL（原验证版本 4.1.1）。Python 仅使用标准库。

## 评审与复审

用户要求「评审 PR」「复审 PR」或同义操作，即授权对指定 PR 提交一次正式评审，无需再次确认。用户明确要求只读、内部评审、只写草稿或不提交时，仅返回意见和已审 SHA，不调用 `submit`，不发评论或批准。查询状态、列出评审和讨论 PR 不触发提交。评审授权不包含合并或发版。

正式评审先用 `status` 核对完整 head SHA，按该版本检查变更，依据结论选择评审事件。即使是 `APPROVE` 也要附上结论、检查依据和已审提交。检查正文及行内评论，核对 `--dry-run` 摘要后去掉该参数提交一次。head 变化时先复审新版本。回读成功后报告评审链接、状态和已审 SHA。

## 创建并安装 App

在个人 GitHub 账户的 **Settings → Developer settings → GitHub Apps → New GitHub App** 创建私有 App。填写名称和主页 URL，关闭 Webhook 和用户授权回调。只开放以下仓库权限，选择 **Only select repositories** 安装到要评审的仓库。

- **Metadata: Read-only** 由 GitHub 提供。
- **Pull requests: Read & write** 用于读取 PR 和提交正式 Review。仅查看时使用 **Read-only**。
- **Checks: Read-only** 可选。启用后，`status` 汇总当前 head 的 GitHub Check Runs。

其余仓库、组织、账户权限和事件订阅保持关闭。App 提交的 Review 使用 App 身份。其是否满足合并审批要求取决于仓库的规则。参考 [创建 GitHub App](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/registering-a-github-app) 和 [Review API](https://docs.github.com/en/rest/pulls/reviews#create-a-review-for-a-pull-request)。

## 导入本机 Keychain

在 App 设置中复制 **Client ID**（也兼容数字 **App ID**），生成并下载 RSA 私钥。将 PEM 放到本机私有目录并限制读取权限，然后执行：

```bash
chmod 600 "$HOME/Downloads/review-app.private-key.pem"
review_cli="<skill-dir>/scripts/gh_app_review.py"
"$review_cli" setup --client-id 'YOUR_CLIENT_ID' \
  --pem-file "$HOME/Downloads/review-app.private-key.pem" --delete-pem
```

`setup` 先做本地 RS256 签名自检，再通过 `security -i` 的 stdin 更新 Keychain，回读两项并使用 JWT 调用 `GET /app`。默认服务为 `github-app-review`，账户为 `client-id` 和 `private-key-b64`。使用 `--profile NAME` 时，服务为 `github-app-review:NAME`，名称只允许 ASCII 字母、数字、点、下划线和连字符。各命令使用同一 profile。

`--delete-pem` 在 Keychain 回读和 GitHub 验证均成功后，覆零并删除导入的原始文件。`--skip-verify` 仅做本地签名与 Keychain 回读，保留原始文件。导入每次更新两个账户，重复导入同一 profile 时应使用同一 App 的匹配凭据，并在导入完成后再执行评审。

## 命令

```bash
"$review_cli" status 'https://github.com/example/widget/pull/42/files?diff=split'
"$review_cli" list 'example/widget#42'
"$review_cli" submit 'example/widget#42' --head-sha "$reviewed_sha" \
  --event REQUEST_CHANGES --body-file "$review_body" --comments-file "$comments_json" --dry-run
"$review_cli" submit 'example/widget#42' --head-sha "$reviewed_sha" \
  --event REQUEST_CHANGES --body-file "$review_body" --comments-file "$comments_json"
```

- `status` 返回 App、installation 权限、PR 元数据、正式 Review 计数和可用的 Check Runs 汇总。`list` 分页读取正式 Review。每个列表最多读取 20 页。Review 列表触顶时返回错误。Check Runs 汇总用 `total_count` 表示实际读取数，`reported_total_count` 表示 API 报告数（缺失时为 `null`），`truncated` 标记可能不完整的结果。
- `submit` 接受 `APPROVE`、`REQUEST_CHANGES` 和 `COMMENT`。正式评审通过 `--body-file`（UTF-8）或 `--body` 传入正文，可另附行内评论。
- `--comments-file` 接受 JSON 数组，每项含仓库相对路径 `path`、正整数 `line` 和非空 `body`。路径各段以 `/` 分隔，禁止空段、`.`、`..`、反斜杠、控制字符和首尾空白。可用 `side` 选择 `LEFT` 或 `RIGHT`，用小于 `line` 的 `start_line` 和可选 `start_side` 标注范围。GitHub 在提交时按所评审 head 的 PR diff 验证行号。
- `--dry-run` 确认安装具备 Pull requests 写权限，签发仅含 Pull requests 读取权限的单仓安装令牌。验证开放状态、head 和输入后输出脱敏摘要，跳过创建 Review 的 POST。
- 默认 API 为 `https://api.github.com`。使用其他 API 地址时，PR 引用必须使用 `owner/repo#123` 简写，例如 GitHub Enterprise Server 的 `--api-base https://git.example.com/api/v3`。脚本不会跟随重定向。
- 成功 JSON 输出到 stdout，退出码为 `0`。错误 JSON 输出到 stderr，参数错误为 `2`，运行失败为 `1`，中断为 `130`。`--help` 显示文本帮助。

## 公开评审正文

本工作区的公开仓默认用中文。正文只写变更行为、影响和能核实的证据，区分代码检查、已通过的测试和实测结果。省略设备、路径、操作过程、评审者分工及模型信息。未执行的验证不能写成已通过。行内评论同样适用。

```markdown
### 评审结论
通过。折叠项目与空闲项目混排时使用相同的行间距。

### 检查项
- 仅在展示工作区列表时保留列表下方的间距。

已评审提交 `abcdef0`
```

有阻塞项时写明触发条件、影响和修改位置。仅有可选改进时另加「非阻塞建议」。提交前将示例内容和提交号全部替换为实际结论与已核对的版本。

`submit` 在凭据读取前检查正文和所有行内评论，`--dry-run` 同样生效。命中时按字段和行号改写后重试。仅限用户本人确认误报后手动传入 `--allow-flagged-text`，代理不得使用该选项，也不得改走 API 绕过检查。编辑既有评审时也应先检查修改后的完整文本。

## 安全不变量

- 私钥、JWT 和 Installation Token 只在本机授权流程中处理。私钥以单行 Base64 存放，兼容读取历史十六进制输出。私钥不会进入命令参数、提示词或日志。签名文件在权限为 `0700` 的临时目录中以 `0600` 独占创建，签名结束后覆零并清理。覆写针对当前文件，文件系统快照和备份需按各自的保留策略处理。
- 按目标仓库发现 installation，每次只为该仓库签发令牌。令牌响应须明确列出单个 `owner/repo` 和实际权限。仓库完整名称须与 PR 引用匹配，比较时忽略大小写。`status`、`list` 使用 Pull requests 读取权限，以及已授予的 Checks 读取权限。正式 `submit` 使用 Pull requests 写入权限。Installation Token 仅保存在进程内。
- 提交前确认 PR 开放，且完整 head SHA 与已评审版本一致。至少 7 位的缩写须在 PR 的完整提交列表中唯一。无法读取完整列表或唯一性不明时使用完整 SHA。Review 明确绑定已核对的 `commit_id`。GitHub 的检查与提交为两个请求，其间的 push 仍可能让该 Review 对应旧 head。
- 提交后按 Review ID 回读并核对状态和提交 SHA。若提交或回读结果不明，先运行 `list` 核对 ID、SHA 和状态，再决定是否需要重新提交。

## 跨模型评审

1. 本机确认本次评审是否只读，执行 `status` 固定完整 head SHA，必要时用 `list` 获取已有正式评审。使用已有授权的源码或 diff 读取渠道取得该 SHA 对应的评审材料。
2. 按用户指定的模型和允许的数据范围传递 PR 引用、SHA、diff、必要上下文和已有发现。评审模型回传建议的事件、证据、正文与可定位的行内评论。Keychain 凭据和提交权限留在本机。
3. 本机核对发现和行号。只读或内部评审到此返回意见。正式评审由本机按「评审与复审」流程提交并回读，评审模型不重复提交。
