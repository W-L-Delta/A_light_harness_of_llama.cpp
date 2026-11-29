# llama.cpp 本地对话 + 控制台

Windows 上的本地大模型**一体化客户端**：原生窗口（WinForms + WebView2）里跑对话界面，
内置一个控制台面板管理模型和参数。不是浏览器标签页，也不需要账号或云服务。

> 面向小显存单卡做过调优：模型怎么摆、上下文开多大、参数怎么调，都在控制台里能改、能测、能存。

![对话界面](docs/img/app.png)

## 3 秒看懂

- **原生 Windows 窗口**（WinForms + WebView2），不是浏览器标签页
- **对话和控制台一体**：模型、参数、日志、保活都在同一个程序里，改完点一下就重启生效
- **工具调用带权限分级**：只读 / 可写 / 完全访问，写文件和执行命令逐次审批
- **本地推理**：模型跑在本机 `llama-server` 上；联网搜索是可选工具，默认关闭

默认皮肤（纯黑，无背景图）：

![默认皮肤](docs/img/skin-default.png)

控制台（调模型、看参数、跑测速）：

![控制台](docs/img/console-full.png)

调参区是这个项目花最多心思的地方——**每个模型一套独立参数**，改完点「应用并重启」即刻生效：

![控制台参数](docs/img/console-params.png)

能调的东西：

- **显存**：GPU 层数（ngl）、KV 缓存量化（K/V 分开设）、Flash Attn
- **长度**：上下文大小、单次回答上限、并发槽位
- **性能**：线程数、并行槽位
- **能力**：视觉投影（图片输入）、联网工具开关、历史摘要阈值
- **提示词**：每个模型独立的模型提示词，与对话程序里的系统提示词叠加
- **采样**：temperature / top_p / top_k / min_p / presence / frequency / repeat / dry

每个模型一个段（`[gpu]` 给 base，其它模型用 `[<槽位名>]`）各存一份，切换模型不用重新调。

## 功能

**对话**
- 原生窗口，左侧工作区 / 会话管理（新建、改名、删除、右键改名）
- Markdown 渲染：粗体、斜体、删除线、标题、列表、引用、代码块（代码块显示空格点、等宽对齐）
- 图片输入（需 mmproj 视觉投影）、文本/代码附件（自动按扩展名加语言标记）
- 上下文占用环（按会话独立记账）、令牌用量与 tok/s
- 旧历史自动摘要：上下文超过阈值时把早期对话压成要点（可手动触发）

**工具调用**（按权限分级）
- 只读 / 工作区可写 / 完全访问 三级，按会话独立设置
- 写文件、执行命令每次弹审批框，可勾选「本会话内同类操作不再询问」
- 路径限制在工作区内；`shell` 仅完全访问档可用

**长文写作**（分章写）
- `write` 支持 `append: true`，逐章追加而不是覆盖整篇；写目录路径会明确报错提示“需要带文件名的路径”
- 写入成功后，该次工具调用里的**正文会从上下文中移除**，只留「路径 + 字数」——
  避免已落盘的内容每轮重发（一个 1.6 万字符的会话里，90% 上下文都来自已写入的正文）
- 需要引用前面章节时用 `read` 读回，而不是指望“还记得”
- 有写权限时，系统提示会自动加一句引导：长文分章、先 write 再 append

**联网**
- `web_search`：Bing RSS 主引擎 + 360 兜底，多页抓取 → 逐条相关性打分 → 只把有用的交给模型
- `web_fetch` 有四级通道，按顺序尝试：
  1. **站点接口** —— B 站 / GitHub / 知乎走官方 JSON API，最稳最快
  2. **直连** —— 普通网页，正文够长就直接用（0.2 秒级）
  3. **浏览器渲染** —— 直连 403 或正文太短时，调用系统 Edge 无头渲染（`--dump-dom`），
     能过掉只拦裸 HTTP 客户端的站（如百度百科）
  4. **搜索摘要兜底** —— 以上全失败时用搜索结果摘要顶上，并明确标注「可能不完整」
