# 学习通（超星）作业自动填写助手

> 基于 Windows UI Automation + 键鼠模拟的学习通网页版作业辅助脚本：自动识别 Microsoft Edge 中打开的学习通页面，**自动读取每道题的题干**，先用本地题库 `answers.json` 做相似度匹配，**题库里没有的新题自动调用“网页搜索 + 大模型”智能搜题生成参考答案**，再定位每道题的富文本编辑器自动录入。**脚本只做“填写”，可选择「暂时保存」，任何情况下都不会点击「提交」。**

---

## 零、零基础一键使用（v2.1.0 新增，推荐给不懂编程的人）

**只需双击 `双击这里开始做作业.bat`（或 `run.bat`），然后跟着窗口里的中文提示做。**

1. 将本项目完整文件夹解压到本机任意目录（保持文件夹内所有文件在一起）。首次使用请按第五节配置自己的大模型 API Key（可选；不配置也能使用题库与网页摘要模式）。
2. 双击 `双击这里开始做作业.bat`：
   - 首次运行会自动检测 Python；没有则用 `winget` 自动安装 Python 3.12，再自动安装依赖（需联网，等 1~3 分钟）。
3. 程序会自动打开 Edge 并访问学习通。按窗口提示操作：
   - 登录学习通 → 进入对应课程 → 点击「作业」→ 停在作业列表页面；
   - 回到黑色窗口，按一次【回车】。
4. 之后全自动：逐份打开「未交」作业 → 读取题目 → 题库匹配 / 新题智能搜题 → 逐题填入答案 → 点击「暂时保存」→ 返回列表、**自动刷新列表状态**并跳过刚做完的作业，直到没有未交作业。
5. **悬浮控制窗（v2.3.0 新增）**：运行期间浏览器界面上方会显示一个置顶小窗，实时显示“正在处理哪份作业、第几题 / 共几题、答案来源”和进度条；小窗上有 **暂停**、**开始/继续**、**停止** 三个按钮，可随时控制脚本：
   - **暂停**：立刻停在当前动作（包括逐字键入到一半），浏览器输入焦点不会被小窗抢走，点**开始/继续**后从原处接着做；
   - **停止**：中断任务，已填内容保持原样（不保存、不提交），由你人工检查；
   - 小窗可用标题栏拖动位置；如果脚本要点击的位置恰好被小窗挡住，小窗会自动临时隐藏一下再恢复。
6. 结束时会提示共处理几份、填了几道题。请到浏览器里检查答案，确认无误后**自己**点击【提交】——脚本任何情况下都不会点「提交」。

小提示：运行中尽量别动鼠标键盘（鼠标甩到屏幕左上角仍可紧急停止）；想先看流程不真正填写，可在命令行运行 `run.bat --dry-run`；不想要悬浮窗可加 `--no-overlay`。

---

## 一、基本信息

| 项目 | 内容 |
| --- | --- |
| 项目名称 | 学习通作业自动填写助手（chaoxing-homework-automation） |
| 主脚本 | `chaoxing_homework.py`（界面自动化 / 读题 / 填写） |
| 配套模块 | `smart_solver.py`（智能搜题：题库匹配、网页搜索、大模型、缓存，仅用标准库）、`control_panel.py`（悬浮控制窗：进度显示、暂停/继续/停止，仅用标准库 tkinter）、`app_paths.py`（路径适配：源码运行 / 打包 exe 运行） |
| 当前版本 | v2.4.2（提示文案通用化：等待提示不再带具体课程名，题库 course 元数据改为“通用”） |
| 创建时间 | 2026-12-17（v1.0.0）；2026-12-17 更新为 v2.0.0、v2.1.0、v2.2.0、v2.3.0、v2.3.1、v2.4.0、v2.4.1、v2.4.2 |
| 开发 / 测试环境 | Windows 10 / 11，Microsoft Edge，Python 3.10 及以上 |
| 适用平台 | 超星学习通网页版（`mooc1/mooc2-ans.chaoxing.com` 的「作业」列表页与「作业作答」页），浏览器为 Microsoft Edge |
| 配套文件 | `answers.json`（题库，内置示例题目，可自行增删；运行中智能体答出的新题会自动追加）、`config.example.json`（配置模板） |
| 运行期文件 | 源码运行时位于脚本目录，打包后的 exe 位于 `%APPDATA%\ChaoxingHelper`：`config.json`（你的配置 / API Key，需自行创建）、`answers.json`（运行中自动追加新题）、`screenshots/`（截图）、`logs/`（无控制台模式日志）；旧缓存 `solved_cache.json` 已默认停用 |
| 依赖库 | `uiautomation`、`pyautogui`、`Pillow`（智能搜题、OCR、悬浮窗均只用标准库：`tkinter` / Windows 内置 OCR） |

> ⚠️ **使用声明**：本项目仅供个人学习辅助与自动化技术研究。题库答案与智能搜题生成的内容均为参考性文本，**请务必自行核对内容正确性**；是否保存、提交以及由此产生的后果由使用者自负。请遵守所在学校与课程的学术规范。

---

## 二、功能特性

> v2.4.0 更新：
> ① **关闭旧答案缓存**：`config.json` 与默认配置中 `cache.enabled=false`，`build_answer_plan` 强制 `use_cache=False`，不再读写 `solved_cache.json`（改由题库承担复用）。
> ② **题库优先覆盖全部题型**：单选、多选、判断、填空、简答在调用智能体之前都先按题干相似度查 `answers.json`（选择题自动校验字母答案，题库若记录了 `options` 还会按选项文字重新映射字母，防止选项乱序）。
> ③ **新题自动纳入题库**：智能体答出的新题在真正填写前追加写入 `answers.json`（含 `type`、`question`、`answer`、选择题 `options`、`source`、`added_at`、`added_by: auto`），本次运行后续及下次运行直接命中题库，不再消耗 token；`--dry-run` 不写入，`--no-learn` 可关闭。

