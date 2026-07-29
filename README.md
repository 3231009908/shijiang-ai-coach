<div align="center">

# 试讲镜 · ShiJiang Coach

### 教师资格证面试 AI 模拟试讲与证据化复盘

把一次练习，变成一份能定位到原话、时间点和下一步动作的训练报告。

![Python](https://img.shields.io/badge/Python-3.10--3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688?logo=fastapi&logoColor=white)
![React](https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=111827)
![FunASR](https://img.shields.io/badge/ASR-FunASR-F97316)
![Local first](https://img.shields.io/badge/AI-local--first-1D4ED8)
![Privacy](https://img.shields.io/badge/data-private_by_default-166534)

</div>

![试讲镜首页](docs/images/home.png)

## 为什么做“试讲镜”

很多练习工具最后只留下一个分数，但备考者真正需要知道的是：

- 哪一句话暴露了问题？
- 问题发生在试讲的哪个阶段？
- 是表达、结构，还是教学内容的问题？
- 下一轮应该具体改什么？

试讲镜围绕“**结论—证据—行动**”组织报告：诊断尽量关联原话和音频时间点，再生成一轮可执行的训练处方。它不是教师资格证面试的官方评分系统，而是一套面向日常刻意练习的 AI 辅助工具。

## 核心能力

- **完整练习闭环**：抽题、备课、计时试讲、处理、报告、历史回看。
- **证据化诊断**：将判断关联到转写原文、课堂环节与音频时间点。
- **多维复盘**：覆盖课堂结构、表达与声音、内容质量、改进动作。
- **本地优先路由**：ASR 与 LLM 都优先调用本地服务，失败后再按配置回退到云端。
- **统一 ASR 契约**：本地 FunASR、阿里云百炼 Fun-ASR 和原有本地 CLI 输出会被归一化，后续评估流程无需感知来源。
- **隐私友好**：录音、数据库、完整题库、运行产物和密钥配置默认不进入 Git。
- **演示模式**：无需模型和 API，即可使用仓库内的合成数据浏览主要页面。

![试讲诊断报告](docs/images/report.png)

<details>
<summary>查看移动端报告效果</summary>

<br>

<img src="docs/images/report-mobile.png" alt="移动端试讲报告" width="390">

</details>

## 工作流程

```mermaid
flowchart LR
    A["浏览器录音"] --> B["FastAPI 会话服务"]
    B --> C{"ASR 路由"}
    C -->|"优先"| D["本地 FunASR"]
    C -->|"回退"| E["阿里云 Fun-ASR"]
    D --> F["统一转写与时间戳"]
    E --> F
    F --> G["课堂环节切分"]
    G --> H["多评审诊断"]
    H --> I["证据校验与报告生成"]
    I --> J["可回听的训练报告"]
```

后端把模型调用拆为 `segmenter`、`judge` 和 `report` 三类角色。每个角色可以映射到不同模型，也可以通过 OpenAI-compatible 接口在本地模型与 DeepSeek 等云端服务之间切换。

## 快速开始

### 1. 环境要求

- Python 3.10–3.12
- Node.js 20+
- FFmpeg（用于浏览器录音转码）
- 可选：NVIDIA GPU（运行本地 ASR/LLM）

### 2. 启动演示界面

演示模式只读取 `web/src/mock/` 中的合成数据，不需要 API 密钥。

```powershell
cd web
npm install
$env:VITE_USE_MOCK = "true"
npm run dev
```

打开 <http://localhost:5173>。

### 3. 启动真实后端

```powershell
# 在项目根目录执行
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r server\requirements.txt

Copy-Item server\config\asr.example.yaml server\config\asr.yaml
Copy-Item server\config\llm.example.yaml server\config\llm.yaml

.\.venv\Scripts\python -m uvicorn server.main:app --reload --port 8000
```

另开一个终端启动前端：

```powershell
cd web
npm install
npm run dev
```

访问 <http://localhost:8000/api/health> 可以查看 ASR 与 LLM 的配置状态；响应不会回显密钥。

## 配置本地与云端模型

默认公开模板采用本地优先顺序：

```text
ASR：本地 FunASR → 阿里云百炼 Fun-ASR
LLM：本地 OpenAI-compatible 服务 → DeepSeek API
```

配置文件只保存在本机：

- `server/config/asr.yaml`
- `server/config/llm.yaml`

密钥通过环境变量注入，不要直接写进 YAML：

```powershell
$env:DASHSCOPE_API_KEY = "your-key"
$env:ALIYUN_BAILIAN_WORKSPACE_ID = "your-workspace-id"
$env:DEEPSEEK_API_KEY = "your-key"
```

本地 FunASR 的启动方式、阿里云临时文件上传流程、模型路由字段和迁移说明见 [配置指南](docs/configuration.md)。云端 Fun-ASR 适配器已覆盖“临时上传—异步提交—状态轮询—时间戳归一化”的完整流程。

## 项目结构

```text
.
├─ engine/                 # 评估契约、JSON Schema、提示词与校验器
├─ scenario/               # 试讲场景与评分维度配置
├─ server/
│  ├─ config/              # 可公开的配置模板；真实配置被忽略
│  ├─ pipeline/            # ASR、LLM、离线与编排流水线
│  ├─ routers/             # FastAPI 路由
│  └─ tests/               # 后端单元与契约测试
├─ web/                    # React + Vite 前端
├─ examples/               # 合成题目和转写样例
├─ docs/                   # 配置说明与项目截图
└─ scripts/                # 本地服务辅助脚本
```

本地运行时目录不会上传：

| 路径 | 内容 | Git 策略 |
|---|---|---|
| `data/` | 录音、会话、SQLite、完整题库 | 忽略 |
| `database/` | 历史转写与分析数据 | 忽略 |
| `deliver/` | 本地导出物 | 忽略 |
| `models/`、`checkpoints/` | 模型权重 | 忽略 |
| `server/config/*.yaml` | 真实服务地址与密钥引用 | 只提交 `*.example.yaml` |
| `examples/` | 人工编写的合成样例 | 提交 |

## 测试与构建

```powershell
# 后端
.\.venv\Scripts\python -m unittest discover -s server\tests -v

# 前端
cd web
npm run build
```

`.github/workflows/ci.yml` 会在提交和拉取请求中执行同样的后端测试与前端构建。

## 当前边界

- 报告是训练参考，不代表考试机构或真实考官结论。
- 当前主要分析音频、转写和教学内容，不评价板书、肢体动作与镜头表现。
- 云端模型会把相应内容发送给所配置的服务商；重视隐私时请仅启用本地后端。
- 示例题目、转写和报告均为演示用途，不包含真实用户数据。

## 参与开发

欢迎提交 Issue 或 Pull Request。开发约定见 [CONTRIBUTING.md](CONTRIBUTING.md)，安全问题请按 [SECURITY.md](SECURITY.md) 中的方式处理。

如果这个项目能帮你把下一次试讲练得更具体，欢迎点一个 Star。