- 正文提取：容器打分（不是把整页标签扒掉），过滤导航与页脚
- SSRF 防护：只允许 http/https，解析后逐个 IP 拦内网 / 回环 / 链路本地地址，重定向逐跳校验
- 控制台可单独开关：**渲染（关 / 自动 / 总是）**、**站点接口**、**搜索兜底**

**控制台**（`panel/`，127.0.0.1:8090）
- 模型卡片、GPU 层数 / 上下文 / 线程 / KV 缓存 / flash-attn / 视觉投影 / 联网开关
- 每个模型独立的采样参数、`max_tokens`、模型提示词
- 服务状态、显存与内存条、操作日志、对话测速、保活开关
- 改参数前自动备份 `llama.conf.ini`，并可一键重启服务

**工程细节**
- 保活用计划任务 + GUI 子系统启动器，**全程没有控制台窗口闪现**
- 面板进程看门狗：面板挂了自动拉起
- 会话文件原子写入 + 每次保存前留快照（保留 30 份）

## 目录结构

```
llama-local/
├── chat-app/            原生外壳（C# WinForms + WebView2）
│   ├── src/Program.cs
│   ├── app.manifest
│   ├── assets/app.ico
│   └── build.ps1        编译脚本
├── panel/               控制台（Python 标准库，无第三方依赖）
│   ├── app.py           HTTP 服务 + 配置读写 + 工具执行器
│   ├── tools.py         文件/联网工具与安全护栏
│   ├── ui.html          控制台界面
│   └── start.cmd        双击启动
├── web/                 对话前端（静态页）
│   ├── chat.html
│   └── skins/           皮肤清单 + 图标（背景图需自备）
├── scripts/
│   ├── start-llama.ps1        启动 / 切换 / 停止 / 保活检查
│   ├── register-keepalive.ps1 注册计划任务
│   ├── windowless-runner.cs   无窗口启动器源码（编译见文件头注释：
│   │                          csc /target:winexe /out:bin\windowless-runner.exe scripts\windowless-runner.cs）
│   ├── llama.conf.example.ini 配置示例
│   └── models.ini             llama-server 的 router 预设（可选）
├── docs/                架构与配置说明
├── bin/                 llama.cpp 二进制（自行下载，见 bin/README.md）
└── models/              GGUF 模型（自行放置，见 models/README.md）
```

## Linux 支持（`linux` 分支）

Windows 原生外壳（WinForms + WebView2）在 Linux 上不存在，所以这个分支换成**浏览器界面 + systemd 服务**：

| 组件 | Windows | Linux |
|---|---|---|
| 对话界面 | 原生窗口 | 浏览器打开 `127.0.0.1:8090/chat`（同样的页面） |
| 控制台 | 原生窗口内的第二个 WebView2 | 浏览器标签页 |
| 起服务 | `start-llama.ps1` | `start-llama.sh` |
| 保活 | 计划任务（3 分钟一次） | systemd `Restart=on-failure`（秒级） |
| 打开方式 | 双击 exe | 应用菜单里的 `.desktop` |

### 一条命令安装（推荐，不走 raw.githubusercontent）

```bash
git clone -b linux --depth 1 https://github.com/W-L-Delta/an_ui_of_llama.cpp.git ~/llama-local \
  && bash ~/llama-local/scripts/setup-linux.sh
```

> 国内网络下 `raw.githubusercontent.com` 常常不通，所以主推 `git clone`（github.com 本身能连）。

如果 git 也慢，用镜像前缀：

```bash
git clone -b linux --depth 1 https://gh-proxy.com/https://github.com/W-L-Delta/an_ui_of_llama.cpp.git ~/llama-local \
  && bash ~/llama-local/scripts/setup-linux.sh
```

