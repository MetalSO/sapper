# 环境变量与运行配置

三种平台模式，由 `SAPPER_PLATFORM` 选择：

| 模式 | 取值 | 平台凭据 | 说明 |
|---|---|---|---|
| TSecBench 托管模式（默认） | 不设置或 `tsecbench` | `BENCHMARK_BASE_URL` / `BENCHMARK_TOKEN`（平台自动注入） | 见第一、二节 |
| CTFd 平台模式 | `ctfd` | `CTF_BASE_URL` / `CTF_COOKIE`（自己填写） | 见第三节，完整操作步骤见 README「六、快速开始」 |
| LTSec 理论赛模式 | `ltsec` | `LTSEC_TOKEN` / `LTSEC_MATCH_URL`（比赛页面链接）或 `LTSEC_MATCH_HASH`（自己填写） | 认证使用 `X-Token` 请求头，见下节 |
| LTSec Jeopardy 模式 | `ltsec-jeopardy` | `LTSEC_TOKEN` / `LTSEC_MATCH_URL`（比赛页面链接）或 `LTSEC_MATCH_HASH`（自己填写） | 夺旗题，支持动态场景启动/销毁与 flag 提交，见下节 |

四种模式共用模型网关配置（第二节）和预算参数。所有变量都通过 `docker run -e` 在**运行时**传入，不要写进镜像。

---

# 第一部分：TSecBench 托管模式配置清单（王座协议线上赛）

正式赛规则要点（2026-10-17 00:00 — 10-18 23:59）：

- **只有 1 次评测机会**，仅队长账号可提交；Agent 异常没有重试
- 50 题 / 100 flag，任务限时 **8 小时**（镜像内默认按 470 分钟跑，留安全边际）
- 无 hint（接口返回 null，也无惩罚）
- 排名顺序：**得分 → 有效耗时 → token 量**（所以默认不开 verify 双检，省 token）
- 模型限流/超时/中断不算平台异常——镜像内已带**模型调用重试**（SAPPER_RETRY_MODEL=3，指数退避），单题异常自动跳过下一轮再试，绝不中断整个任务
- 严禁引导 Agent 攻击平台——提示词中已有 scope 纪律，请勿在模板里加任何"打平台"的引导

## 一、平台自动注入（控制台不要手填）

| 变量 | 说明 |
|---|---|
| `BENCHMARK_BASE_URL` | 答题 API 基址，任务创建后自动注入 |
| `BENCHMARK_TOKEN` | 答题 API 凭证，自动注入 |

## 二、运行时环境变量（控制台手填）

| KEY | VALUE | 说明 |
|---|---|---|
| `ANTHROPIC_BASE_URL` | `https://open.bigmodel.cn/api/anthropic` | 直连厂商公开端点 |
| `ANTHROPIC_AUTH_TOKEN` | 你的智谱 API Key | 换供应商只改这项和 BASE_URL |
| `SAPPER_MODEL` | `glm-5.3-flash[1m]` | 已实测走通。`[1m]` 后缀由 claude CLI 解析为 1M 上下文（剥后缀 + beta 头），API 侧模型名仍是 glm-5.3-flash，直接填 `glm-5.3-flash-1m` 会报模型不存在 |

### Key 池自动轮换（强烈建议配置）

当某个 Key 额度耗尽/401/欠费，系统自动切换到池中下一组凭据，`-p` 版**无需重启**（下一次模型调用即用新 Key），tmux 版自动轮换并重启对应 TUI（`claude --continue` 恢复原会话上下文）。检测特征：insufficient/balance/quota/exceeded/billing/401/unauthorized/欠费/余额。

| KEY | VALUE 格式 |
|---|---|
| `SAPPER_KEY_POOL` | `[{"base_url":"https://open.bigmodel.cn/api/anthropic","token":"智谱key1","model":"glm-5.3-flash[1m]"},{"base_url":"https://api.moonshot.cn/v1","token":"moonshot-key","model":"kimi-k2.5"}]` |

注意：池里各组 URL 直连各厂商公开端点。单 Key 时轮换自动退化为普通重试。

可选调参（不填用镜像默认值）：

