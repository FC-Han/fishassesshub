# docs 只放定位，不放状态；缺依赖的用例改为跳过

日期：2026-12-07　对象：`schemas/model.schema.json`、
`models/{cmsypp,vast,ss3sim}/model.yaml`、`registry/models.yaml`、
`tests/test_model_schema_gate.py`、`tests/test_e2e_frontend.py`、`docs/extend.md`

上一轮收尾时留了两类红灯：4 条台账违规、7 个前端 ERROR。两类都清掉了。

## 一、四条违规不是四个错，是两个错各犯两次

| 模型 | `docs` 原值 | 被拒原因 | 现在 |
|---|---|---|---|
| cmsy | `models/cmsy/src/CMSY_2019_9f_UserGuide.pdf` | 相对路径不是 URI | 原样保留（`docs` 已允许相对路径） |
| cmsypp | `external/cmsyPlusPlus/…pdf（随仓库分发的官方用户手册）` | 相对路径 + 中文说明 + 路径在被 `.gitignore` 排除的目录 | `models/cmsypp/reference/…pdf` |
| vast | `https://…/VAST/wiki（未通读）` | 网址后面挂了三个汉字 | URL + `docs_read: false` |
| ss3sim | `https://ss3sim.github.io/ss3sim/（未通读）` | 同上 | URL + `docs_read: false` |

抓人的不是这四条，而是它们共有的那个动作：**一个字段扛了两件事**。

`docs` 本该只回答「文档在哪」，实际被塞进了「这份文档是本机 PDF」和
「我没读过它」。前者让 `format: uri` 判它「不是 URI」，后者更隐蔽——
字符串看上去像网址，机器读不懂那三个汉字，人扫一眼却会当成「已核」。
两种读者得出两个结论，这比报错危险。

所以修法不是给那四条字符串各找一个能过校验的写法（`file:` 前缀就能过），
而是把两件事拆开：

1. `docs` 的 `format` 从 `uri` 改成 `uri-reference`。仓库内相对路径合法了；
   带中文说明的字符串仍然被拒——这正是我们要的边界。
2. 新增 `sources.docs_read`（布尔）。只写 `false`，省略即视为读过。
3. 加一条 `if/then`：`docs` 为 `null` 时不许出现 `docs_read`
   ——「连入口都没有」和「有入口但没读」是两件事，混在一起，
   `docs_read=false` 会变成万能挡箭牌。
4. cmsypp 改指 `models/cmsypp/reference/CMSYUserGuideMarch2021.pdf`：
   同一份手册在仓库里有已跟踪副本，原先指的 `external/` 被 `.gitignore`
   排除，换台机器路径就断，而台账照样绿灯。

`docs_read: false` 不是备注，是可执行的降级：标了它，任何「文档里说…」
的引用都不成立，只能写「入口在此，内容待核」。

### 顺带发现的测试问题

`tests/test_model_schema_gate.py` 里那组纪律守卫用的是
`Draft7Validator(MODEL_SCHEMA)`——**不带 `FormatChecker`**。而
`format` 在 jsonschema 里默认是注解、不校验。也就是说，这个文件里
所有关于 `format` 的规则从来没被测过；真闸门（`tools/check_registry`
的 `Draft202012Validator(..., format_checker=FormatChecker())`）才校验。

新加的 6 条用同一个校验器（Draft 2020-12 + `FormatChecker`），否则测的是
另一套规则。这也解释了为什么这四条违规能躺这么久：两个校验器一个严一个松，
松的那个在测试里。

## 二、7 个 ERROR 不是 bug，是「报错报错了形式」

`BrowserFlowTest.setUpClass` 第一行 `from playwright.sync_api import …`，
没装包就整类炸成 7 个 ERROR。看起来像代码坏了，实际是环境没备。

改成 `skipUnless(HAVE_PLAYWRIGHT, "缺 playwright：pip install playwright
&& playwright install chromium")`，与本仓其它用例（缺 R、缺 ASPIC、
缺示例数据）保持一致。另外单独处理了一种更常见的形态：包装了、浏览器没下
——`chromium.launch()` 抛异常时转成 `SkipTest` 并说明补法。

按这个思路补完之后，把依赖真装上，7 条从「跳过」变成「真跑」：

```
10 passed in 186s        # 真开 Chromium、真起服务、真发消息
```

所以这批用例本身是好的——它们从来没跑过，只是以前没人分得清
「缺包」和「坏了」。

## 三、遗留

- `models/cmsy/src` 是 submodule（`git ls-files` 里是个 gitlink），
  手册 PDF 随 submodule 检出，路径成立；但它不在主仓库的对象里，
  `git clone --depth` 之类的浅检出会缺。
- `tools/new_model.py` 脚手架写 `docs: null`，所以新模型不会带
  `docs_read`。要不要在脚手架里加一句「手册没读就补 `docs_read: false`」，
  等下次改脚手架时一并做——现在加只会多一行没人看的注释。