> v2.3.0 更新：
> ① **修复“已完成的作业被重复进入”**：每份作业暂存并返回列表后，自动按 F5 刷新列表让状态（未交 → 待批阅/已完成）立即生效；同时把本次已处理过的作业标题记入 `processed` 集合，即使列表状态刷新失败或滞后也不会再次进入同一份作业；只有状态明确为“未交”的作业才会被选中（待批阅 / 已完成 / 已提交 / 已批阅 / 已截止等一律跳过）。
> ② **新增浏览器界面悬浮控制窗**（`control_panel.py`）：置顶小窗实时显示当前作业、题号进度、答案来源与进度条，并提供「暂停」「开始/继续」「停止」按钮；使用 `WS_EX_NOACTIVATE` 点击不抢浏览器输入焦点，支持拖动，脚本点击位置被小窗遮挡时会自动临时隐藏小窗。`run` 模式默认启用（`--no-overlay` 可关闭），`fill` / `auto` 等子命令不受影响。

> v2.2.0 更新：① 修复 `get_editors` 按 UIA 树遍历顺序配对编辑器导致“所有编辑器都算到最后一题”的 bug，改为按屏幕矩形包含关系配对；② 支持单选题、多选题、填空题、判断题（选择题由大模型只输出选项字母后自动点击对应选项，填空题键入短答案）；③ 重新填写前先清空编辑器，避免旧答案叠加。

1. **自动检测学习通页面**：扫描 Edge 顶层窗口，读取文档名，识别当前是「作业列表」还是「作业作答」页，并输出未交作业清单或题目编辑器数量。
2. **作业列表解析**：解析作业列表每一行的名称与状态（未交 / 待批阅 / 已完成等），`auto` 模式自动挑出“未交”的简答作业。
3. **自动读取题干（v2 新增）**：
   - 首选 **剪贴板读取**：脚本先点击页面空白处，再模拟 `Ctrl+A`、`Ctrl+C` 复制整页文本，解析出每道题的题干与题型（不会改动任何作答内容，结束后自动恢复原剪贴板文本）；
   - 兜底 **Windows OCR**：剪贴板没读到的题，截取“编辑器上方题干区域”截图，调用 Windows 10/11 自带的 `Windows.Media.Ocr`（中文）识别文字，无需安装 Tesseract 等第三方 OCR。
4. **题库相似度匹配（v2 升级）**：页面题干与 `answers.json` 中每道题的 `question` 做归一化相似度比较（忽略标点、空格、全半角差异），题目顺序变化也能命中；相似度 ≥ 0.82 即采用题库答案。没有 `question` 字段时自动退化为 v1 的“按题号对应”。
5. **智能搜题（v2 新增）**：题库没有的新题，自动走“网页搜索 + 大模型”：
   - **网页搜索**：必应 / 搜狗 / 360 三个引擎的关键词检索（纯标准库实现），提取标题与摘要，按与题干的关键词重合度排序，作为大模型的参考资料（RAG）；
   - **大模型作答**：通过 OpenAI 兼容的 `/chat/completions` 接口调用 DeepSeek、通义千问（阿里云百炼）、硅基流动、Kimi、智谱、OpenAI、自定义接口或本地 Ollama，生成适合直接填入作答框的纯文本答案（无 Markdown 符号）；
   - **自动降级**：没配置任何大模型 Key 或调用失败时，退化为把网页搜索摘要整理成“参考要点”；配置了 Key 时结果质量最好。
6. **缓存已关闭，改为新题自动入库（v2.4.0）**：不再使用 `solved_cache.json`。智能体答出的新题自动追加进题库 `answers.json`，下次同题在“题库优先”阶段直接命中并跳过智能体，同样做到不重复消耗 Token；区别是题库可人工查看、修订与长期积累。
7. **绕过“禁止粘贴”**：学习通 UEditor 会拦截粘贴。脚本用 Windows `SendInput` 的 `KEYEVENTF_UNICODE` 逐字符键入中英文与标点（换行用回车键），不经过剪贴板、不触发 paste 事件。
8. **只保存不提交**：`--save` 只会查找并点击页面上的「暂时保存」超链接；代码中不包含任何点击「提交」按钮的逻辑。
9. **过程截图**：填写每道题后自动截取“题干 + 编辑器”区域到 `screenshots/时间戳/`，便于人工复核。
10. **安全保护**：`--dry-run` 只演练定位、读题与搜题，不真正键入/保存；鼠标移至屏幕左上角可触发 pyautogui FAILSAFE 紧急停止。
11. **悬浮控制窗（v2.3.0 新增）**：`run` 运行时在浏览器界面上方显示置顶小窗，提供进度（当前作业 / 第几题 / 答案来源 / 进度条）与「暂停」「开始/继续」「停止」按钮；详细说明见 6.5 节。
12. **作业去重与状态刷新（v2.3.0 新增）**：列表每处理完一份就刷新一次；仅“未交”作业会被选中，本次已处理的作业标题记入内存去重集合，不会重复进入同一份已完成/待批阅作业。

---

## 三、目录结构

```
chaoxing-homework-automation/
├── chaoxing_homework.py    # 主脚本：界面自动化、读题干、答案计划、填写、各子命令
├── smart_solver.py         # 智能搜题模块：相似度匹配、网页搜索、大模型客户端、缓存
├── control_panel.py        # 悬浮控制窗：置顶进度小窗 + 暂停/开始·继续/停止（仅标准库 tkinter）
├── app_paths.py            # 路径适配：源码运行用脚本目录，打包后数据写 %APPDATA%\ChaoxingHelper
├── build.spec              # PyInstaller 打包配置（onedir + 无控制台）
├── .gitignore              # 忽略 config.json / 打包产物 / 运行期文件
├── run.bat / 双击这里开始做作业.bat   # 零基础一键启动脚本（自动找 Python、装依赖、执行 run）
├── answers.json            # 题库（内置示例题目，可按格式自行增删；新题自动追加）
├── config.example.json     # 配置文件模板（复制为 config.json 后填写）
├── requirements.txt        # Python 依赖清单
├── README.md               # 本说明文档
├── config.json             # （自行创建，不入库）你的配置与 API Key，请勿外传
└── screenshots/            # （运行期生成）填写后的题目截图、export 导出图
    └── 20261217_123000/
        ├── question_01.png
        └── ...
```