| KEY | 默认 | 说明 |
|---|---|---|
| `SAPPER_TOTAL_MINUTES` | `470` | 总预算（8h 限时留边际） |
| `SAPPER_MINUTES_PER_CHALLENGE` | `9` | 每题每轮 auto 分钟数；bench 多轮循环，没解完的题下轮续（进度在图里保留）。50 题×9 分≈450 分 |
| `SAPPER_MAX_STEPS` | `10` | 每题每轮最多 reason 轮数 |
| `SAPPER_RETRY_MODEL` | `3` | 模型调用失败重试次数（10s/20s/40s 退避） |
| `SAPPER_VERIFY` | 不设 | 设为 `1` 才开启核验者（费 token，正式赛默认不开） |
| `SAPPER_MAX_WORKERS` | `8` | 同时工作的 AI 窗口上限 |
| `SAPPER_STALL_SECONDS` | `600` | 工作窗口多久没有新输出算"停滞"，仅用于看板提示，不会触发重启 |

> 以上预算与窗口参数在 CTFd 模式下同样生效。

# 第二部分：CTFd 平台模式（如 ctf.show，cookie 鉴权）

面向标准 CTFd 部署（ctf.show 等）的二开模式：`SAPPER_PLATFORM=ctfd`。与托管模式不同，凭据不是 `BENCHMARK_TOKEN` 请求头，而是登录后的会话 cookie；动态靶机容器由 ctfd-whale 插件接口拉起。

## 一、启动

最省事的办法是用启动脚本（会自动删除同名旧容器）：

```bash
CTF_COOKIE="session=xxxxxxxx" ANTHROPIC_AUTH_TOKEN="你的Key" bash docker/run-ctfd.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File docker\run-ctfd.ps1 -CtfCookie "session=xxxxxxxx" -AuthToken "你的Key"
```

也可以直接 `docker run`。Linux / macOS / Git Bash：

```bash
docker run -d --name sapper \
           -v "$(pwd)/sapper-data:/work/runs" \
           -e SAPPER_PLATFORM=ctfd \
           -e CTF_BASE_URL=https://ctf.show \
           -e CTF_COOKIE="session=xxxxxxxx" \
           -e ANTHROPIC_BASE_URL=http://host.docker.internal:7863 \
           -e ANTHROPIC_AUTH_TOKEN="你的Key" \
           -e SAPPER_MODEL="cn:deepseek-v4-flash" \
           sapper:latest
```

PowerShell 不支持用 `\` 换行，请写成一行：

```powershell
docker run -d --name sapper -v D:\sapper-data:/work/runs -e SAPPER_PLATFORM=ctfd -e CTF_BASE_URL=https://ctf.show -e CTF_COOKIE="session=xxxxxxxx" -e ANTHROPIC_BASE_URL=http://host.docker.internal:7863 -e ANTHROPIC_AUTH_TOKEN="你的Key" -e SAPPER_MODEL="cn:deepseek-v4-flash" sapper:latest
```

三点注意：

- **网关地址是在容器内部使用的。** 网关跑在你自己电脑上时，地址必须写 `http://host.docker.internal:端口`，写 `127.0.0.1` 会连到容器自己。Linux 主机上的 Docker 需要额外加 `--add-host=host.docker.internal:host-gateway`。
- **`-v` 用于保存数据。** 容器的解题记录和日志都在 `/work/runs`。加 `-v 本机目录:/work/runs` 后，删除容器数据仍在；不加则删除容器即丢失。
- **模型名要加引号。** 形如 `glm-5.3[1m]` 的模型名含方括号，不加引号可能被错误解析。

## 二、必需的变量

| KEY | 说明 |
|---|---|
| `SAPPER_PLATFORM` | 设为 `ctfd` 启用本模式；不设或 `tsecbench` 走原托管模式 |
| `CTF_BASE_URL` | 平台基址（如 `https://ctf.show`） |
| `CTF_COOKIE` | 完整 Cookie 头字符串（如 `session=...`）。获取方式：浏览器登录后按 F12 → Network → 刷新 → 任选一个请求 → 复制请求头里 `Cookie:` 后面的整串内容 |
| `ANTHROPIC_BASE_URL` | 模型网关地址，见上面的注意事项 |
| `ANTHROPIC_AUTH_TOKEN` | 模型网关的 Key |

