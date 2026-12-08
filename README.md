# 文档解析与向量检索器

一个本地运行的 Python 文档解析 Demo，提供拖拽上传页面和 REST API。普通文档直接提取文字；扫描 PDF 和图片自动使用 RapidOCR（PP-OCRv6 / ONNX Runtime）识别，并可进一步切分、向量化和语义检索。

## 知识库能力

- 两阶段流程：先解析/OCR 并确认原文，再预览切片并确认向量化
- 智能结构、固定 Token、页面/文档单元、本地语义、表格行、百炼大模型边界切分
- 切分方式和参数自动记忆
- 用户自定义文本、数字、日期、布尔和标签字段
- 扫描件 OCR 完成后可使用百炼检查疑似人名、金额、日期、编号、单位、乱码和语义冲突
- 字段模板及默认值持久化，创建/更新时间由系统生成
- `BAAI/bge-small-zh-v1.5` 本地向量化
- SQLite 保存业务数据，Qdrant Local 保存向量
- 后台任务进度、切片预览和语义搜索
- 解析完成后根据文档结构自动推荐切分方式，用户仍可修改方式和参数
- SQLite 持久任务队列：记录步骤、心跳、重试次数，服务重启后恢复未完成任务
- 文档、解析、OCR、切分和向量索引采用不可变版本谱系，可通过 API 查看处理来源
- 同一原始文件使用不同处理参数会形成同一“文档族”的独立版本，不覆盖历史结果
- 每个文档族仅有一个当前发布版本；默认检索只命中当前版本，可显式回滚历史版本

## 企业可靠性与安全预检

- 上传文件同时校验后缀、MIME、文件头签名和 Office ZIP 内部结构
- PDF 检查加密、损坏和页数；Office 检查解压体积和异常压缩比
- 图片检查真实编码、像素规模和多帧数量，手机照片自动应用 EXIF 方向
- API 进程不直接执行文档解析：默认由独立 Python 子进程处理，并设置超时与线程上限
- 高风险文件验证失败后进入 `data/quarantine`，不会交给格式提取器
- ClamAV 为可选能力，默认关闭以保持开箱即用；启用后扫描失败或发现风险都会停止处理
- OCR 保存页级置信度、质量评分、问题和文字坐标；低质量页面会提示人工复核
- 原文、表格和切片快照写入 `data/artifacts/{version_id}`，数据库同时保存 SHA-256 和处理配置
- 本地解析/向量任务失败可按重试预算恢复；可能计费的云端任务在状态不确定时不会自动重放

可选启用 ClamAV：

```powershell
$env:DOCUMENT_PROCESSOR_CLAMAV_ENABLED="1"
```

启用前需确保本机已经安装并能执行 `clamscan`。`GET /api/v1/health` 会显示扫描器是否启用和是否可用。

## 表格结构化能力

- 解析完成后进入“表格结构化处理”，选择“自动识别列”可按原表列名和数据行处理，也可选字段模板做归一化
- Excel、CSV、Word 和 PowerPoint 原生表格保留工作表、行、列和来源位置
- 扫描表格可选择图片或 PDF 页，由百炼直接读取原图并按统一行列格式返回。已明确识别为无表格的页面会保留其处理结果
- 自定义字段模板支持文本、整数、数字、金额、日期、日期时间、布尔和枚举类型
- 可让百炼根据表格样例建议字段，也可手动创建并复用模板
- 默认使用 `qwen3.7-plus`，可切换 `qwen3.8-flash` 经济模式或兼容模型
- 大表格按 40 行分批处理；表格、模板、原始行和结果均支持服务端翻页
- 每条结果保存来源行、原文证据、置信度、类型校验问题和人工修正记录
- 支持 JSON、CSV、XLSX 导出，并防止表格公式注入
- 所有百炼操作都必须在页面明确勾选云端传输确认
- 表格采用三级提取：Office/CSV 原生单元格 → PDF 本地版面和表格线恢复 → OCR 页面视觉候选
- “自动识别列”模式中，原生单元格和 `pdf_layout` 表格在本机处理。用户选择原图识别时，只向百炼发送选定的页面
- 校验后的表格数据可以“按行发布到检索”。每条完整数据行带列名和来源位置独立入库，新版本全部写入成功后才切换检索
- 单页默认 60 秒，表格任务默认 300 秒，分别用 `BAILIAN_STRUCTURE_PAGE_TIMEOUT_SECONDS`、`BAILIAN_STRUCTURE_JOB_TIMEOUT_SECONDS` 配置。继续失败任务会跳过已完成批次

### 可选：阿里云百炼切分

百炼默认使用 `qwen-flash`，只返回连续原句的边界，程序再从原文重建切片，不接受模型改写的正文。表格不发送到大模型，始终在本地按“表头 + 完整行”切分。

建议使用标准环境变量：

```powershell
[Environment]::SetEnvironmentVariable("DASHSCOPE_API_KEY", "你的 Key", "User")
```

