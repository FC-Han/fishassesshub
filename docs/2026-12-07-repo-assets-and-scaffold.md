# 两个 gitlink 一直没有登记；脚手架终于会填 docs_read

日期：2026-12-07　对象：`.gitmodules`、`tools/check_registry.py`、
`tools/new_model.py`、`tests/test_repo_assets.py`、`tests/test_new_model.py`、
`docs/extend.md`

上一轮收尾留了两条「都不阻塞」的遗留。开工后发现第一条比记的重，
第二条撞上了一条既有纪律，两处都得改口径。

## 一、不是「浅检出会缺」，是根本没登记

原来的说法是「`models/cmsy/src` 是 submodule，浅检出会缺」。查下来是：

```
$ git ls-files -s | awk '$1=="160000"'
models/cmsy/src       897ba714…
models/ss3/examples   05d64803…     ← 第二个，之前没数到
$ git submodule status
fatal: no submodule mapping found in .gitmodules for path 'models/cmsy/src'
```

两个 gitlink 都躺在索引里，`.gitmodules` **一个条目都没有**。所以不是
「更新时可能漏」，是**任何一次克隆都拿不到它们，而且没有任何线索说它们该从哪来**。

两个目录都是承重的：

| 目录 | 谁在依赖它 |
|---|---|
| `models/cmsy/src` | `cmsy_functions.R` 开头写着「本地副本见 …/CMSY_2019_9f.R」；`evidence` 里引用 `CMSY_2019_9f.R:636-646` |
| `models/ss3/examples` | ss3 适配器的模板来源（`model_files/simple` 下的 `starter.ss / forecast.ss / data.ss`） |

缺了它们，cmsy 跑不了，ss3 的年份重标定没有对象——而台账全绿，因为所有检查
读的都是 model.yaml 里的字。

修法两步：

1. 补 `.gitmodules`，URL 取自各目录自己的 `origin`。顺手核了上游：
   `git ls-remote` 两个仓库的 HEAD **正好等于**钉住的提交
   （`897ba714…`、`05d64803…`），说明这两个提交现在拉得到。
   `git submodule init` 之后 `submodule status` 从 `fatal` 变成两条干净的记录。
2. 把这件事变成可检查的：`check_registry.py` 新增 `check_repo_assets()`——
   gitlink 必须有 `.gitmodules` 映射、映射的目录不能是空的、`sources.docs`
   写相对路径时文件必须落盘（缺了若在 submodule 内，直接给 `git submodule
   update --init <path>`）。

**验证闸门真的会响**：临时把 `.gitmodules` 移走，闸门立刻报 2 条违规并点名两个
路径；移回去就恢复通过。这比「测试绿了」更能说明问题——测试只证明判定函数会返回
字符串，这一步证明它接在了唯一的入口上。

## 二、脚手架：想写 docs，先得承认「我核过」

原计划是给 `new_model.py` 加 `--docs`，顺手落 `docs_read`。写的时候被 schema 拦了：

```
[models/demo_scratch/model.yaml] sources/docs: 'https://…' is not of type 'null'
```

顺藤摸到 `allOf[0]`——**纪律一**：`source_status: unverified` 的条目
**禁止携带任何 repo/docs URL**，理由是防下游照着猜的地址去 `clone`。

这条纪律直接否掉了「脚手架写个 URL 完事」：脚手架默认 `unverified`，
写 URL 必然违规。于是参数设计成必须成对：

| 参数 | 含义 |
|---|---|
| `--docs <URL或相对路径>` | 文档入口 |
| `--docs-verified` | 声明这个入口**实测可达**；会同时写 `source_status: verified` 与 `version_pin.accessed_on` |
| `--docs-read` | 声明正文读过。不给就写 `docs_read: false` |

`--docs` 单独出现会被命令行拒掉，报错直接引用「纪律一」——让这条规则在**输入那一刻**
出现，而不是等人跑闸门才撞上。`--docs-verified` 要求 `--docs`，
`--docs-read` 也要求 `--docs`（没有入口，谈不上读过）。

默认仍是「没读」：给了入口就写 `docs_read: false`。这和 `source_status: unverified`、
`license_status: unknown` 是同一个取向——**脚手架只写它确定的事**。

### 顺带修掉的：新模型的 `locked_at` 一直是非法值

真跑一次脚手架想验证自检，结果第一步就红：

```
[models/demo_scratch/validation.yaml] environment/locked_at:
    '2026-12-07T00:00:00' is not a 'date-time'
```

`validation.schema.json` 要的是 RFC 3339（带时区），脚手架写的是
`{today}T00:00:00`——没有偏移量。也就是说**每一个新生成的模型都会在
`check_registry` 的第一步失败**，而错误看起来像「新模型不合规」。

改成 `datetime.now().astimezone().isoformat(timespec="seconds")`，记的是真实的
锁定时刻（带本机时区），不是补零的午夜。

## 证据

- 旧脚手架下新测试 4 条红（`--docs` 根本不认、模板里没有 `docs_read`）；
- 真跑：`new_model.py demo_scratch --needs catch_series,abundance_index
  --docs https://example.invalid/x --docs-verified` → 自检通过，生成的
  `model.yaml` 带 `docs_read: false` / `source_status: verified` /
  `accessed_on`，闸门 0 违规；
- 新测试用**真闸门同款校验器**（Draft 2020-12 + FormatChecker）验证生成的文档，
  而不是用不带格式校验的 Draft7——后者会把 `format` 当注释，测的和拦的不是一回事。

## 遗留

没有了。两条都落地，顺带修掉 `locked_at`。剩下的都是「等有需求再做」：
`--repo / --website` 还没有对应的参数，需要时照 `--docs` 的形状加。