也可以用现成的安装器（需要能访问 raw）：

```bash
curl -fsSL https://raw.githubusercontent.com/W-L-Delta/an_ui_of_llama.cpp/linux/scripts/install-linux.sh | bash
```

`setup-linux.sh` 会：检测显卡（NVIDIA/AMD/Vulkan/CPU）→ 下载对应的 llama.cpp 预编译包
→ 生成 `llama.conf.ini`（路径自动转成 Linux 风格）→ 安装 systemd 用户服务与桌面入口。

常用参数：

```bash
# 指定后端（cuda / vulkan / rocm / cpu）
bash scripts/setup-linux.sh --backend vulkan
# 只装环境，不动 systemd
bash scripts/setup-linux.sh --no-service
# 先看它会做什么
bash scripts/setup-linux.sh --dry-run
```

下载 llama.cpp 时如果 GitHub 慢，可以给个镜像前缀：

```bash
LLAMA_MIRROR=https://gh-proxy.com/ bash scripts/setup-linux.sh
```

### 装完之后

```bash
cd ~/llama-local
# 1) 把 .gguf 放进 models/，改 scripts/llama.conf.ini 的 [model]
# 2) 起推理服务
./scripts/start-llama.sh
# 3) 打开界面（会顺便确保面板和服务在跑）
./scripts/open-panel.sh

# 常用
./scripts/start-llama.sh --status
./scripts/start-llama.sh --stop
./scripts/start-llama.sh --ensure      # 挂了才拉起
./scripts/start-llama.sh --base             # 切到 base
./scripts/start-llama.sh --<槽位名>          # 切到任意模型卡
systemctl --user status llama-server   # 用 systemd 时的状态
```

### Linux 上不可用的功能

- **原生窗口外观**（DWM 暗色标题栏、窗口尺寸记忆）：没有原生壳，这些随窗口一起消失了
- **「打开对话程序」按钮**：改成用默认浏览器打开同一个地址
- **图片粘贴**照常可用（浏览器能力），工具审批、皮肤、Markdown 全部保留

## 快速开始

### 一条命令

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
```

它会依次完成：检查环境（PowerShell / C# 编译器 / WebView2 / 显卡）→ 下载 llama.cpp 二进制
（GitHub 失败自动换镜像）→ 下载 WebView2 托管库 → 编译 `llama-chat.exe` → 生成 `llama.conf.ini` → 自检。

常用参数：

```powershell
# 指定模型和显存（决定默认 ngl / 上下文大小）
setup.ps1 -Model D:\models\qwen3-8b-q4.gguf -VramGb 8

# 没有 N 卡，用 Vulkan 后端（只下 37 MB，不需要 CUDA）
setup.ps1 -Backend vulkan

# 只是看看它会做什么
setup.ps1 -DryRun
```

装完放好模型，然后：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start-llama.ps1
.\chat-app\llama-chat.exe
```

### 手动步骤（想自己控制每个环节时）

1. **llama.cpp 二进制**：按 `bin/README.md` 下载解压到 `bin/cuda/`
2. **模型**：GGUF 放进 `models/`
3. **配置**：`copy scripts\llama.conf.example.ini scripts\llama.conf.ini`，改模型路径与 `[tools] workspace`
4. **编译外壳**：`powershell -ExecutionPolicy Bypass -File chat-app\build.ps1`
5. **启动**：见上面两条命令