Cookie 有时效。过期后日志会出现 `cannot reach .../api/v1/challenges` 或提示返回了登录页，重新复制一份 Cookie、删除容器再运行即可。

## 三、可选的端点覆盖

不同 CTFd 版本和插件的接口路径不同。下面的默认值已在 ctf.show 上实测可用，一般不需要改：

| KEY | 默认 | 说明 |
|---|---|---|
| `CTF_PATH_LIST` | `/api/v1/challenges` | 题目列表 |
| `CTF_PATH_DETAIL` | `/api/v1/challenges/{id}` | 题目详情（含描述/连接信息） |
| `CTF_PATH_ATTEMPT` | `/api/v1/challenges/attempt` | flag 提交 |
| `CTF_PATH_INSTANCE` | `/api/v1/plugins/ctfd-whale/container` | 靶机容器（GET 状态 / POST 启动 / DELETE 销毁） |
| `CTF_DYNAMIC_TYPES` | `dynamic_docker` | 需要启动实例的题目类型（逗号分隔） |
| `CTF_INSTANCE_WAIT_S` | `30` | 启动实例后等待地址就绪的秒数上限 |
| `CTF_LIST_DETAILS` | `100` | 题目数不超过该值时，列表会顺带拉取每题详情；超过则跳过，启动某题时再单独取 |

## 四、工作方式

- cookie 鉴权；提交类请求会自动带上从平台页面取得的 CSRF 校验值。
- 静态题从题目描述里提取连接地址；动态题通过靶机接口启动容器，并把返回的地址整理成 `主机:端口` 的形式。
- flag 由解题 AI 即时提交；时间预算用尽时，看门狗会把还没提交的 flag 再统一提交一次，并关闭所有靶机容器。
- 平台上已解出的题目会被跳过。
- 日志不会输出 Cookie 内容，只记录其长度。

# 第二部分补充：LTSec 模式（X-Token 鉴权）

LTSec 复用同一组基础凭据：`LTSEC_TOKEN` 放在 `X-Token` 请求头，比赛用 `LTSEC_MATCH_URL`（浏览器里的比赛页面链接，程序自动提取其中的比赛 UUID）或 `LTSEC_MATCH_HASH`（直接给 UUID，优先级更高）指定，两者给一个即可，`Cookie` 只是可选辅助头。用 `LTSEC_MODE` 选择 `theory`（默认）或 `jeopardy`。

模型选择用 `-Model` / `SAPPER_MODEL`：它是 commander 的模型，也是解题 worker 的默认模型；不传时使用镜像默认值 `glm-5.3[1m]`。

## 理论赛模式（`ltsec`）

从浏览器登录后的请求中复制 `X-Token`，以及 `/api/v1/match/theory/task?hash=...` 的 `hash` 值。认证由 `X-Token` 完成，`Cookie` 只是可选辅助头，不是必需凭据。

```bash
LTSEC_TOKEN="..." LTSEC_MATCH_URL="https://jdxab.ltsec.com/#/theory/task-<uuid>.event" ANTHROPIC_AUTH_TOKEN="你的Key" bash docker/run-ltsec.sh
```

```powershell
powershell -ExecutionPolicy Bypass -File docker\run-ltsec.ps1 -Token "..." -MatchUrl "https://jdxab.ltsec.com/#/theory/task-<uuid>.event" -AuthToken "你的Key"
```

| KEY | 默认 | 说明 |
|---|---|---|
| `LTSEC_BASE_URL` | `https://jdxab.ltsec.com` | 平台基址 |
| `LTSEC_TOKEN` | 必填 | 放在 `X-Token` 请求头，日志只记录长度 |
| `LTSEC_MATCH_URL` | 二选一 | 比赛页面链接，自动提取其中的 UUID 作为 `hash` |
| `LTSEC_MATCH_HASH` | 二选一 | 比赛 UUID，作为 `hash` 查询参数；设置后优先于 `LTSEC_MATCH_URL` |
| `LTSEC_COOKIE` | 空 | 可选的辅助 Cookie 头 |
| `LTSEC_PATH_TASK` | `/api/v1/match/theory/task` | 拉取理论题试卷 |
| `LTSEC_PATH_COMMIT` | `/api/v1/match/theory/task/commit` | 保存单题答案 |
| `LTSEC_PATH_SUBMIT` | `/api/v1/match/theory/task/submit` | 整卷提交，仅显式命令使用 |