---

## 四、环境要求与安装

- 操作系统：Windows 10 / 11（OCR 与键鼠模拟依赖 Windows；OCR 需要系统已安装中文语言/OCR 组件，中文版 Windows 默认自带）
- 浏览器：Microsoft Edge，已登录学习通并打开对应课程页面
- Python：3.10 及以上（开发时使用 3.13）

```bash
# 1. 进入项目目录
cd chaoxing-homework-automation

# 2. 安装依赖
python -m pip install -r requirements.txt
```

`requirements.txt` 内容：

```
uiautomation>=2.0.29
pyautogui>=0.9.54
Pillow>=10.0.0
```

> 脚本以普通用户权限运行即可；如果 Edge 以管理员身份启动，则本脚本也需要管理员终端（否则 UI Automation 无法读取/操作 Edge 窗口）。

---

## 五、配置智能搜题（大模型 API Key）

### 5.1 三种配置方式（任选其一）

**方式 A：命令行一键写入（推荐）**

```bash
# 以 DeepSeek 为例（在 https://platform.deepseek.com 申请 API Key）
python chaoxing_homework.py config --set-key deepseek sk-你的Key

# 其他厂商把 deepseek 换成：dashscope / siliconflow / moonshot / zhipu / openai / ollama
python chaoxing_homework.py config --set-key siliconflow sk-你的Key

# 查看当前配置与可用通道
python chaoxing_homework.py config

# 清空配置，恢复自动探测
python chaoxing_homework.py config --clear-key
```

**方式 B：环境变量（不落盘，适合临时使用）**

| 厂商（provider） | 环境变量 | 默认接口 | 默认模型 |
| --- | --- | --- | --- |
| `deepseek` | `DEEPSEEK_API_KEY` | `https://api.deepseek.com/v1` | `deepseek-chat` |
| `dashscope`（阿里云百炼/通义千问） | `DASHSCOPE_API_KEY` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| `siliconflow`（硅基流动） | `SILICONFLOW_API_KEY` | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` |
| `moonshot`（Kimi） | `MOONSHOT_API_KEY` | `https://api.moonshot.cn/v1` | `moonshot-v1-8k` |
| `zhipu`（智谱） | `ZHIPUAI_API_KEY` | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-flash` |
| `openai` | `OPENAI_API_KEY` | `https://api.openai.com/v1` | `gpt-4o-mini` |
| `ollama`（本地模型，无需 Key） | `OLLAMA_MODEL`（可选） | `http://127.0.0.1:11434/v1` | `qwen2.5:7b` |

**方式 C：编辑 `config.json`**

```bash
python chaoxing_homework.py config --init   # 生成 config.json（若不存在）
```

```json
{
  "llm": {
    "provider": "deepseek",
    "api_key": "sk-你的Key",
    "base_url": "",
    "model": "",
    "timeout": 60,
    "temperature": 0.3,
    "max_tokens": 900
  },
  "search": {
    "enabled": true,
    "timeout": 10,
    "max_results": 6,
    "use_as_context": true
  },
  "cache": {
    "enabled": false,
    "path": "solved_cache.json"
  }
}
```

- `llm.provider`：`auto`（默认，自动探测）/ `deepseek` / `dashscope` / `siliconflow` / `moonshot` / `zhipu` / `openai` / `custom` / `ollama` / `none`（关闭大模型）。
- `llm.base_url`、`llm.model`：留空使用上表预设；使用 `custom`（任意 OpenAI 兼容接口，如自建网关、OneAPI、LM Studio）时三项都必填。
- `search.timeout` / `max_results`：网页搜索超时（秒）与最多保留的摘要条数。
- `search.use_as_context`：调用大模型时是否附带搜索摘要作为参考资料。
- `cache.enabled` / `cache.path`：旧答案缓存的开关与路径（相对脚本目录）；v2.4.0 起默认关闭，由题库自动积累代替。

### 5.2 通道选择优先级

1. `config.json` 中显式指定的 `llm.provider`（若缺少 Key 会提示并继续向后找）；
2. `auto` 模式下依次探测环境变量里的 Key：DeepSeek → 百炼 → 硅基流动 → Kimi → 智谱 → OpenAI；
3. 本机 `127.0.0.1:11434` 运行着 Ollama 时，自动加入本地模型；
4. 以上都没有：**不使用大模型**，智能搜题降级为“网页搜索摘要”；`--solver llm` 会直接报错提示去配置 Key。

> 省钱提示：各家通常有新用户免费额度；若只想零成本体验，可先用 `--solver search` 或直接不配 Key 运行看网页摘要效果，再决定是否配置大模型。所有 Key 只保存在本机 `config.json`（或环境变量），脚本只会把它发送给你配置的接口域名。

---

## 六、使用方法

### 6.1 前置准备（重要）

1. 用 Microsoft Edge 打开学习通网页版，登录并进入对应课程。
2. 进入以下任一页面：
   - **作业列表页**（课程 → 作业）：用于 `detect` / `list` / `auto`；
   - **作业作答页**（点开某份未交作业后的答题界面）：用于 `fill` / `solve --from-page` / `export`。