### 常驻保活（可选）

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register-keepalive.ps1
```

注册一个每 3 分钟检查一次的计划任务，服务挂了自动拉起，且**不会闪控制台窗口**。

## 快捷键

| 按键 | 行为 |
|---|---|
| `Enter` | 换行 |
| `Ctrl+Enter` | 发送 |
| `Ctrl+Shift+C` | 把选中文字包成代码块 |
| `Tab` | 插入 4 个空格 |
| `Esc` | 关闭弹窗 / 图片灯箱 |

输入框里输入 `{` `[` `(` 会自动补配对，在两括号中间按 `Enter` 展开并缩进（类似 VS Code）。

## 数学公式（KaTeX）

模型输出的 `$...$`（行内）和 `$$...$$`（块级）会用 **KaTeX** 实时排版：

- **离线内置**：`web/vendor/katex/`（CSS + JS + woff2 字体，共 ~544 KB，MIT 协议，许可证随包附带），
  不依赖 CDN，断网也能用
- **代码块防护**：代码块和行内代码会先被抽成占位符，所以 `$HOME`、`$PATH`、`$1`、`awk '{print $1}'`
  都不会被当成公式；`$5` 这种金额也不会误判
- **流式不排版**：生成过程中先显示源码，整段结束后才排版一次，避免每个 token 都重排
- **思考过程同样排版**：思考块走同一套 Markdown + KaTeX 渲染

## 扫描 models 目录

控制台「加载的模型」卡片下方有「扫描 models\ 目录」按钮：

- 递归扫描 `models/`（含子目录）里的所有 `*.gguf`
- 自动区分**主模型**和**视觉投影**（文件名含 mmproj/projector）
- 猜测量化格式（Q4_K_M / Q5_K_M / F16 …）与家族（qwen / deepseek）
- 标出每个文件当前是否已配置、配置在哪个槽位
- 未配置的可以直接选槽位（千问3.5 / 千问3.6 / 大肥鱼）→「写入配置」，投影文件另有「设为投影」
- 写入会先备份 `llama.conf.ini`，重启后生效

注意：控制台是**配置驱动**的——目录里多放文件不会自动出现在模型卡上，必须先分配槽位。

## 多模型参与的会话（群聊式）

同一个会话里换过模型时，当前模型会知道**哪些回答不是它写的**：

- 请求里的每条助手消息前会加 `[模型名]` 标记（只在会话里出现 ≥2 个模型时才加，单模型会话完全不受影响）
- 系统提示会补一段：

  > 【多模型会话】这个会话里参与过多个模型：qwen3.5-9b、deepseek-r1-8b。你是其中的「qwen3.5-9b」。
  > 历史消息中每条助手回答前的 [模型名] 是出处标记，不是你写的，不要模仿它的口吻，也不要重复它的内容。
  > 可以直接引用、补充或纠正其他模型的回答。

- 工具调用那一轮不加标记，避免干扰 `tool_call_id` 配对
- 顶栏「参与本会话的模型」折叠窗口能看到参与情况与当前模型

## 两重系统提示词

提示词分两层叠加，顺序是：**模型提示词（控制台按模型配）→ 用户系统提示词（设置里配）**。

- **模型提示词**：控制台「模型参数 → 模型提示词」，只对该模型生效，换模型自动换
- **用户系统提示词**：对话程序「设置 → 系统提示词」，对你所有模型都生效

效果示例（模型提示词定义了身份和收尾格式，用户系统提示词规定了输出顺序）：

> 模型提示词：你是「小南」，一位说话很简短的技术助教。每条回答不超过 4 行，最后单独一行写「——小南」。
> 用户系统提示词：回答用中文；先给结论，再给原因。

![两重提示词效果](docs/img/dual-prompt.png)

## 皮肤与强调色

默认**按模型家族自动切换**（DeepSeek 深蓝 / Qwen 天蓝 / 其他纯黑），也可以在
对话程序「设置 → 皮肤」里手动指定，并用取色器自定义强调色（按钮、链接、选中项、上下文环跟着变）。

- 手选皮肤或颜色后，设置随会话文件持久化
- 点「跟随皮肤」清掉自定义色，回到皮肤自带配色
- 不想要背景图？删掉 `web/skins/*/bg.jpg` 即可，自动回落到纯色

## 切换模型后的两种聊法

**只要你把右上角的模型换掉、且本会话已有别的模型的回答，就立刻问**（不用等你写东西）：

- 你在下拉框里主动换了一个**已载入**的模型
- 控制台重启把服务端模型换了（下拉框被动跟着变，同样会问）

选「单纯切换」→ 之后照常你问我答；选「AI 间对话」→ 新模型**立刻**基于上下文接一句；
点取消 → 下拉回退到原来的模型，什么都不会变。

下拉框现在会列出**所有配置过的模型**，并标注是否已载入：

- 已载入的 → 直接选，立刻生效（不重启）
- 未载入的 → 选它不会生效，会提示「需要先在控制台切换并重启」，并给一个「打开控制台」按钮

弹框长这样：

| 选择 | 效果 |
|---|---|
| **单纯切换模型** | 你这句仍是你的发言，新模型直接回答你；两边各答各的，历史只是参考资料 |
| **进行 AI 间对话** | 不用你输入：新模型基于当前语境直接接话；之后每次换模型都会自动接手，直到你点顶栏「AI 对话中」退出 |

**AI 间对话**适合能在同一张卡上装下多个模型的机器（来回切换不重启）。实现上：

- 切换后不发用户消息，只注入一条临时系统指令「现在由 X 接手，请直接基于上下文发言，不要等用户提问」
- 顶栏会出现「AI 对话中」胶囊，点它退出、回到你自己发言
- 控制台重启换模型（下拉框没得选）也能触发：连上后检测到「上次回答的模型 ≠ 当前模型」就自动接手，每个模型只触发一次

## 会话与模型绑定

- 每个会话记住自己用过的模型；切换会话时下拉框跟着回到那个模型
- **在同一会话里换成别的模型会弹确认框**：混用模型会让回答风格和上下文理解不连续
- 如果服务端已经换成别的模型（比如在控制台切了模型重启），标题栏会显示
  「≠ 原用 xxx」的提示，提醒你这个会话原本用的是哪个

### 多模型（router 模式）

控制台「模型参数 → 多模型」可以同时挂多个模型，共用一个端口、按请求里的 `model` 字段路由：

- 勾选要挂的模型 + 设上限（`models_max`），点「保存并重启为多模型」
- 面板会把 `scripts/models.ini` 按勾选**自动生成**（段名 = 模型别名，保证和请求里的 id 一致）
- 未载入的模型会在**首次被请求时自动加载**，超出上限时按最近使用淘汰
- 多模型下每个模型的 ctx 会被压到 `[router] ctx_cap`（默认 16384；Linux 启动器暂不支持 router），否则显存放不下

**8 GB 显存的实测**（Qwen3.5-9B + DeepSeek-R1-8B，ctx 8192 / ngl 20）：

| 项 | 结果 |
|---|---|
| 两模型同时驻留 | ✅ 都是 loaded |
| 显存 | 7750 / 8151 MiB（95%） |
| 内存 | 27.2 / 31.2 GB |
| 单次请求（含首次加载） | 9–10 秒 |
| keep-alive 复用连接的稳定性 | 8/8 成功（旧注释里说的 50% ECONNRESET 在 b12531 上没复现） |

结论：能跑，但代价是上下文被压到 8–16k、ngl 只到 20（部分层在 CPU），速度明显变慢。
配置留了 `enabled = false` 默认关闭，你的单模型环境不受影响。

**皮肤**：进入「AI 间对话」模式的会话会自动回落到默认皮肤（纯黑、无背景图），
因为那时没有单一主角；退出该模式即恢复按模型家族取皮肤。手选皮肤仍然优先。

## 工具调用与 `--jinja`

模型要通过 OpenAI 兼容接口输出 `tool_calls`，需要用它的 chat template 渲染对话，
因此两个启动脚本默认都会追加 **`--jinja`**。如果你的 llama.cpp 构建或模型模板不兼容，
可以在配置里关掉：

```ini
[server]
jinja = false
```

> **从旧版本升级**：固定槽位只剩 `base`（它同时是兜底，不能删）。配置里若还留着
> `[model] qwen36` / `[model] deepseek`，它们会自动变成普通模型卡——照常用、能改名或删除，
> 不需要手动迁移。

## Linux 部署（`linux` 分支）

```bash
git clone -b linux <repo> ~/llama-local
cd ~/llama-local
bash scripts/setup-linux.sh          # 装 llama.cpp + 面板 + 用户级 systemd 单元
```

- 服务由 **用户级** systemd 单元托管（`systemctl --user`），面板的启停/切换会自动优先用
  `systemctl --user`，只有找不到用户单元时才回落到 `sudo -n systemctl`（需要 sudoers）。
- 二进制包下载后**强制校验 SHA-256**：优先用 GitHub API 返回的 `assets[].digest`，
  再与仓库里的 `scripts/llama-bin-hashes.txt` 交叉核对；不匹配直接中止。
  升级到新版本时若白名单里没有该文件，脚本会打印实际哈希并提示粘贴进去。
- 多模型 `[router]` 模式**尚未在 Linux 启动器实现**：配置里写了也不会生效，启动时只会加载
  `[models] active` 指定的那一个模型（控制台会给出提示）。
- `scripts/linux/*.sh` 是一批一次性排障/安装步骤脚本，**不是**安装流程的一部分。
  `run.sh` 必须显式传步骤名，且部分脚本会重启服务或改写文件，跑之前先看一眼内容。

## 联网功能（web_search / web_fetch）

**不是 llama.cpp 的能力，也不是系统自带**——是这个控制台面板用 Python 实现的：

```
chat.html      只负责把工具说明交给模型、显示"联网搜索"这一步
panel/tools.py 真正干活：搜 Bing、抓网页、必要时拉起无头浏览器渲染
llama.cpp      完全不参与，它只做"文本进、文本出"
```

### 开箱状态

模板 `scripts/llama.conf.example.ini` 里 **`[web] enabled = false`（默认关闭）**。

> **想要联网请打开**：把 `[web] enabled` 改成 `true`（或在控制台拨开「联网」开关），无需任何 API Key。

关掉时模型连「有联网工具」都不知道，不会自己发请求；打开后模型才会主动搜索/抓页面。

### 依赖什么

| 项 | 说明 |
|---|---|
| 网络 | 能访问外网即可；GitHub / 部分站点可能被网络环境拦截 |
| 模型 | 要会调用工具，7B 以下经常调不对 |
| 浏览器（可选） | `web_fetch` 第 2 层降级：Windows 用 Edge，Linux 用 `chromium` / `google-chrome`。**没装也能用**，只是 JS 重的页面抓不到正文，会退回搜索摘要 |

### 抓取是四层降级

```
0) 站点接口    B站 / GitHub / 知乎 有公开接口的直接拿 JSON（最稳）
1) 直接 HTTP   urllib 拿 HTML 转纯文本；太短或疑似风控页就放弃
2) 浏览器渲染  无头 Edge / chromium 渲染 JS 页面
3) 搜索摘要    全失败时用搜索结果摘要兜底，并标注"内容可能不完整"
```

### 怎么验证它通不通

**① 看面板有没有把工具交给模型**

```bash
curl -s http://127.0.0.1:8090/api/tools | python3 -c "import json,sys; d=json.load(sys.stdin); print('level=',d['level']); print([t['name'] for t in d['tools'] if t['name'].startswith('web_') and t['enabled']])"
```

期望输出类似（`level` 至少是 `read`）：

```
level= read
['web_search', 'web_fetch']
```

如果这里是空列表，八成是 `[web] enabled = false`，或者工具等级是 `off`（等级 `off` 时连文件工具都不会下发）。

**② 让模型真搜一次**

在聊天里问：「搜索一下今天的科技新闻，给我三条」。
成功时会看到一行「🔍 web_search 科技新闻」，随后基于结果回答。

**③ 直接测抓取（绕过模型）**

```bash
curl -s "http://127.0.0.1:8090/api/tools/exec" -H "Content-Type: application/json"   -d '{"name":"web_fetch","args":{"url":"https://example.com"},"level":"read"}'
```

能返回正文就说明抓取链路正常，问题只会出在模型会不会调用工具上。

### 抓不到时怎么排查

| 现象 | 原因 |
|---|---|
| 模型从不提联网 | `[web] enabled = false`，或工具等级 `off` |
| 搜索返回空 | Bing 反爬；把 `fallback` 保留为 `360`，或换 `engine` |
| 某站正文是"搜索摘要" | 该站需要渲染，而本机没装 Edge/chromium，或渲染超时（调大 `render_timeout`） |
| 全部失败 | 网络本身不通；面板只做 HTTP，不会自己找代理 |

### 关闭方式

控制台「联网」开关，或把 `[web] enabled` 改成 `false` 后重启面板。

### 反爬站点怎么处理

| 类型 | 例子 | 现在的表现 |
|---|---|---|
| 只拦裸客户端 | 百度百科、部分新闻站 | 自动切浏览器渲染，能拿到正文 |
| 有官方接口 | B 站、GitHub | 直接走接口，不抓页面 |
| 强风控 / 要登录 | 知乎、公众号 | 四级全失败后，用搜索摘要兜底；仍不行就明确报错 |

失败的返回里会写清每一级失败原因（例如「直连：HTTP 403；浏览器渲染：遇到登录墙」），
方便判断是网站更严格了还是需要登录态。

## 控制台隐私模式

截图分享时给控制台地址加上 `?privacy=1`：

```
http://127.0.0.1:8090/?privacy=1
```

会隐藏本机路径、显卡型号、显存/内存数值、进程号和模型提示词——本文档的控制台截图就是这么拍的。

## 设计要点

- **一个 llama-server，多个客户端**：控制台和对话页都通过 HTTP 访问 8080，模型只加载一份
- **配置即真相**：`llama.conf.ini` 是唯一配置源，控制台写它，启动脚本读它
- **参数按模型独立**：base 用 `[gpu]`，自建卡用 `[<槽位名>]`，采样、上下文、KV 类型互不影响
- **安全默认**：面板与 llama-server 只监听 `127.0.0.1`；工具按会话授权；联网工具可整体关闭

更多细节见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) 与 [`docs/CONFIG.md`](docs/CONFIG.md)。

## 关于本仓库的内容

仓库里**只有源代码与文档**：不含模型权重、llama.cpp 二进制、聊天记录、截图，也不含任何本机路径或个人信息。
配置用的是 `scripts\llama.conf.example.ini` 模板，路径与模型名都是占位值，按你的环境改。

## 已知限制

- Windows：WinForms + WebView2 + 计划任务；Linux：GTK3 + WebKit2 + systemd（`linux` 分支）
- 参数面板是针对单卡 8 GB 调的，多卡 / 大显存机器也能用，但默认值需要自己重调
- 表格 Markdown 暂不渲染（模型画的表经常列数不齐）
- 联网搜索依赖 Bing / 360 的公开页面，会间歇性返回无关结果——已做相关性校验与换词重试

## 皮肤素材与版权

内置三套皮肤（默认纯黑 / DeepSeek 深蓝 / Qwen 天蓝），可在「设置 → 皮肤」里手动切换，
默认按模型家族自动匹配。

| 素材 | 来源 |
|---|---|
| `web/skins/qwen/bg.jpg` | 本项目作者用 AI 生成 |
| `web/skins/deepseek/bg.jpg`、`bg.webp` | 收集自网络，仅作界面演示 |

> **如有侵权，请联系作者，会立即删除。**

不想要图片的话直接删掉文件即可，皮肤会自动回落到纯色主题。

## License

[MIT](LICENSE)