为兼容现有配置，程序也会读取名为 `codex` 的环境变量。优先级为 `DASHSCOPE_API_KEY` 高于 `codex`。只有在页面选择“百炼大模型边界切分”、勾选云端传输确认并点击生成预览时，才会发起可能计费的请求。

OCR 语义检查默认使用 `qwen-plus`，也可选择 `qwen-flash` 经济模式。模型只返回疑似问题、原文片段、建议、类型、置信度和原因，程序不会自动覆盖 OCR 原文。模型返回的原文片段若无法在文档中逐字匹配，会被拒绝。

首次使用向量功能前，可把模型下载到项目内：

```powershell
.\lang_env\Scripts\hf.exe download BAAI/bge-small-zh-v1.5 --local-dir data\models\bge-small-zh-v1.5
```

## 支持格式

- PDF：`.pdf`，逐页检查文字层，无文字页面自动 OCR
- Word：`.docx`
- Excel：`.xlsx`、`.xlsm`、`.xls`
- PowerPoint：`.pptx`
- 扫描图片：`.png`、`.jpg`、`.jpeg`、`.bmp`、`.tif`、`.tiff`
- 表格文本：`.csv`
- 网页：`.html`、`.htm`
- 纯文本和配置：`.txt`、`.md`、`.json`、`.xml`、`.yaml`、`.ini` 等

旧版二进制 `.doc` 和 `.ppt` 暂不支持。

## 从源码安装

在 Windows 安装 Python 3.12 后，在项目目录执行：

```powershell
py -3.12 -m venv lang_env
.\lang_env\Scripts\python.exe -m pip install -r requirements.txt
```

源码包包含应用、网页静态资源和测试。数据库、原始文档、密钥和本地模型缓存由运行环境管理。首次运行 OCR 或向量模型时可能需要联网下载模型。

## 启动 Web 页面

项目已使用 `lang_env` 虚拟环境：

```powershell
.\lang_env\Scripts\python.exe -m uvicorn web_app.app:app --host 127.0.0.1 --port 8000
```

开发时自动重载：

```powershell
.\lang_env\Scripts\python.exe -m uvicorn web_app.app:app --reload --host 127.0.0.1 --port 8000
```

打开：

- 上传页面：<http://127.0.0.1:8000>
- API 文档：<http://127.0.0.1:8000/docs>

页面支持点击或拖拽单个文件，先解析并查看原文，然后选择切分策略、预览切片，最后确认向量化和语义搜索。

## API

### 上传解析

```http
POST /api/v1/documents/parse
Content-Type: multipart/form-data
```

表单字段名为 `file`。示例：

```powershell
curl.exe -X POST "http://127.0.0.1:8000/api/v1/documents/parse" `
  -F "file=@D:\documents\scan.pdf"