3. **Edge 窗口保持可见、最大化，不要被其他窗口遮挡、不要最小化**（脚本用鼠标坐标点击与截图）。运行前建议关闭或移开置顶窗口。
4. 运行期间不要移动鼠标、不要操作键盘（读题干时会模拟点击空白处 + `Ctrl+A` / `Ctrl+C`，会短暂占用剪贴板，结束后恢复原内容）。

### 6.2 命令速查

| 命令 | 作用 | 是否需要特定页面 |
| --- | --- | --- |
| `python chaoxing_homework.py detect` | 检测 Edge 中学习通页面状态，并输出未交作业/题目编辑器信息 | 任意学习通页面 |
| `python chaoxing_homework.py list` | 列出作业列表中每份作业的名称与状态 | 作业列表页 |
| `python chaoxing_homework.py config` | 查看配置、旧缓存开关与可用大模型通道 | 不需要浏览器 |
| `python chaoxing_homework.py config --set-key deepseek sk-xxx` | 写入某厂商 API Key 并设为当前通道 | 不需要浏览器 |
| `python chaoxing_homework.py config --init` | 生成 `config.json` | 不需要浏览器 |
| `python chaoxing_homework.py config --clear-key` | 清空已保存的 provider/api_key | 不需要浏览器 |
| `python chaoxing_homework.py solve "题目文本"` | **单独测试智能搜题**：传入任意题目，打印答案与来源 | 不需要浏览器 |
| `python chaoxing_homework.py solve --from-page` | 读取当前作答页题干并逐题搜题打印（不填写） | 作业作答页 |
| `python chaoxing_homework.py fill --dry-run` | 演练：读题干、题库匹配、智能搜题、演示点击位置，不输入不保存 | 作业作答页 |
| `python chaoxing_homework.py fill` | 填写当前作答页（题库优先，未命中自动搜题），**不保存** | 作业作答页 |
| `python chaoxing_homework.py fill --save` | 填写后点击「暂时保存」（**不会**点「提交」） | 作业作答页 |
| `python chaoxing_homework.py auto --dry-run` | 从列表打开第一份未交作业演练 | 作业列表页 |
| `python chaoxing_homework.py auto --save --max 3` | 逐份打开未交作业、填写并「暂时保存」，最多 3 份 | 作业列表页 |
| `python chaoxing_homework.py export` | 导出当前作答页每道题的截图 | 作业作答页 |
| `python chaoxing_homework.py answers` | 在终端查看题库中的题目与参考答案 | 不需要浏览器 |
| `python chaoxing_homework.py run`（或双击 `run.bat`） | **零基础一键模式**：自动打开浏览器、引导进入作业列表、逐份完成所有未交作业并暂存，带悬浮控制窗（默认最多 99 份、默认 `--save`） | 作业列表页（或自动引导） |
| `python chaoxing_homework.py run --no-overlay` | 同上，但不显示悬浮控制窗（仅命令行） | 同上 |
| `python chaoxing_homework.py run --dry-run` | 一键模式演练：只读题/搜题并演示定位，不真正键入、不保存 | 同上 |
| `python chaoxing_homework.py --version` | 显示当前版本号 | — |
| `python chaoxing_homework.py 子命令 -h` | 查看子命令全部参数 | — |

### 6.3 参数说明

| 参数 | 适用子命令 | 说明 |
| --- | --- | --- |
| `--bank PATH` | `fill` / `auto` / `run` / `answers` | 指定题库 JSON 路径，默认同目录 `answers.json` |
| `--only 1,3,5` 或 `--only 4-6` | `fill` / `solve --from-page` | 只处理指定题号 |
| `--save` / `--no-save` | `fill` / `auto` / `run` | 填写后是否点击「暂时保存」；`run` 默认开启 `--save`，可用 `--no-save` 关闭 |
| `--dry-run` | `fill` / `auto` / `run` | 只演练，不真正键入、不保存（仍会读题干与搜题） |
| `--no-screenshot` | `fill` / `auto` / `run` | 不保存每道题填写后的截图 |
| `--max N` | `auto` / `run` | 最多处理多少份“未交”作业；`auto` 默认 2，`run` 默认 99（即全部） |
| `--no-overlay` | `run` | 不显示浏览器界面上的悬浮控制窗，只在命令行运行 |
| `--solver auto\|llm\|search\|bank` | `fill` / `auto`（`solve` 无 `bank`） | 智能搜题模式，见下表，默认 `auto` |
| `--stem-source auto\|clipboard\|ocr` | `fill` / `auto` / `solve --from-page` | 题干读取方式：`auto`=剪贴板优先、缺失题 OCR 兜底；`clipboard`/`ocr`=只用其一 |
| `--no-search` | `fill` / `auto` / `solve` | 不做网页搜索（大模型仅凭自身知识作答；`--solver search` 时无效） |
| `--no-cache` | `fill` / `auto` / `solve` | 不读取也不写入旧答案缓存（v2.4.0 起默认已关闭） |
| `--cache PATH` | `fill` / `auto` / `solve` | 旧缓存文件路径（已默认停用） |
| `--no-learn` | `fill` / `auto` / `run` | 智能搜题得到的新题不自动写入题库 `answers.json` |
| `--from-page` / `--course` / `--qtype` / `--json` | `solve` | 从作答页读题 / 指定课程与题型 / 额外输出 JSON |

`solver` 四种模式：

| 模式 | 行为 |
| --- | --- |
| `auto`（默认） | 题库命中（全题型）→ 用题库；未命中 → 大模型（文字题带网页搜索参考资料）→ 大模型不可用/失败时降级为网页搜索摘要；成功的新题自动写入题库 |
| `llm` | 题库命中 → 用题库；未命中 → 只调用大模型（不搜索），全部失败则该题无答案 |
| `search` | 题库命中 → 用题库；未命中 → 只用网页搜索摘要（不调用大模型） |
| `bank` | 仅题库，完全离线、不联网（等同 v1 行为；新题会被跳过并提示） |

