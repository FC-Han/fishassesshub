# 输出契约

这份文档规定 `extract_results()` 返回什么，重点是**数字旁边必须跟着什么**。

## 1. 为什么需要它

在这份契约之前，适配器返回的是这样：

```json
{"status": "ok", "quantities": {"stock_status": {"B_over_Bmsy": {"value": 0.62}}}}
```

而 `B/Bmsy = 0.62` 这个数在 `models/spict/model.yaml` 里有三条已实测的限制：回顾性偏差让 B/Bmsy
被系统性低估（Mohn's rho −0.365）、模拟里终端值的中位相对误差 −0.276、名义 95% 区间的实测覆盖率
只有 0.776–0.880。**这些都不在返回值里。** 于是：

- 人读产物，看到 0.62，判断「资源量偏低，需要减产」；
- 智能体读产物，看到 0.62，写成「B/Bmsy 显著低于 1」；
- 文档里写得再清楚也没用——下游信任的是产物，不是文档。

所以契约的第一条不是「字段要全」，是**限制必须随产物一起返回**，而且是可编程地挂到具体字段上。

## 2. 形状

```json
{
  "status": "ok",
  "model_id": "spict",
  "quantities": { "...": "数字都在这里，缺失一律 null，禁止填 0" },
  "provenance": {"trace_id": "...", "model_id": "spict", "adapter_version": "0.1.0"},
  "limitations": {
    "schema_version": "1.0",
    "interval_semantics": {
      "semantics": "confidence",
      "calibrated": false,
      "label": "名义 95% 区间（实测覆盖率 0.776-0.880，不得表述为「95% 置信」）",
      "reason": "models/spict/model.yaml#L03"
    },
    "must_not_say": ["95% 置信", "置信区间", "..."],
    "run_scope": [
      {
        "limitation_id": "L01",
        "statement": "官方示例数据集存在方向性回顾偏差……",
        "affected_fields": ["/quantities/stock_status/B_over_Bmsy"],
        "constrains_use": ["stock_status_advice", "trend_judgement"],
        "unresolved_fields": [],
        "evidence": "models/spict/validation.yaml#retrospective_acceptance"
      }
    ],
    "model_scope": [],
    "use_case_index": {"stock_status_advice": ["L01"], "all_uncertainty_statements": ["L03"]}
  }
}
```

机器可判定的部分在 `schemas/output.schema.json`，`tests/test_output_contract.py` 用**仓库里归档的真实
运行产物**（不只是夹具）验证它。

## 3. 三处刻意设计

### 3.1 两个作用域，因为「本次数据触发」和「模型固有」不是一回事

`run_scope`：这条限制与本次产出的字段有关，报告那些字段时必须一起说。
`model_scope`：跟本次数据无关的模型边界（「没做过真实资源验证」「换实现即换模型」）。

不分的结果是每次输出都糊上五六条，用户读两条就学会无视整个字段——**限制写太多等于没写**。
反过来说，也不许把限制藏进 `model_scope` 来图省事：`tests/test_output_contract.py` 断言每条限制
必须落在且只落在一个作用域里，一条都不许消失。

### 3.2 挂指针，不挂字段名

`affects: ["B_Bmsy"]` 和产物键 `quantities.stock_status.B_over_Bmsy` 之间原来没有任何映射，
「哪条限制管哪个数」只能靠人读。现在 `affects` 的字段 token 经词表映射成 JSON 指针，
`affected_fields` 里出现的就是产物里真实存在、且值非空的路径。

取值语义有两条实测约定，写错会让限制「假附着」：

| 情形 | 判定 |
|---|---|
| `{"value": null}` | **空**。本项目里 null 一律表示缺失，不是 0 |
| `{"note": "..."}` 单键占位 | **空**。lbspr 的 `reference_points` 就是这么写的 |
| `{"value": 0}` | 有值。0 是有效数值 |

### 3.3 区间语义必须显式声明，且可被证伪

`semantics` 只有三种：`confidence`（频率学区间，覆盖率有定义）、`prior_quantile`（先验分位数，
**不存在覆盖率**）、`none`（不产出区间）。`calibrated` 只有在模拟-重估里实测覆盖率达标才能为
`true`，而测试会拿它跟 `model.yaml` 的 `validation_status` 对账——声称已校准但只做到 L1，直接失败。

当前四个模型的声明：

| 模型 | semantics | calibrated | 依据 |
|---|---|---|---|
| spict | confidence | false | L03：nobs=60 时 6/8 参数覆盖率 0.776–0.880 |
| lbspr | none | false | 只解析点估计，未输出区间 |
| dbsra | prior_quantile | false | 无似然，p025–p975 是先验分位数 |
| sam | none | false | 尚无适配器 |

## 4. 措辞守卫怎么工作

`attach()` 在挂载前扫描产物里所有字符串（**排除 `limitations` 块本身**），命中
`interval_semantics` 对应的禁止措辞就抛 `OutputContractError`（`E_CONTRACT`），不返回数字。

两个必须处理的细节：

1. **否定语境不算违规**。「该区间不是置信区间，覆盖率实测不足」里出现了「置信区间」，但这正是
   我们要求它说的话。判定规则：命中词往前 20 个字符内出现「不是/非/不得/不能/禁止/切勿/勿/not/never/≠」
   即放行。
2. **守卫本身要有测试**。`test_guard_is_not_vacuous_per_model` 对每个模型取出第一条禁止措辞，
   拼一个包含它的产物，断言必须抛错——否则「有检查」和「检查有效」是两件事。

## 5. 已知边界

- 守卫只在 `extract_results()` 里生效。把 JSON 读出来自己拼一段话，绕过它是容易的。
  它约束的是**本库自己的产物**，不是所有下游表述。
- `dbsra` 与 `sam` 还没有适配器，台账只通过 `LimitationLedger.load()` 单独使用
  （`tests/test_output_contract.py#dbsra_payload` 就是把它套在归档证据上跑的）。
- `must_not_say` 是短语表，不是语义理解。「用别的说法表达同一个过度自信结论」它拦不住。