```

响应会包含文字、耗时以及 OCR 页码：

```json
{
  "filename": "scan.pdf",
  "extension": ".pdf",
  "content": "--- 第 1 页 ---（OCR）\n识别后的文字",
  "character_count": 123,
  "elapsed_ms": 1680,
  "ocr": {
    "used": true,
    "engine": "RapidOCR (PP-OCRv6 / ONNX Runtime)",
    "ocr_pages": [1],
    "total_pages": 1
  }
}
```

其他接口：

- `GET /api/v1/formats`：支持格式和限制
- `GET /api/v1/health`：服务与 OCR 状态
- `GET /api/v1/chunking/options`：切分方式和上次使用的默认配置
- `GET /api/v1/llm/status`：百炼是否已配置及当前模型（不返回 Key）
- `GET|POST|PATCH /api/v1/metadata-fields`：自定义元数据字段模板
- `POST /api/v1/documents`：异步解析/OCR，不切分、不向量化
- `POST /api/v1/documents/{document_id}/chunks/preview`：生成并保存切片预览
- `POST /api/v1/documents/{document_id}/indexes`：将用户看到的预览切片向量化
- `POST /api/v1/documents/{document_id}/ocr-reviews`：创建 OCR 语义检查任务
- `GET /api/v1/ocr-reviews/{review_id}`：查看检查进度、错误类型、Token、费用和问题清单
- `GET /api/v1/documents/{document_id}/ocr-reviews`：查看文档历史检查任务
- `POST /api/v1/documents/index`：异步解析、切分并建立向量索引
- `GET /api/v1/jobs/{job_id}`：索引任务进度
- `GET /api/v1/documents/{document_id}/chunks`：切片预览
- `GET /api/v1/documents/{document_id}/chunking-recommendation`：读取自动切分建议及原因
- `GET /api/v1/documents/{document_id}/lineage`：查看文档、切分、索引和产物版本谱系
- `POST /api/v1/documents/{document_id}/activate`：将已完成索引的历史版本设为文档族当前版本
- `GET /api/v1/documents/{document_id}/ocr-pages/{page}`：查看 OCR 页质量及文字坐标证据
- `POST /api/v1/jobs/{job_id}/retry`：重新执行可恢复的失败任务
- `PATCH /api/v1/documents/{document_id}/metadata`：修改文档元数据
- `POST /api/v1/search`：语义搜索和元数据过滤
- `GET /api/v1/documents/{document_id}/tables`：分页查看文档中的表格
- `GET /api/v1/tables/{table_id}/rows`：分页预览表格原始行
- `GET|POST /api/v1/structure-templates`：分页查看或创建结构化字段模板
- `POST /api/v1/documents/{document_id}/schema-suggestions`：让百炼建议字段模板
- `POST /api/v1/documents/{document_id}/structure-jobs`：创建异步表格结构化任务
- `GET /api/v1/documents/{document_id}/structure-jobs/latest`：重新打开文档时恢复最近的任务
- `GET /api/v1/structure-jobs/{job_id}`：查看结构化任务状态和费用
- `POST /api/v1/structure-jobs/{job_id}/resume`：按已完成的页或批次继续失败任务
- `POST /api/v1/structure-jobs/{job_id}/publish`：将已校验数据行发布到知识库索引
- `GET /api/v1/structure-jobs/{job_id}/records`：分页查看结构化结果
- `PATCH /api/v1/structured-records/{record_id}`：保存人工修正
- `GET /api/v1/structure-jobs/{job_id}/export`：导出 JSON、CSV 或 XLSX

## 限制

- 当前为开发预览。普通文档的两阶段入库目前只写入前 200 个切片，项目测试已复现；表格的按行发布使用独立流程。
- 普通文档重新预览或重建索引时，旧版可能暂时不可用。表格按行发布会在新索引写完后切换。
- 重复上传同一文件时，省略的元数据字段可能被模板默认值覆盖。元数据校验失败的上传也可能留下待处理记录。
- 单个文件最大 50 MB。
- 最多对 50 个页面或 TIFF 帧执行 OCR。
- OCR 面向印刷体中文和英文；手写体、模糊照片、印章遮挡可能识别不准。
- 扫描表格的直接提取模式以对应原图为依据。复杂合并单元格、跨页表格或模糊照片仍须人工复核。
- 服务默认只监听 `127.0.0.1`，没有登录系统，不应直接暴露到公网。
- 表格结构化有独立的本地任务线程，普通文档解析和索引可继续运行；企业部署可在后续切换外部队列适配器。
- SQLite 适合开箱即用和单机部署；多节点部署应实现 Redis/RabbitMQ 任务适配器并使用共享对象存储。
- Windows 本地隔离使用独立子进程、超时、页数/像素/文件大小和线程限制，不等同于完整容器沙箱。

## 命令行模式

原有命令行入口仍然可用，并且同样支持自动 OCR：

```powershell
.\lang_env\Scripts\python.exe main.py "D:\documents\scan.pdf"
```

输出到文件：

```powershell
.\lang_env\Scripts\python.exe main.py "D:\documents\example.docx" -o result.txt
```

## 代码结构

```text
main.py                           # 命令行入口
document_processor/
  processor.py                   # 格式分派与详细结果
  table_models.py                # 原生表格、行列和来源位置
  extractors/                    # PDF、Word、Excel、图片等提取器
  ocr/                           # RapidOCR 和 PDFium 封装
knowledge_base/
  chunking.py                    # 本地结构、语义和表格切分
  bailian.py                     # qwen-flash 边界切分与原文校验
  ocr_review.py                  # qwen-plus/qwen-flash OCR 语义检查
  review_models.py               # 审校问题与结果模型
  embeddings.py                 # BGE / Sentence Transformers 封装
  storage.py                    # SQLite 文档、任务、字段和切片存储
  vector_store.py               # Qdrant Local 向量存储
  service.py                    # 异步索引与检索流水线
  task_runner.py                # SQLite 持久任务领取、恢复和重试
structured_processing/
  bailian.py                    # 百炼字段建议和表格结构化
  validation.py                 # 字段类型、原文证据和异常校验
  service.py                    # 分批异步结构化任务
  export.py                     # JSON、CSV、XLSX 安全导出
web_app/
  app.py                         # FastAPI 应用
  api/                           # 上传、格式、健康检查接口
  static/                        # 原生拖拽前端
tests/                           # 解析器、OCR 和 API 测试
```

## 测试

```powershell
.\lang_env\Scripts\python.exe -m unittest discover -s tests -v
```

测试包含真实 OCR 推理、扫描 PDF、六种切分、二阶段 API、OCR 语义检查、百炼网络/权限错误分类、非原文结果拒绝、密钥不泄露、表格结构保留、分页、字段类型校验、模型遗漏行处理、安全导出、元数据默认值、去重、文件限制、安全显示和原有格式回归。

真实 BGE + Qdrant 集成测试默认跳过，显式运行：

```powershell
$env:DOCUMENT_PROCESSOR_REAL_VECTOR_TEST='1'
.\lang_env\Scripts\python.exe -m unittest tests.test_real_vector_integration -v
```