### 6.4 典型流程示例

**场景 A：第一次使用，先测智能搜题**

```bash
python chaoxing_homework.py config
python chaoxing_homework.py config --set-key deepseek sk-你的Key   # 可选；不配则走网页摘要
python chaoxing_homework.py solve "请简述STM32中GPIO的基本功能。"
```

输出示例：

```
智能搜题通道: 大模型：DeepSeek 开放平台(deepseek-chat) + 网页搜索增强
===== 第 1 题 =====
题目: 请简述STM32中GPIO的基本功能。
来源: llm:deepseek
GPIO 是 STM32 的通用输入/输出端口，是芯片与外部电路交换数字信号的基本接口……
（1）输入模式：浮空输入、上拉/下拉输入、模拟输入……
```

**场景 B：手动打开一份作业，先演练再正式填**

```bash
python chaoxing_homework.py detect             # 确认是“作业作答”页
python chaoxing_homework.py fill --dry-run     # 读题干→匹配题库→搜新题，打印每道题来源与字数
python chaoxing_homework.py fill               # 正式填写（不保存），填完人工核对
# 核对无误后，由你本人点击「暂时保存」/「提交」，或执行下面命令（注意第八节风险提示）
python chaoxing_homework.py fill --save
```

`fill --dry-run` 的日志示例：

```
页面识别到 10 道题。
[助手] 剪贴板读取题干: 10/10 道
[助手] 智能搜题通道: 大模型：DeepSeek 开放平台(deepseek-chat) + 网页搜索增强
[助手] 答案准备情况: 10/10 道可用（题库(相似度100%)×8，llm:deepseek×2）
[助手]   第 1 题: [题库(相似度100%)] 132 字
...
[助手]   第 9 题: [llm:deepseek] 218 字
[助手] [dry-run] 将在 (xxx, yyy) 键入第 1 题答案（132 字）
```

**场景 C：只处理新题 / 只测试当前页搜题**

```bash
# 页面 10 题里有 8 题在题库，只想让脚本填第 9、10 题（自动搜题）
python chaoxing_homework.py fill --only 9-10 --dry-run

# 不填写，只把当前页每道题的题干搜一遍并打印答案与来源
python chaoxing_homework.py solve --from-page --course "课程名称"
```

**场景 D：从作业列表自动遍历所有“未交”作业**

```bash
python chaoxing_homework.py list            # 确认列表与状态
python chaoxing_homework.py auto --dry-run  # 演练：打开第一份作业并准备答案
python chaoxing_homework.py auto --save --max 2
```

**场景 E：导出现有题目截图 / 查看题库**

```bash
python chaoxing_homework.py export          # 保存到 screenshots/questions_日期_时间/
python chaoxing_homework.py answers         # 终端查看全部题目与参考答案
```

### 6.5 悬浮控制窗说明（v2.3.0 新增，`run` 模式）

运行 `run.bat` / `python chaoxing_homework.py run` 后，屏幕右下角（任务栏上方）会出现一个置顶小窗：

```
┌──────────────────────────────────────────┐
│ ● 学习通作业助手  v2.4.0              × │  ← 按住标题栏可拖动
├──────────────────────────────────────────┤
│ ● 正在作答：示例作业（3/10 题）          │  ← 当前状态（暂停时变为“❚❚ 已暂停｜…”）
│ 第 5 题 · 题库(相似度100%)               │  ← 当前动作 / 答案来源
│ ██████░░░░░░░░░░░░░░  3 / 10             │  ← 进度条 + 计数
│ [  暂停  ] [ 开始/继续 ] [   停止   ]    │  ← 控制按钮
└──────────────────────────────────────────┘
```

- **暂停**：立即停下（正在逐字键入时会在下一个字符前停住），状态变为“已暂停”；此时浏览器里已填的内容保持不动。
- **开始/继续**：从暂停处继续执行；运行中该按钮为灰色不可点。
- **停止**：中断整个任务（当前作业不保存、不提交），小窗显示“■ 已停止”，检查完页面后点同一位置的“关闭”按钮关掉小窗。
- 任务正常结束时小窗显示“● 全部完成”，5 秒后自动关闭；也可以在命令行窗口外看到全部日志。
- **不抢焦点**：小窗使用 Windows `WS_EX_NOACTIVATE` 样式，点「暂停/开始/继续/停止」时浏览器输入焦点不会被抢走，不会出现“后半段答案打进悬浮窗”的问题。
- **不挡鼠标**：如果脚本下一步要点击的坐标恰好被小窗覆盖，会先自动隐藏小窗、点击后再恢复显示；小窗本身也可以拖到别的位置。
- 关闭悬浮窗右上角「×」等同于停止任务再退出。
- 不想要悬浮窗：`python chaoxing_homework.py run --no-overlay`；或如果系统 Python 缺少 `tkinter`，会自动降级为纯命令行模式并给出提示。
- `fill` / `auto` / `solve` 等手动子命令不显示悬浮窗（命令行日志照常输出）。

---

## 七、工作原理

1. **窗口检测**：用 `uiautomation` 枚举桌面顶层 `WindowControl`，筛选标题含 “Edge” 的窗口；递归查找可见的 `DocumentControl`（含 iframe 文档），按文档名 `作业列表` / `作业作答` 判断页面类型。
2. **列表解析**：作业行是 `HyperlinkControl`，Name 形如 `作业标题 ; 已完成`、`作业标题 ; 未交`，据此识别状态并筛选“未交”项点击进入。
3. **题目定位**：作答页每道题是一个 Name 为 `题目 N.` 的 `GroupControl`，内部包含 UEditor 的 iframe（`DocumentControl`，约 993×187）。右侧答题卡题号是 `ListItemControl`（Name 为 `1`…`N`），点击即可跳到对应题目。
4. **题干读取**：学习通的题干文字不会出现在 UI Automation 文本树中，因此：
   - 先点击页面空白处（编辑器左侧边距内、按编辑器左边界计算的安全点）→ `Ctrl+A` → `Ctrl+C` → 读取剪贴板 → `parse_questions_from_text()` 按“行首题号 + 题型词 + 直到 UEditor 工具栏（段落格式/字体/字号）为止”的规则解析出每题题干；
   - 剪贴板不可用/解析缺失时，逐题跳到可视区域，截取编辑器上方约 140px 的题干区域，交给 Windows 内置 OCR（`Windows.Media.Ocr`，语言 `zh-Hans-CN`），由 `clean_ocr_stem()` 清理工具栏文字、题号与多余空格。
