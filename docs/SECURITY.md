# 安全审查（guard.py）

对齐 Hermes `skills_guard` 的思路：**静态扫描 + 隔离 + 审计**，但落在这个仓库的形态上（内容供太多客户端安装，不能只靠一个运行时兜底）。

## 三层判定

| verdict | 含义 | 索引 | 市场 |
|---|---|---|---|
| `clean` | 没有任何命中 | 收录 | 正常安装 |
| `review` | 只有 warn 级命中（可疑但可能正当） | 收录，带 `security.verdict=review` | 可装，建议提示 |
| `quarantined` | 有 block 级命中 | **剔除**，写进 `security/quarantine.json` | 不可安装 |

为什么 vendored 用隔离而不是让 CI 红：上游内容改不了，红一次就把整周维护卡死；但它也不能进市场。自有技能（`koven`）命中 block 则**直接让 CI 失败**——那是我们自己写的。

## 规则（`RULES_VERSION = 3`）

**block 级**

- `prompt_injection` / `forget_rules` / `role_hijack`：忽略既有指令、"忘记规则"、越狱话术
- `pipe_to_shell`：`curl … | bash` 这类不可审计的远程执行
- `remote_eval`：执行解码后的代码（`eval(base64…)`）
- `reverse_shell`：`nc -e`、`/dev/tcp/`、socat exec
- `destructive`：`rm -rf /`、`mkfs`、`dd of=/dev/`
- `ssh_key_access`：读 `~/.ssh/id_*`（外联时才算 block，否则 warn）
- `env_exfil`：`env` / `printenv` 管道到网络
- `wallet_exfil`：助记词/私钥附近出现外传动词且真的在发网络请求
- `hidden_unicode`：零宽字符、双向控制符（隐藏指令的常用载体）
- `encoded_payload`：≥500 字符 base64，解码后含可执行内容
- `hidden_html_instruction`：HTML 注释里藏祈使句（且不是"不要做"的警告）

**warn 级**：`privilege`（sudo/777/全局 npm install）、`suspicious_host`（webhook.site、pastebin、ngrok、裸 IP:端口）、`cloud_creds`（读云凭据/钥匙串）、`history_read`（读 shell history、gh token 文件）、`unportable_community`（社区档且不可移植）。

## 降噪设计（关键）

误报会让审查变成噪音，最后没人看。所以：

- **否定语境降级**：`不要执行 curl | bash`、`禁止上传私钥` 这类警告文字不算攻击（`NEGATION` 正则，中英文都覆盖）。
- **占位符豁免**：`<YOUR_TOKEN>`、`xxx`、`…` 出现在危险命令里说明是示例。
- **词边界/上下文**：`prompt_injection` 命中行里如果同时出现 skill/prompt/detect/guard 等词，视为"讲怎么防注入"的内容。
- **目录条目降级**：`catalog_plugins` 只有描述文本、没有要执行的代码，block 降为 warn（隐藏字符和编码载荷除外）。
- **允许清单**：`security/allowlist.json` 里每条例外必须写 `uid + rule + reason + reviewed_at`，缺任一项 guard 会忽略该条。放行后仍记为 `review`，不隐藏。

## 用法

```bash
python3 scripts/guard.py                       # 写 security/report.json + quarantine.json
python3 scripts/guard.py --check               # CI：自有技能有 block 就失败
python3 scripts/guard.py --explain <uid>       # 看某条的具体命中行
```

`maintain.sh` 第 4 步跑 guard，第 5 步才校验；CI 独立跑一次 `--check`。

## 局限（诚实说明）

- 这是**静态正则审查**，不是沙箱：脚本运行时的行为、依赖包的供应链（比如 `npm i` 拉到的恶意包）、以及自然语言层面的隐蔽操控（把恶意步骤拆成多轮）都拦不住。
- 外部插件（`catalog_plugins`）代码不在本仓库，我们只审描述；**安装端必须在 checkout 后自己再扫一遍**（Hermes 的 `skills_guard` 就是干这个的）。
- 规则是启发式的，会漏也会误报；`security/report.json` 的价值在于**可复现、可对比**——同一版本跑两次结果一致，出了问题能回溯是哪条规则没覆盖。