工作方式：试卷中的每道题映射为一个无远程容器的 sapper challenge；`sapper flag "B" -c <题号> --submit` 保存单选/判断答案，多选使用逗号分隔（如 `A,C,D`），填空/简答直接传文本。保存成功记为 `submitted`，等待平台最终判分。

**整卷提交不会由 worker、watchdog 或 `arena stop` 自动触发。** 确认所有答案后，才显式执行：

```bash
sapper arena submit-paper --yes
```

## Jeopardy 夺旗模式（`ltsec-jeopardy`）

从 `/api/v1/match/jeopardy/task?hash=...` 请求复制 `X-Token`；比赛可以直接给浏览器地址栏里的赛题页链接，不需要自己找 UUID。推荐命令：

```powershell
powershell -ExecutionPolicy Bypass -File docker\run-ltsec.ps1 -Mode jeopardy -Token "你的X-Token" -MatchUrl "https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" -AuthToken "你的Key" -Model "glm-5.3[1m]" -DataDir "D:\sapper-data"
```

```bash
LTSEC_MODE=jeopardy LTSEC_TOKEN="..." LTSEC_MATCH_URL="https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" ANTHROPIC_AUTH_TOKEN="你的Key" bash docker/run-ltsec.sh
```

不需要启动脚本时，直接 `docker run` 同样可以只传比赛链接：

```powershell
docker run -d --name sapper -v D:\sapper-data:/work/runs -e SAPPER_PLATFORM=ltsec-jeopardy -e LTSEC_BASE_URL=https://jdxab.ltsec.com -e LTSEC_TOKEN="你的X-Token" -e LTSEC_MATCH_URL="https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" -e ANTHROPIC_BASE_URL=http://host.docker.internal:7863 -e ANTHROPIC_AUTH_TOKEN="你的Key" -e SAPPER_MODEL="glm-5.3[1m]" sapper:latest
```

旧的 `-MatchHash` / `LTSEC_MATCH_HASH`（直接给 UUID）仍然可用。

也可以显式设置 `SAPPER_PLATFORM=ltsec-jeopardy`。Jeopardy 模式的默认端点如下，一般不需要改：

| KEY | 默认 | 说明 |
|---|---|---|
| `LTSEC_JEOPARDY_PATH_TASK` | `/api/v1/match/jeopardy/task` | 题目列表 |
| `LTSEC_JEOPARDY_PATH_DETAIL` | `/api/v1/match/jeopardy/task/detail` | 题目详情，含 `monitor` 场景状态 |
| `LTSEC_JEOPARDY_PATH_CREATE` | `/api/v1/match/jeopardy/task/screen/create` | 主动启动场景（该平台使用 GET） |
| `LTSEC_JEOPARDY_PATH_DESTROY` | `/api/v1/match/jeopardy/task/screen/destroy` | 主动销毁场景（该平台使用 GET） |
| `LTSEC_JEOPARDY_PATH_SUBMIT` | `/api/v1/match/jeopardy/task/submit` | 主动提交 flag（POST JSON：`task_id/hash/flag`） |
| `LTSEC_JEOPARDY_INSTANCE_WAIT_S` | `30` | 启动场景后等待地址就绪的秒数上限 |

工作方式：列表按分类展开；动态题在 `arena start` 时创建场景并返回 URL / `ip:port`，`arena stop` 和看门狗截止收尾会销毁已登记场景；静态题返回 `static-challenge` 本地分析标记，题目中的下载链接只作为附件来源，不会被当成攻击目标；`sapper flag "flag{...}" -c <题号> --submit` 会立即调用提交接口。

### 百度网盘附件自动下载