5. **答案准备**（`build_answer_plan`）：对每道题：
   - 有题干 → 与题库每题 `question` 归一化后算相似度（`difflib` + 包含关系），≥ 0.82 采用题库答案；
   - 未命中（v2.4.0 起全题型都先查题库）→ `SmartSolver.solve()`（缓存已关闭）：文字题先网页搜索（必应 / 搜狗 / 360 摘要，按关键词重合度排序）→ 组装提示词（课程、题型、题目、参考资料）→ 依次尝试可用大模型通道 → 成功后调用 `learn_question_to_bank()` 追加写入 `answers.json`；全部失败且 `--solver auto/search` 时输出网页摘要降级文本；
   - 题干没读到 → 退化为 v1 的“按题号取题库答案”。
6. **答案录入**：点击编辑器内部 → `user32.SendInput` 以 `KEYBDINPUT` + `KEYEVENTF_UNICODE` 逐字符发送键盘事件（down/up 成对），换行发送回车键。对页面来说是真实键盘录入，不触发粘贴事件，绕过“只能录入不能粘贴！”。
7. **保存与返回**：在 `作业作答` 文档内查找 Name 恰为 `暂时保存` 的 `HyperlinkControl` 并点击；`Alt+Left` 返回列表并轮询等待 `作业列表` 文档出现，遇到“离开此页”确认框会尝试点击“离开/Leave”或回车。
8. **状态刷新与作业去重（v2.3.0）**：列表行状态只把状态字段为“未交”的行视为待做（`待批阅/已完成/已提交/已批阅/已截止/已过期/已结束` 一律跳过）。每份作业暂存并返回列表后，自动向列表页发送 `F5` 刷新，等待列表重新出现并稳定，再重新读取状态；同时把刚处理的作业标题（去掉 ` ; 状态` 并去除空白后）加入本次运行的 `processed` 集合，`list_pending()` 会同时按“状态=未交”和“标题不在 processed 中”过滤。即使刷新失败或状态更新滞后，也绝不会再次进入同一份作业。
9. **悬浮控制窗（v2.3.0）**：`control_panel.py` 用标准库 `tkinter` 创建无系统标题栏的置顶小窗（`overrideredirect` + `-topmost`），放在主线程的 `mainloop` 中；实际任务放在工作线程里运行，通过 `TaskControl` 消息队列向界面推送状态，通过 `threading.Event` 实现暂停/继续，用 `TaskStopped` 异常在经过的检查点（逐字符键入、读题、搜题、点击、滚动、等待页面等）中断任务。小窗窗口句柄额外设置 `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`，点击按钮不激活窗口；脚本点击前会检查坐标是否落在小窗矩形内，若是则同步隐藏小窗、点击后恢复。

---

## 八、重要提示与已知限制

1. **本脚本不会提交作业**：不包含查找或点击「提交」按钮的代码；`--save` 只点「暂时保存」。
2. **⚠️ 关于“暂时保存”的实际效果**：不同学校/课程对学习通「暂时保存」的后台设置可能不同。部分环境下点击「暂时保存」后，返回列表时作业状态会由“未交”变为**“待批阅”**（即平台可能把保存记为已提交待批阅），且学生端通常无法自行撤回，只能联系任课教师“打回重做”或重置。**如果希望保留“由本人检查后再提交”的环节，请不要加 `--save`，用 `fill` 填完后人工核对，再由你本人决定是否保存或提交。**
3. **智能搜题的质量取决于通道**：
   - 配置了大模型 Key：答案连贯、可直接使用，但 AI 仍可能出错，**请人工核对**，尤其计算题、专业术语、定义边界；
   - 未配置 Key：只有“网页搜索摘要”，是零散片段、并非成文答案，仅供人工整理参考（脚本日志与会输出都会标注 `search:网页摘要`）；
   - `--solver search` / 无 Key 时依赖必应/搜狗/360 的网页 HTML 结构，若引擎改版或网络受限可能取不到结果（会自动跳过该引擎）。
4. **题干读取的局限**：
   - 剪贴板方式依赖学习通页面允许 `Ctrl+A` 复制；若页面屏蔽复制或改版，会自动回落到 OCR；
   - Windows OCR 对中文正文识别较好，但**对拉丁字母缩写容易误识别**（例如部分拉丁字母缩写可能被识别成符号），且数学公式/上下标/图片题干无法可靠识别；遇到 OCR 题干异常时，建议先看 `fill --dry-run` 日志，必要时手动用 `export` 对照并整理进 `answers.json`；
   - 若 OCR 组件不可用（非中文系统且未装中文 OCR 语言包），会退化为按题号取题库。
