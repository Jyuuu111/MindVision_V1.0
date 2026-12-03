# MindVision 知澜智析

MindVision 是面向事实核查与舆情分析的多智能体工作台。用户可以在对话中交办任务，也可以在表单中指定材料范围和专业成员。两种入口共用同一执行服务，可以逐步查看任务进度、引用依据及报告。

## 界面预览

以下截图来自独立的空库环境。

![智能体对话首页](docs/images/02-home.png)

| 登录 | 智能体中心 |
| --- | --- |
| [![登录页](docs/images/01-login.png)](docs/images/01-login.png) | [![智能体中心](docs/images/03-agents.png)](docs/images/03-agents.png) |

## 功能

- **智能体对话**保存会话、用户提供的材料与任务上下文，展示工具调用和成员回执，支持直接打开关联的专业分析任务。
- **手动分析与任务中心**支持真假研判和舆情分析。用户可限定材料范围，查看逐步耗时与失败记录，按需暂停、审批和恢复。
- **智能体中心**按任务域展示专业成员。新增成员的职责、提示词、配置和版本由统一登记项描述。
- **材料与知识库**支持手动导入、全文搜索、知识文件上传和来源候选审核。联网检索使用系统设置中配置的搜索服务。需要登录的平台采集由独立的采集服务提供。
- **分析报告**可从结论回查引用材料，支持下载 Markdown、HTML 和 PDF。运行与审计信息在任务及审计界面查看。

## 架构

```mermaid
flowchart LR
    UI["Next.js 工作台"] --> API["FastAPI 业务网关"]
    API --> DB[("PostgreSQL")]
    Worker["异步 Harness Worker"] <--> DB
    Worker --> Models["云端模型 / 本机 Ollama"]
    Worker --> MCP["检索、知识、报告 MCP"]
    API --> Storage["Redis / Qdrant / MinIO"]
```

任务阶段保存输入、锁定的证据版本和成员回执。发生中断时，Worker 可继续使用已保存的步骤结果。外部请求结果未知时，用户可以核对记录，再确认是否单独重试该步骤。

## 本地启动

需要 Docker Engine 或 Docker Desktop、Linux 容器和 Docker Compose v2.24 或更新版本。镜像目标为 Linux amd64，ARM64 环境需要 amd64 模拟。

1. 将 [`.env.example`](.env.example) 复制为 `.env`，为管理员、PostgreSQL 和 MinIO 分别填入独立的密码。建议使用随机十六进制字符，便于在 Compose 和数据库连接中使用。
2. 在项目根目录拉取依赖并构建应用。

   ```bash
   docker compose pull postgres redis minio qdrant
   docker compose -f compose.yaml -f compose.build.yaml build
   docker compose up -d --no-build --pull never --wait
   ```

3. 打开 [本地工作台](http://127.0.0.1:3000/login)。初始账号为 `admin`，密码为 `.env` 中配置的 `MINDVISION_ADMIN_PASSWORD`。已初始化的数据库保留原有账号密码。端口可通过 `MINDVISION_PORT` 调整。

首次运行会创建空的业务库及知识库目录。数据库、配置和报告保存在 Docker 卷中。执行 `docker compose down` 可停止服务并保留这些卷。

### 配置模型和检索

- 在**系统设置**中填写模型服务地址、模型名称和访问密钥，或将 [`runtime.env.example`](runtime.env.example) 复制为 `runtime.env` 后填写。可在同一页面配置支持的搜索服务。使用知识库语义检索前，需另外配置 Embedding 服务。
- 安装并运行 Ollama 后，可在手动分析的**协作与执行选项**中，为专业任务选择本地 `qwen3.5:9b`。Docker Desktop 默认通过 `host.docker.internal:11434` 访问宿主机。其他部署可设置 `MINDVISION_OLLAMA_BASE_URL` 为容器能访问的兼容接口地址。
- 本机情感分析默认使用词典模式。可选模型的权重由部署方自行提供。

### 试用任务恢复

可通过浏览器在手动分析中勾选「锁定材料后暂停」，或在配置好 Ollama 后运行下列示例。脚本会提示输入登录密码，使用内置的虚构材料。

```bash
python tools/recovery_demo.py --wait
python tools/recovery_demo.py --run-id YOUR_RUN_ID --resume --wait
```

如需测量本机模型的流式响应，可运行 `python infra/ollama_probe.py --concurrency 1 2 --rounds 3`，查看首段可见输出、响应耗时和聚合吞吐。两个脚本都支持 `--help`。

## 开发入口

| 模块 | 源码 |
| --- | --- |
| 页面、交互和接口客户端 | [apps/web-admin](apps/web-admin) |
| API、鉴权、数据模型 | [apps/api-server/app](apps/api-server/app) |
| 对话编排、专业任务图与 Worker | [apps/api-server/app/services](apps/api-server/app/services) · [harness_worker.py](apps/api-server/app/harness_worker.py) |
| 成员注册、提示词和既有 Harness 工作流 | [services/orchestrator-service/app](services/orchestrator-service/app) |
| 检索、知识库和报告工具 | [search-mcp](services/search-mcp) · [knowledge-mcp](services/knowledge-mcp) · [report-mcp](services/report-mcp) |
| 容器设置和依赖锁定 | [compose.yaml](compose.yaml) · [infra/docker](infra/docker) |

这是源码发布包，附带构建配置、示例配置、测试代码及三张展示截图。业务数据、历史运行与报告、论文资料、会话凭据、访问密钥、模型权重和容器镜像由部署方在自己的环境中维护。

