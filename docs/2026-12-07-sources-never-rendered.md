# 「来源」那一段从来没渲染过——包括我上一轮刚加进去的字段

日期：2026-12-07　对象：`web/catalog.py`、`web/static/app.js`、
`tests/test_web.py`、`tests/test_e2e_frontend.py`

上一轮把 `docs` 拆成「URL + `docs_read`」，交付时说的是「未读状态在台账里
显式标注」。这一轮顺着那句自查，发现标注在**页面上根本不存在**——而且
连同整段「来源」一起，从来没出现过。

## 一、字典被当成列表用

`registry/models.yaml` 的 `sources` 是字典：

```yaml
sources: {repo: …, docs: …, website: null, license_evidence: …}
```

`web/catalog.py` 原样透传（`m.get("sources") or []`——`or []` 只在空值时
生效，非空字典照旧是字典），页面则这么写：

```js
${(m.sources || []).length ? `… m.sources.map((s) => …)` : ""}
```

字典没有 `length`，`undefined` 为假，整段 `? :` 走空分支。于是：

- 接口**不报错**：字段在，值是合法的 JSON 对象；
- 页面**不报错**：没有异常，没有空白占位，只是那一段不出现；
- 契约测试**不报警**：`test_web.py` 只断言「列表接口不带 sources」，
  详情接口的形状没人管。

三个地方各自看都对，合起来是：32 个模型的「来源」一栏从来没显示过。
上一轮那个 `docs_read: false` 是写进了一个从不渲染的字段里，
等于只写在台账上。

## 二、改法：接口给列表，页面只管渲染

`catalog._sources_view()` 把字典摊成 `[{key, label, value, href, note}]`：

| 字段 | 页面呈现 |
|---|---|
| `repo` / `docs` / `website` | 有 `http` 前缀才渲染成链接 |
| `license_evidence` | 裸文本（`library/licenses.yaml#id`，点不开） |
| `docs` + `docs_read: false` | 附一句「入口已核，正文未读：能引用『文档在这』，不能引用『文档这么说』」 |

不判断内容，只重排字段名——与 `catalog.py` 开头那条「本文件不做任何判断」
一致。空值不占位；四类都没有时，页面**照样渲染「来源」段**并写明
「台账没有登记仓库或文档入口，这不是没有来源，是本库还没核到」。这一点
不是假设：脚手架生成的新模型 `sources` 全是 null，此前它们会静默地什么都不显示。

## 三、顺带：两个状态字段从来没露过面

字段审计（详情响应的每个键去 `app.js` 里找引用）跑出五个未引用项，其中两个
不是冗余而是**信息缺口**：

| 字段 | 原状 | 现在 |
|---|---|---|
| `source_status` | 31 个 verified、1 个 partial，页面上看不到 | 抽屉里一行「来源状态：官方入口已实测可达」 |
| `documentation_status` | 26 个 complete、6 个 in_progress | 一行「本站文档：本站文档进行中」 |

`documentation_status` 尤其容易误读：页面上没有文档条目时，读者会以为
「这个模型没有官方文档」，实际可能是「本站还没写」。这两个词必须分开。

其余三个（`batch`、`role`、`has_adapter`）是冗余：分别有 `family` / `role_zh` /
`web_runnable` 表达同一件事，不动。

## 四、验证

- 单测：`test_web.py` 新增 3 条——`sources` 必须是列表且条目与台账逐字段一致、
  本地路径不得带 `href`、状态枚举必须有中文。回滚 `catalog.py` 后 2 条当场红。
- 浏览器：新增 `CatalogPageFlowTest`（起的是 `web.server`，不是聊天页的
  `agent.chat`）。打开 spict 抽屉断言「来源 / 代码仓库 / 项目主页 / 来源状态 /
  本站文档」都在，且抽屉内所有链接都以 `http` 开头；打开 vast 断言「正文未读」
  出现在屏幕上。回滚前端后这两条红，且红的现象正是「整段不存在」——
  报错文本里只有适用范围、数据要求、验证项，没有一处来源。
- 全量见提交信息。

## 五、这类错为什么能活这么久

它不是「写错了一行」，是**两个正确的部件拼在一起成为错的**：后端把 yaml
当数据搬运，前端把同名键当数组遍历，各自的测试都覆盖了自己那一半。
能抓住它的只有两种测试——跨层的形状断言（接口 → 页面的约定），和真开浏览器
的渲染断言。前者这次补在 `test_web.py`，后者补在
`tests/test_e2e_frontend.py::CatalogPageFlowTest`。