5. **题型支持范围**：简答/论述/名词解释/计算题通过 UEditor 逐字键入；单选、多选、判断题由大模型只输出选项字母后自动点击对应选项（依赖页面 UIA 能读到选项控件）。附件上传、连线、排序等特殊题型不支持，遇到时会跳过并在日志标记。
6. **联网与隐私**：启用智能搜题时，题干文本会发送给搜索引擎（必应/搜狗/360）；配置了大模型通道时，题干与搜索摘要会发送给你配置的模型接口（如 DeepSeek）。如题目涉密或个人介意，请使用 `--solver bank` 或 `--no-search` / 不配置 Key。`config.json` 中保存 API Key，请勿把该文件提交到公开仓库或发给他人。
7. **仅支持 Microsoft Edge 桌面版**：靠 Edge 窗口标题含 “Edge” 识别；Chrome、Firefox 或其他语言版 Edge 需调整 `find_edge_window()`。
8. **依赖屏幕坐标与窗口可见性**：运行中 Edge 必须处于前台且不被遮挡，不能最小化；多显示器/缩放环境下如坐标偏移，请保证 Edge 在主显示器最大化。
9. **输入速度**：Unicode 逐字符键入约 0.004 秒/字符，一份 10 题约 2400 字约需 15～30 秒；开启智能搜题时，新题还需要额外的搜索/模型响应时间（每道新题通常数秒，首次带搜索增强稍慢）。
10. **不会读取/修改账号信息**：脚本只模拟键鼠、读取 UIA 控件位置/名称、读写剪贴板与本地配置/缓存，不读写浏览器 Cookie，不上传账号信息。

---

## 九、常见问题（FAQ）

**Q1：提示“未找到 Microsoft Edge 窗口”？**
请确认 Edge 正在运行且窗口标题包含 “Edge”；确认脚本与 Edge 处于同一权限级别（都是普通用户或都是管理员）。

**Q2：提示“当前不是作业作答页（state=other）”？**
当前 Edge 标签页需是学习通的作业列表（文档名 `作业列表`）或作答页（文档名 `作业作答`）；切到对应页面后重新运行。

**Q3：日志显示“剪贴板读取题干: 0/10 道”怎么办？**
脚本会自动尝试 OCR（`auto` 模式）。可观察后续是否有“OCR 识别题干: N/10 道”。若仍为 0：确认页面最大化未被遮挡；尝试 `--stem-source ocr` 或 `--stem-source clipboard` 单独排查；中文版 Windows 才有内置中文 OCR。

**Q4：OCR 识别出的题干有错字（如 IIC 变成奇怪符号）导致搜题不准？**
优先确保剪贴板方式可用（它是精确文本）。若只能 OCR，可考虑把常见题干手动整理进 `answers.json`（`question` 字段用于相似度匹配），或把 OCR 得到的文本用 `solve "手动修正后的题目"` 单独搜。

**Q5：未配置大模型 Key 时，脚本给的答案为什么是一段段网页摘要？**
这是零配置降级模式。按第五节配置任一厂商 Key 后重新运行即可得到成文答案；`config` 可查看当前可用通道。

**Q6：大模型调用报 401 / 402 / 429 / 超时？**
401 多为 Key 错误或未开通；402/429 多为余额不足或限流；超时可调大 `config.json` 的 `llm.timeout`。脚本会自动尝试下一个已配置通道，失败后降级为网页摘要。可用 `solve "题目"` 单独排查。

**Q7：填写时提示“只能录入不能粘贴！”？**
本脚本不使用剪贴板粘贴答案（剪贴板只用于读题干，不用于输入），正常不会触发；手动测试粘贴则会看到该提示，点掉即可。

**Q8：运行后鼠标乱跑/想立刻停止？**
运行 `run` 时直接点悬浮窗上的「停止」按钮（暂停可点「暂停」，之后可「开始/继续」）；任何模式下都可以把鼠标快速移到屏幕左上角（0,0）触发 pyautogui FAILSAFE 异常并终止，必要时直接关闭终端窗口。

**Q9：自动模式处理了几份就停了？**
`auto` 默认 `--max 2`；不指定 `--save` 时只处理第一份（避免未保存离开导致答案丢失）；返回列表失败（如浏览器停留在确认框）也会停止。

**Q10：作业已被提交/待批阅，能撤回吗？**
脚本没有提交和撤回能力；如状态变为“待批阅”，学生端无法撤回，请联系任课教师说明情况，请求“打回重做”或重置。

**Q11：不想让脚本联网 / 不想用大模型？**
用 `--solver bank` 完全离线只匹配题库；或 `--solver search` 只用网页摘要；`--no-search` 关闭网页检索仅用大模型自身知识；`--no-learn` 禁止新题写入题库（只看不写）；旧缓存默认已关闭。

**Q12：为什么第一份作业写完（未提交、状态已变成“待批阅/已完成”）后，脚本以前会再进去重写一遍？**
旧版返回列表后没有刷新页面，学习通列表还保留着旧的“未交”文字，脚本就再次点了同一行。v2.3.0 已修复：① 返回列表后自动按 F5 刷新并等待新状态；② 每份处理完的作业标题记入 `processed` 去重集合，即使状态没刷新也不会再次进入；③ 只有状态明确是“未交”的行才会被处理，“待批阅/已完成/已提交/已批阅/已截止”等一律跳过。

**Q13：悬浮窗按钮点了没反应 / 悬浮窗不见了怎么办？**
确认使用的是 v2.3.0 及以上的 `control_panel.py`，并且是通过 `run`（`run.bat`）启动的（`fill`/`auto` 不显示悬浮窗）。小窗默认在屏幕右下角、任务栏上方，可按住标题栏拖回屏幕内；若被浏览器全屏遮住可退出全屏（F11）。如果 Python 缺少 `tkinter`，启动时会提示并自动以命令行模式继续运行，功能不受影响。

---

## 十、答案缓存 solved_cache.json 说明（v2.4.0 起已停用）

> v2.4.0 起旧缓存默认停用（`config.json` 中 `cache.enabled=false`，答题流程强制不读写缓存；运行中不再生成该文件）。以下内容仅作历史说明与手动重新启用时的参考，如不需要可直接删除旧的 `solved_cache.json`。