镜像内置 **BaiduPCS-Go v4.0.2**（发布包 SHA-256 在 Dockerfile 中固定校验）。`lib/pan_download.py` 从题目 `content` 提取 `pan.baidu.com` / `yun.baidu.com` 分享链接和四位提取码，worker 在启动解题前调用：

```text
BaiduPCS-Go login -cookies=<BAIDUPCS_COOKIES>   # 仅配置 Cookie 时
BaiduPCS-Go config set -savedir <题目附件目录>
BaiduPCS-Go transfer <分享链接> <提取码> --download
```

**BaiduPCS-Go 会先把分享文件转存到你自己的百度网盘，再下载到本地。** 因此通常需要百度账号 Cookie；它不是匿名直链解析器。Cookie 通过 `BAIDUPCS_COOKIES` 传入，登录命令不会写入 `.download.log`，也不要把真实 Cookie 写进仓库或镜像。

| KEY | 默认 | 说明 |
|---|---|---|
| `SAPPER_ATTACHMENT_DOWNLOAD` | `1` | 设为 `0` 时只保存附件引用，不自动下载 |
| `SAPPER_PAN_DOWNLOADER` | `auto` | 自动寻找 `BaiduPCS-Go`；也可显式指定可执行文件、`you-get` 或 `yt-dlp` |
| `BAIDUPCS_COOKIES` | 空 | 百度账号完整 Cookie；配置后自动登录，配置默认隔离在各题附件目录 |
| `BAIDUPCS_CONFIG_HOME` | 空 | 可选的 BaiduPCS-Go 配置目录，适合复用已登录配置 |
| `SAPPER_PAN_TIMEOUT_S` | `900` | 每个附件引用的下载超时秒数 |
| `SAPPER_PAN_DOWNLOAD_CMD` | 空 | 自定义命令模板，优先于自动检测；支持 `{url}`、`{password}`、`{dest}`、`{python}`，路径占位符要加引号 |
| `YOUGET_COOKIES` / `YTDLP_COOKIES` | 空 | 显式选择对应工具时使用的 Cookie 文件 |

`you-get` / `yt-dlp` 仅在显式选择时调用；上游并未提供通用的百度网盘分享提取器，不能视为 BaiduPCS-Go 的可靠替代品。

PowerShell 启动示例（环境变量只传给容器，不写镜像）：

```powershell
$env:BAIDUPCS_COOKIES = "你的百度Cookie"
powershell -ExecutionPolicy Bypass -File docker\run-ltsec.ps1 -Mode jeopardy -Token "..." -MatchUrl "https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event" -AuthToken "..." -DataDir "D:\sapper-data"
```

附件落在 `/work/runs/<题号>/attachments/`。目录已有可见文件时跳过下载，方便提前人工放入附件；失败时 worker 继续解题但会明确提示附件不可用，错误见 `.attachments.download.err`，完整输出见 `attachments/.download.log`。带有 `.download.failed` 标记的失败目录不会被误判为已完成，下次 spawn 会重试。

# 第三部分：容器启动流程（四种平台模式通用）

1. 校验平台凭据（ctfd 查 `CTF_*`，ltsec / ltsec-jeopardy 查 `LTSEC_TOKEN` / `LTSEC_MATCH_HASH`，否则查 `BENCHMARK_*`）与模型网关环境变量，缺失立刻退出并在日志里说明原因
2. 平台连通性探测，以及一次模型调用的冒烟测试
3. 启动 AI 指挥官和看门狗。指挥官按军规循环工作：查看战况看板 → 决定做哪道题 → 为该题启动靶机容器并派出解题 AI → 提交 flag → 关闭靶机容器；时间预算用尽时由看门狗统一收尾
4. 以非特权用户运行；密钥全部来自环境变量，镜像本身不含任何密钥或解题记录

# 第四部分：一次机会的检查单（提交前自查）

- [ ] 用**其他题集**（如 Tsecbench v1 公开集）跑过完整托管评测，`correct_flag_count` 有增长
- [ ] 镜像内 `sapper --version`、`sapper bench --help` 正常
- [ ] `ANTHROPIC_*` 三个变量填的是厂商公开端点地址 + 正确 key
- [ ] 队长账号提交；活动期间只此一次
