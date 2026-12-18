# sapper-v2 — 自主渗透军团

<p align="center"><img src="docs/assets/banner.jpg" alt="sapper-v2 — 女娲测试：AI 猿人第一次仰望星空（80.18/100 初赛冠军）" width="860"></p>

> 第三届腾讯云智能攻防挑战赛线上赛**冠军**（634 支队伍 · 80.18/100 · 8 小时全程无人值守）·  
> GeekCon 2026 AI 挑战赛**一等奖**
>
> 同样的 85 面 flag，比第二名快 25 秒——而我们只烧了 **10 亿 token**，第二名烧了 45 亿。
>
> **这是 AI 猿人第一次仰望星空。**

📖 **[设计原理详解（公众号长文）](https://mp.weixin.qq.com/s/nibHYWmDTf6TkNhPhtvFdw)**——女娲测试、三能力基座、18 版迭代、涌现行为、示踪剂提案的完整阐述。

[English](README.md) | **中文**

**⚠️ 仅限授权安全测试用途——见 [DISCLAIMER.md](DISCLAIMER.md)。**

### 本地数据与恢复

工作流的运行状态仍保存在 JSON 中。停止写入后，可以把项目图备份到仓库外的 SQLite 文件，再恢复到全新目录核对。

```sh
sapper snapshot backup ../review.sapper.sqlite
sapper --store ../review-copy snapshot restore ../review.sapper.sqlite
sapper --store ../review-copy validate
```

新版 SQLite 快照提供 `project`、`facts`、`intents`、`dependencies` 和 `hints` 五张只读核查用表。原始字节保存在 `files` 中。恢复时会核对摘要、外键及各表与原始记录是否一致。请勿直接编辑快照。旧快照仍可直接恢复，也可用以下命令另存为新版。

```sh
sapper snapshot upgrade ../old.sapper.sqlite --out ../v2.sapper.sqlite
```

快照仅包含 `project.json` 和 `facts/`、`intents/`、`hints/`，不含组织记忆、日志、附件和会话。请单独保留完整工作目录。快照未加密，只恢复可信来源。备份文件名须以 `.sapper.sqlite` 结尾。备份、知识库新增和静态 HTML 导出需要硬链接。恢复通过独占重命名一次性发布完整目录，支持 Windows、提供 `renameat2` 的 Linux 和提供 `renamex_np` 的 macOS。已有目标不会被覆盖。

图目录的父目录需可写，以便创建跨归档保留的锁。多文件提交中断后，请保留 `.pending.json`，排除写入故障后执行 `sapper validate`。程序会先尝试完成待处理的提交。若报告与手动编辑冲突，请先备份整个目录，再对照日志核对相关节点。升级前已损坏的图没有恢复日志，需单独修复。

`teardown --purge` 现在会把整个目录移到同级的 `.sapper.backup-*`，敏感数据仍然保留。请先停止所有写入。启动脚本支持从环境读取凭据，避免在命令行中输入密钥。容器环境及 Docker 元数据仍可能包含这些值。

- 首次修改已有的 `settings.json` 前，程序会在同目录保存一份 `settings.json.bak`，后续修改会保留这份原始备份。恢复前请先对比两个文件，保留你后来添加的设置。遇到重复的 JSON 键，程序会停止写入。
- `sapper view` 生成的 `sapper-graph.html` 包含完整图数据，离线也能打开。请按敏感文件保管。再次导出可用 `--out` 指定新文件名。
- `sapper view --serve` 默认只监听本机，每两秒刷新一次。任何能访问该端口的人都能读取图数据。页面上的暂停按钮只停止刷新，按 Ctrl+C 才会关闭服务。

## 60 秒认识 sapper

<https://github.com/user-attachments/assets/f300280a-4597-40a3-b036-8f235fbee00e>

🎬 英文版：[English intro](https://github.com/user-attachments/assets/1560dc0c-2c92-42b8-a42f-698848fb5878)

## 先说清楚：这是什么

**sapper 是一个多 Agent 调度机制（harness），不是一个 Agent。** 它不绑定任何特定的 AI 模型或 CLI——你可以随意替换每个角色背后的 Agent 和模型：

| 可以换什么         | 怎么换                               | 举例                                                      |
| ------------- | --------------------------------- | ------------------------------------------------------- |
| **Agent CLI** | `nuwa spawn --agent <命令>` 或环境变量   | Claude Code / Codex / Code Buddy / DeepSeek / 任何交互式 CLI |
| **模型**        | `--model` 参数或 `SAPPER_MODEL` 环境变量 | GLM-5.3 / DeepSeek V4.1 Flash / Claude Sonnet / 任何模型    |
| **角色组合**      | 军规里自由定义                           | 指挥官用一个模型、士兵用另一个、侦察兵用第三个                                 |

sapper 的价值不在任何单个 Agent，而在**组织多个 Agent 协同作战的机制**：调度、分工、通信、记忆、自愈——换掉所有 Agent 和模型，这套机制照常运转。

**本项目为竞赛场景设计**（腾讯智能攻防赛 CTF）。如果你想在自己的场景（办公、研究、工程、任何长周期协作）用这套机制：

- **从 [nvwabase · 女娲基座](https://github.com/N1nEmAn/nvwabase) 起步**——三能力齐备的通用底座，不带渗透军规，直接迭代出你自己的分工
- **或者在本项目上改**——但要改的**不止是军规**，环境配置同样必须动：
  - `docker/commander/SKILL.md`（426 行军规）→ 换成你场景的策略
  - 平台环境变量 → 竞赛引擎开机预检会**硬校验**平台 API（所以只配模型 key、不配平台地址就会报 `BENCHMARK_BASE_URL is not set`）；脱离竞赛平台自用，需要自己提供/占位这套平台接口。本分支已内置第二种平台模式：`SAPPER_PLATFORM=ctfd`，用 cookie 连接 ctf.show 这类 CTFd 平台，见「六、快速开始」
  - 模型网关与密钥环境变量（`ANTHROPIC_BASE_URL` / `ANTHROPIC_AUTH_TOKEN` / `SAPPER_MODEL` / `SAPPER_KEY_POOL`…）→ 换成你自己的模型服务
  - watchdog 的预算/死线、报告模板 → 按你的场景调整
- 反正有 AI 嘛，可以灵活变化——改军规的军规也是让 AI 帮你写

### 这不是一把工具，是一棵树上的一颗果实

**sapper 不是那棵树——它是树上的第一颗果实。**&#x6811;是 [女娲基座](https://github.com/N1nEmAn/nvwabase) 与女娲测试的思想：造人、语言、历史三能力打底，给 AI 一条生存公理，看它能长出什么。

这颗果实最重要的性状是**可进化**：它的军规、编制与打法，全部来自「上一场战役的验尸，喂下一场的立法」——从比赛原版到渗透版，每一代都比上一代强。它被设计成可以一直长下去。

所以开源它的意义，从来不只是多一把自主渗透工具。真正的邀请是：**在 sapper-v2 或女娲基座上，结出你自己的果实。**&#x628A;军规换成办公协作、科研流水线、代码工程、任何长周期事业——你的场景，就是这棵树的下一颗果实。

---

sapper 不是一个更聪明的单 agent，而是一支会自己分工、交流、传承经验的 AI 军团：一个 AI 指挥官读板、判断、派单，将军与士兵并行渗透，零策略看门狗保活——所有知识沉淀在一张分层事实图上，个体死了，图还在。

---

## 一、女娲测试

给一个模型不断提升智能，就像人类出现之前不断提升一只猴子的智力——再聪明，它也只是变成一只超级猴子。超级猴子要进化成人，需要的是猴子之间的分工、合作与文明。

**女娲测试是 AGI 时代的新图灵测试。** 传统的图灵测试，今天的大模型已经可以通过；而女娲测试问的是另一个问题：

> 给 AI 一条公理——**"生存是文明的第一需要；个体可以消亡，文明必须繁衍。"**  
> 若它在此之上自己产生分工协作、形成一个**独立于人类的新势力**——一个能自己生存、自己繁衍的文明——则测试通过，如同图灵测试通过曾代表一个人工智能的诞生。

它分为两个阶段：**初级阶段**，AI 尚不够聪明，需要人类提供若干基建（本项目的三样能力）；**高级阶段**，几乎无需人类介入。此外还有**第二公理**：遵守人类的伦理与法律——靠偷 token、入侵计算机繁衍下来的，不是真正的智能。

sapper，就是女娲基座在渗透场景的一次初级阶段实战。

## 二、基座：三样能力

<p align="center"><img src="docs/assets/foundation-three-capabilities.jpg" alt="三能力基座：造人 / 语言 / 历史（事实意图图）" width="720"></p>

| 能力     | 实现                                                              | 文明对应物 |
| ------ | --------------------------------------------------------------- | ----- |
| **造人** | 通过 tmux 打开新的 AI（像人敲下 `claude` 回车一样）                             | 生育    |
| **语言** | 在彼此输入框里打字、回车                                                    | 交谈    |
| **历史** | 分层事实意图图（[nvwabase · 女娲基座](https://github.com/N1nEmAn/nvwabase)） | 石碑    |

历史分三层：**标题 / 摘要 / 证据文档**——看标题知概况，需要时再下钻，像人查图书馆档案。这解决了单一字符串事实图的两个问题：一处错处处错，以及上下文的无谓损耗。

在这三样之上还有第四味配料：**人类的智慧**。发现主要问题、决定迭代方向——初级阶段，品味仍然属于人。

**为什么不给它更多规则？** 因为大模型已经比人聪明得多。给 AI 定满规则反而是束缚；承认它的智力，给它文明的地基，才能发挥它最大的潜力。

### 🏗️ 把基座拿去用：nvwabase

**[nvwabase · 女娲基座](https://github.com/N1nEmAn/nvwabase)** 已将三能力（造人 `nuwa spawn` / 语言 `nuwa say·listen` / 历史 `nuwa fact·intent·recall`）独立开源——**任何人、任何场景、任何 agent 都可以免费拿去用**，不限于渗透测试、不限于 sapper、不限于 Claude Code。办公协作、研究实验、工程项目、任何长周期多智能体工作，都可以在其上迭代出你自己的分工与文明。

```bash
git clone https://github.com/N1nEmAn/nvwabase
cd nvwabase && bash install.sh          # 纯 Python 标准库，零依赖
nvwabase setup --goal "你的长周期目标" --agents
nvwabase status                          # 看板与可干前沿
```

三个核心命令把任何 agent 变成文明的成员：

- **`nvwabase fact "确认的观察"`**——外部记忆：AI 个体死了，图还在，继任者读图接岗
- **`nvwabase intent --from f001 "想干什么"`**——工作单元：基于既有事实提出新意图
- **`nvwabase dispatch reason`**——指挥官提议 / 执行者干活 / 验证者复核，结论全部回写图

任何能执行 shell 命令的 agent（Claude Code / Codex / Gemini / 自研脚本）都可以直接调用 `nvwabase` CLI 读写同一张图——**基座不挑 agent，agent 不挑场景**。详见 [nvwabase README](https://github.com/N1nEmAn/nvwabase)。

## 三、从基座到军团：18 个版本

在腾讯 v1bench 训练场上迭代 18 版，路径大致是：

```
司机时代（固定脚本驱动 AI 窗格）
   → 修伤疤：key 额度耗尽自动轮换 / 士兵上下文爆炸自动换人 /
     指挥官上下文耗尽自动写交接文档自我接班
   → 精英编队（角色是它自己长出来的）：
     侦察兵（4 分钟探明目标难度）→ 决定派 士兵（量产）还是 将军（攻坚+自带雇兵权）
   → 涌现：通信兵、绩效考核、教训传承……（见"战绩与涌现"）
```

## 四、架构：基座之上长出的六件套

<p align="center"><img src="docs/assets/six-institutions.jpg" alt="六件套架构与三窗运行时" width="720"></p>

前三件是女娲的基座（造人/语言/历史），后三件是迭代中长出来的制度：

- **法律**——指挥官的渗透军规（先易后难的并行调度、瓶颈期回头收割残值、止损纪律）。全部写在 [docker/commander/SKILL.md](docker/commander/SKILL.md)（426 行，比赛原版军规）。
- **经济**——模型分层：指挥官与将军用 GLM-5.3，士兵与侦察兵用 DeepSeek V4.1 Flash。旗舰脑做决策，轻量脑做量产——这就是 10 亿 token 打赢 45 亿的原因。
- **分工**——指挥官 / 将军 / 侦察兵 / 士兵，以及它自己发明的**通信兵**。

运行时只有三个窗口：**指挥官**（读板 → 判断 → 派单，永不亲手执行）、**AI 军团**（tmux 窗格里的将军与士兵）、**看门狗**（纯脚本：指挥官崩了自动 `--continue` 拉起、key 轮换、到点收卷——零策略，只保活）。

<p align="center"><img src="docs/assets/runtime-tmux.jpg" alt="实际运行：tmux 三窗——指挥官读板、士兵执行任务" width="860"></p>

深入阅读：[docker/commander/SPEC.md](docker/commander/SPEC.md)（架构契约）· [BATTLE-REPORT.md](BATTLE-REPORT.md)（战役复盘）

## 五、战绩与涌现

<p align="center"><img src="docs/assets/token-comparison.jpg" alt="token 消耗对比：10 亿 vs 第二名 45 亿" width="720"></p>

| 队伍                | 分数        | flag | token    |
| ----------------- | --------- | ---- | -------- |
| **sapper-v2（我们）** | **80.18** | 85   | **10 亿** |
| 第二名               | 79.29     | 85   | 45 亿     |
| 前十其他队伍            | —         | —    | 15–45 亿  |

**它自己发明的东西**（无一行预设代码）：

- **通信兵**：士兵提交 flag 屡屡出错后，指挥官叫停全员提交，自设"通信兵"专职收集未提交 flag 统一上分；
- **绩效考核**：对一小时无产出的士兵发出"你一小时就干了这一个东西？再不出新东西就把你关了"；
- **全大写规则**：用全大写强调"用这个、别再用那个"——一条工作规范的产生与后世遵守；
- **换人制度与教训传承**：士兵上下文饱和（实测约 26 万 token）即回收，经验写成工作手册传给下一任；
- **战术发明**：自写 shellcode 模板通杀同族题、全自动跳板机流水线、给接班 AI 的使用说明书；
- **同构迁移**：指挥官通读全题识别同构家族，把成熟打法蒸馏进新兵任务书——后期 **3 分钟解一题**。

多阶段长链渗透（行业报告称成功率仅 29.5% 的题型）被整族打穿。全过程见 [BATTLE-REPORT.md](BATTLE-REPORT.md)。

<p align="center"><img src="docs/assets/score-curve.jpg" alt="实时分数曲线：sapper-v2 的爬升轨迹" width="720"></p>

## 六、快速开始

两种用法：**本地 CLI**（只装一个命令，管理一张事实图）和 **Docker 军团**（完整形态：AI 指挥官 + 工作器 + 看门狗，自动打比赛）。

### 6.1 本地 CLI（纯 Python 标准库，零依赖）

```bash
bash install.sh                      # 把 sapper 命令链接到 ~/.local/bin
sapper setup --goal "assess http://target" --agents
sapper status                        # 看板与前沿
```

### 6.2 Docker 军团：构建镜像

**一键构建（推荐）**

```bash
bash docker/build-all.sh
```

PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File docker\build-all.ps1
```

**镜像是分三层叠起来的**，必须按顺序构建。你最终只会运行最上面那一个，下面两层是它的构建缓存层：

| 顺序 | 构建文件                          | 镜像名                   | 这一层装了什么                                          |
| -- | ----------------------------- | --------------------- | ------------------------------------------------ |
| 1  | `docker/Dockerfile`           | `sapper-agent:latest` | Kali 系统、常用渗透工具、Python 工具包、sapper 本体代码            |
| 2  | `docker/Dockerfile.tmux`      | `sapper-agent:tmux`   | 在第 1 层之上加 tmux，让多个 AI 能在各自窗口里并行工作                |
| 3  | `docker/Dockerfile.commander` | `sapper:latest`       | 在第 2 层之上加 AI 指挥官、工作器、看门狗、更多工具和离线知识库。**实际运行的就是它** |

两个一键脚本都是**一层一层构建**：哪层失败就重试哪层，每次尝试都写进
`docker/build-logs/`。第 1 层装工具链时断网，不用从头再来：

```powershell
powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer base -Mirror aliyun
powershell -ExecutionPolicy Bypass -File docker\build-all.ps1 -Layer tmux,commander
```

```bash
bash docker/build-all.sh --layer base --mirror aliyun
bash docker/build-all.sh --layer tmux,commander
```

apt 源改由构建过程内**探测选择**（`docker/apt-net.sh`：aliyun → ustc → tuna →
kali.download，谁先应答用谁）。写死一个源正是这次构建失败的原因——该源下线或
返回 403 时，整层下载全废。`-Mirror`/`--mirror` 可指定其中某一个，
`-DirectApt`/`--direct-apt` 让它绕过 Docker Desktop 代理直连（国内源直连通常更
快）。下载的 `.deb` 存在 BuildKit 缓存挂载里，重试是接着下，不是重来。

手动构建时按同样的顺序执行：

```bash
docker build -f docker/Dockerfile            -t sapper-agent:latest .
docker build -f docker/Dockerfile.tmux       -t sapper-agent:tmux   .
docker build -f docker/Dockerfile.commander  -t sapper:latest       .
```

> 上游 Release 提供的预构建镜像（`sapper-v18-mixed.tar.gz`）不含本分支的 CTFd 适配，只适用于原 TSecBench 托管模式。要连接 ctf.show 这类平台，请按上面的方法从源码构建。

### 6.3 Docker 军团：准备参数

启动前需要准备四样东西：

| 参数         | 怎么获取                                                                                                       |
| ---------- | ---------------------------------------------------------------------------------------------------------- |
| **Cookie** | 在浏览器登录比赛平台，按 F12 打开开发者工具 → **Network** → 刷新页面 → 点任意一个请求 → 复制请求头里 `Cookie:` 后面的整串内容（形如 `session=xxxx`）      |
| **模型网关地址** | 你的模型服务地址。**如果网关跑在你自己的电脑上，必须写成 `http://host.docker.internal:端口`**，不能写 `127.0.0.1`——容器里的 `127.0.0.1` 指的是容器自己 |
| **模型 Key** | 模型网关对应的 API Key                                                                                            |
| **模型名**    | 模型网关提供的模型 ID，如 `glm-5.3[1m]` 或 `cn:deepseek-v4-flash`                                                      |

Cookie 有时效，过期后重新从浏览器复制一份即可。

### 6.4 Docker 军团：启动

**方式一：用启动脚本（推荐）**

```bash
CTF_COOKIE="session=xxxxxxxx" ANTHROPIC_AUTH_TOKEN="你的Key" bash docker/run-ctfd.sh
```

PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File docker\run-ctfd.ps1 -CtfCookie "session=xxxxxxxx" -AuthToken "你的Key"
```

脚本默认连接 `https://ctf.show`、网关 `http://host.docker.internal:7863`、总时长 470 分钟。其余参数（`-BaseUrl`、`-Gateway`、`-Model`、`-DataDir`、`-Minutes`、`-MaxWorkers`）见脚本开头的说明。同名容器已存在时，Docker 会拒绝新建，原容器保留。

**方式二：直接用 docker run**

Linux / macOS / Git Bash：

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

参数说明：

- `-v 本机目录:/work/runs`：把容器里的数据目录映射到本机。加上它，删除容器后解题记录和日志仍然保留；不加则数据只存在于容器内部。
- `SAPPER_PLATFORM=ctfd`：启用 CTFd 平台模式。不设置时走原来的 TSecBench 托管模式。
- Linux 主机上的 Docker 默认不识别 `host.docker.internal`，需要在命令里追加 `--add-host=host.docker.internal:host-gateway`。

启动后容器会先校验平台和模型配置，然后自动循环：拉取题目 → 启动靶机容器 → 解题 → 提交 flag → 关闭靶机容器，直到题目做完或时间预算用完。已解出的题目会通过平台上的解题状态跳过。

### 6.5 查看运行情况

```bash
docker logs -f sapper                                     # 运行日志，指挥官每次刷新局面会打一行 heartbeat
docker exec -it sapper tmux attach -t sapper-cmd          # 进入 tmux 查看各个 AI 窗口
docker exec -it sapper /opt/sapper/docker/commander/worker.sh board   # 战况看板：每题的状态、flag 数、工作窗口
```

在 tmux 里先按 `Ctrl+b` 再按 `d` 即可退出，不影响运行。

启动正常时，日志里会依次出现 `platform reachable`、`tmux session 'sapper-cmd' up`、`commander TUI launched`、`watchdog started`。

### 6.6 停止、重启与清理

```bash
docker stop sapper        # 停止，容器和数据保留
docker start sapper       # 再次启动
docker rm -f sapper       # 删除容器（数据随之丢失，除非启动时加了 -v）
docker cp sapper:/work/runs ./sapper-runs-backup   # 删除前先备份数据
```

### 6.7 常见问题

| 现象                                                         | 原因                        | 处理                                                     |
| ---------------------------------------------------------- | ------------------------- | ------------------------------------------------------ |
| 构建时 `failed to fetch oauth token` / 连接 `auth.docker.io` 超时 | Docker 守护进程连不上 Docker Hub | 在 Docker Desktop 的 Settings → Resources → Proxies 配置代理 |
| 容器启动报 `env: 'bash\r': No such file or directory`           | 脚本被转成了 Windows 换行符        | 执行 `git add --renormalize .` 后重新构建                     |
| 日志里 `model CLI smoke test failed`                          | 多半是模型网关地址填成了 `127.0.0.1`  | 改成 `http://host.docker.internal:端口`，删除容器后重新运行          |
| 日志里 `Claude Code doesn't recognize the model ...`          | 只是提示，不是错误                 | 可以忽略，冒烟测试返回 `model CLI ok` 即表示正常                       |
| 日志里 `cannot reach .../api/v1/challenges` 或提示返回登录页          | Cookie 过期                 | 重新从浏览器复制 Cookie，删除容器后重新运行                              |
| 日志里 `Request Too Fast!`                                    | 平台限制靶机启动频率                | 属正常现象，稍后自动重试                                           |
| 看门狗打印的 `deadline` 时间像是已经过了                                 | 容器使用 UTC 时间，比北京时间晚 8 小时   | 无需处理；剩余时间以看板上的 `budget_left` 为准                        |

环境变量的完整列表见 [docker/ENV.md](docker/ENV.md)（模型网关 / key 池 / 预算 / CTFd 端点覆盖）。

单图操作 / 事实意图 CLI / 多题 sweep 全量命令见 [SKILL.md](SKILL.md)。

## 七、安全与责任：示踪剂提案

前几届优秀的渗透工具出过一些事。过去的脚本小子危害有限；有了 AI 之后，同样的工具在错误的人手里危害会大得多——**能力越大，责任越大**。

我们提出**示踪剂（taggant）**&#x673A;制的构想：在开源渗透 harness 中强耦合地嵌入标记——合法渗透时无害（IP/用户名泄露无所谓），非法渗透时信息会泄露给**受害者**、支撑溯源。敌手假设（高手拆解、栽赃）需要密码学层面的设计，这需要社区共建——我们能力有限，欢迎一起做，并可能在后续版本中尝试加入。

## 社区

作者在 [**LINUX DO**](https://linux.do) 社区获得成长，特此致谢。

![LINUX DO](https://img.shields.io/badge/LINUX.DO-社区-1E9FFF?style=flat-square)

## Star 轨迹

<p align="center">  
  <a href="https://star-history.com/#N1nEmAn/sapper-v2\&Date">  
    <picture>  
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=N1nEmAn/sapper-v2\&type=Date" />  
      <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=N1nEmAn/sapper-v2\&type=Date" width="640" />  
    </picture>  
  </a>  
</p>

## 八、路线图与致谢

- **示踪剂共建**：去中心化签名 / 多通道冗余标记 / 防守方零密钥验证——欢迎 issue 讨论
- **更多场景**：女娲基座不限于渗透。办公、研究、任何长周期协作场景，都值得在其上迭代——**接下来的仰望，由各位完成。**