```json
{
  "version": 1,
  "updated_at": "2026-12-17T12:50:00",
  "items": {
    "归一化题干（去标点空格、小写）": {
      "question": "清洗后的题干",
      "qtype": "简答",
      "answer": "大模型生成的答案",
      "source": "llm:deepseek",
      "provider": "DeepSeek 开放平台(deepseek-chat)",
      "created_at": "2026-12-17T12:50:00"
    }
  }
}
```

- 只有大模型成功生成的答案会写入缓存；网页摘要降级结果不缓存（便于下次配置 Key 后重新得到成文答案）。
- 想重搜某题：删除该条目或使用 `--no-cache`；想清空缓存：直接删除 `solved_cache.json`。
- 缓存的键是归一化题干，同一道题即使标点/空格略有不同也能命中。

---

## 十一、打包为 Windows 软件（PyInstaller）

代码已适配打包，直接使用仓库根目录的 `build.spec` 即可：

```bash
python -m pip install pyinstaller
pyinstaller build.spec --noconfirm
```

产物为 `dist/ChaoxingHelper/` 目录（`ChaoxingHelper.exe` + 依赖），**把整个目录压缩成 zip 分发**，不要只发单个 exe。打包后的行为：

- **双击 exe 直接进入一键模式 `run`**（带悬浮控制窗）；在命令行带参数运行仍按子命令执行。
- **数据目录**：`%APPDATA%\ChaoxingHelper`（`config.json`、`answers.json`、`screenshots\`、`logs\`）；可用环境变量 `CHAOXING_DATA_DIR` 指向别处（例如绿色便携版指向 exe 旁的 `data` 目录）。
- **只读资源**：`answers.json`、`config.example.json` 随包附带（`_MEIPASS`），首次运行时把 `answers.json` 复制到数据目录；之后用户修改题库不会在升级时被覆盖。
- **无控制台窗口**：`console=False`，标准输出/错误自动重定向到 `%APPDATA%\ChaoxingHelper\logs\app_日期.log`，方便排错。
- **交互确认**：无控制台环境下需要“按回车继续”时，改用系统原生弹窗（确定 / 取消）。
- 支持 `assets/icon.ico` 作为程序图标（存在则自动使用）。

**分发前检查清单**：仓库中不得包含 `config.json` 与真实 API Key；`answers.json` 请使用通用示例题库；README 保留免责声明；Release 附 SHA256 校验值与已知问题说明。

---

## 十一、版本记录

| 版本 | 日期 | 说明 |
| --- | --- | --- |
| v1.0.0 | 2026-12-17 | 首个版本：Edge/学习通页面检测、作业列表解析、按题号定位 UEditor 并 Unicode 键入答案、暂时保存、自动遍历未交作业、题目截图导出、内置示例题库与 README |
| v2.0.0 | 2026-12-17 | 接入智能搜题：新增 `smart_solver.py`（题干归一化/相似度匹配、必应/搜狗/360 网页搜索、OpenAI 兼容大模型客户端、答案缓存）；新增题干读取（剪贴板整页复制 + Windows 内置 OCR 兜底）；新增 `solve`、`config` 子命令与 `--solver` / `--stem-source` / `--no-search` / `--no-cache` / `--cache` 参数；`fill`/`auto` 改为“题库优先、新题自动搜题”；更新 README |
| v2.1.0 | 2026-12-17 | 新增零基础一键模式 `run` 子命令与 `run.bat` / `双击这里开始做作业.bat`（自动找 Python、winget 安装、pip 安装依赖、执行 `run`）；无参数运行不再报 `required: cmd`；兼容 `py` 启动器 |
| v2.2.0 | 2026-12-17 | 修复 `get_editors` 按 UIA 遍历顺序配对错误（改为按屏幕矩形包含关系配对）；支持单选/多选/填空/判断混合题型分发；重写题目文本解析器（节标题门控、题末选项解析、去工具栏噪声）；重新填写前清空编辑器 |
| v2.3.0 | 2026-12-17 | 新增 `control_panel.py` 悬浮控制窗（进度条 + 暂停/开始·继续/停止，`WS_EX_NOACTIVATE` 不抢焦点，遮挡自动隐藏）；`run` 默认启用并新增 `--no-overlay`；修复已完成/待批阅作业被重复进入：列表仅处理“未交”、每份完成后 F5 刷新状态、`processed` 标题去重 |
| v2.3.1 | 2026-12-17 | 修复悬浮控制窗模式下工作线程未初始化 COM 导致 `WinError -2147221008 尚未调用 CoInitialize` / `Can not load UIAutomationCore.dll` 的问题：工作线程改为在 `auto.UIAutomationInitializerInThread()` 上下文中运行 `_run_task` |
| v2.4.0 | 2026-12-17 | 关闭旧缓存（默认配置与 config.json 的 `cache.enabled=false`，答题计划强制 `use_cache=False`）；题库优先扩展到单选/多选/判断/填空题，新增选择题答案校验与选项重映射；智能体答出的新题自动写入 `answers.json`（新增 `--no-learn`）；支持把历史缓存中的已答题目导入题库 |
| v2.4.2 | 2026-12-17 | 通用化：`run` 的等待提示改为通用文案「进入你的课程 → 点「作业」→ 停在作业列表页面」，不再读取/显示题库里的课程名；`answers.json` 的 `course` 元数据改为「通用」；示例注释中的具体课程/作业名改为通用示例 |
| v2.4.1 | 2026-12-17 | 适配打包：新增 `app_paths.py`（源码运行=脚本目录，打包后数据目录 `%APPDATA%\ChaoxingHelper`、只读资源 `_MEIPASS`，可用 `CHAOXING_DATA_DIR` 覆盖；首次释放示例题库）；无控制台模式日志重定向到 `logs/`；双击 exe（无参数）直接进入 `run`；无 stdin 时用原生弹窗确认；OCR 子进程隐藏窗口；新增 `build.spec` 与 `.gitignore` |
