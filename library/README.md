# FishAssessHub 资料库（library/）

选型时查阅用的文档索引与结构化摘录。**不是** PDF 仓库。

## 为什么不做成 PDF 仓库

`docs/license-audit.md` 的审计结论是：43 个条目里 34 条许可证未知，示例数据的再分发权限一条都没核过。
把官方手册、示例数据打包进仓库，会把一个技术问题变成法律问题。

所以这里存两样东西：

| 存什么 | 存在哪 | 为什么 |
|---|---|---|
| 官方文档的**位置**（URL、版本、访问日期、是否开放获取） | `catalog.yaml` | 链接本身不构成侵权，且能追踪版本漂移 |
| 我们**自己写的**结构化摘录（事实 + 出处章节） | `notes/*.md` | 摘录是我们的表述，可以自由分发 |

需要离线全文时，用 `python tools/doclib.py fetch <doc_id>` 下载到 `library/cache/`。
该目录已被 `.gitignore` 排除，**只在本地存在**，不随项目发布。

## 目录

```
library/
├── catalog.yaml          文档条目索引（机器读）
├── notes/                结构化摘录（人读 + 智能体读）
│   ├── _template.md      新模型照这个写
│   └── <model_id>.md
├── selection/            选型规范（详见 docs/model-selection.md）
│   ├── dimensions.yaml   三个维度的受控词表：问题 / 数据 / 范围
│   └── profiles/         43 条模型档案，按族分文件
├── archive/              v0.1 的 selection/matrix.yaml（已取代，仅供追溯）
├── link-check.json       最近一次链接核验结果（自动生成）
└── cache/                本地缓存的全文（gitignore）
```

## 怎么用

```bash
# 查：按关键词、模型或标签
python tools/doclib.py search retrospective
python tools/doclib.py search --model spict
python tools/doclib.py show spict_guidelines

# 看覆盖缺口：哪些模型还没有任何文档条目
python tools/doclib.py coverage

# 核验链接是否还活着（会写 link-check.json）
python tools/doclib.py verify

# 按「问题 + 数据」反查候选模型（完整用法见 docs/model-selection.md）
python tools/select_model.py --question status_vs_reference --have catch_series:30,abundance_index:12
python tools/select_model.py --profile spict
python tools/select_model.py --table
```

## 收录原则

1. **一条目一文档**。手册、指南、论文、代码仓库分开登记，不合并成「官方资源」这种模糊条目。
2. **必须能指到具体章节**。`notes/` 里的每条事实都要写清出处（哪份文档的哪一节），否则不写。
3. **不写「据说」**。没读过的内容标 `待核实`，不靠印象填。
4. **`link_status` 与 `registry/models.yaml` 同一套纪律**：声明 `verified` 就必须有可访问 URL，且 `verified_on` 不能为空。
5. **模型说明 ≠ 模型文档**。`notes/` 回答「什么时候选它、坑在哪」；`models/<id>/README.md` 回答「这个模型是什么」。两者不重复。

## 与 registry 的关系

- `registry/models.yaml`：有哪些模型、来源是否核实、能不能跑。
- `library/catalog.yaml`：每个模型**读什么**才能把它用对。
- `library/selection/profiles/*.yaml`：每个模型**能回答什么科学问题、最少要什么数据、什么情况下不适用**。
- `docs/model-matrix.md`：上面那份档案的总表（工具生成，勿手改）。

四者用 `model_id` 对齐。`tools/check_registry.py` 会校验两件事：
档案的 `model_id` 集合必须与注册表**完全相等**（不多不少），且每条档案必须对全部 13 个问题表态——
防止资料库变成一堆孤儿链接，也防止「没说能不能答」被下游读成「能答」。
