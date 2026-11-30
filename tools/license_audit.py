#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""许可证台账的构建与校验。

为什么要有独立台账，而不是把结论塞进 registry 的一行字符串：
1. `license_status: clear` 是一个承诺，承诺的内容是「代码许可 + 再分发范围都已确认」。
   一段自由文本无法回答「凭什么是 clear」——台账强制把两层证据分开记。
2. GPL 系的义务是有条件的（打包分发才触发，调用已装包不触发）。自由文本写不下条件，
   台账用 `obligations` 字段把它变成可读的条款。
3. 上一轮的教训是「字段存在 ≠ 校验有效」：registry 的 license_evidence 从第一天就有，
   但没有任何东西验证它是否指向真实证据。校验器补的是这一环。

判定规则（verdict）：
    clear           代码有原文证据，且本库未重分发其代码/数据
    review_required 代码有证据，但有条件未满足：库内重分发、许可证版本未指定、
                    或条目是家族级而只核了其中一个成员
    unknown         未找到任何许可证声明。法律上「无声明」= 保留所有权利，
                    比 copyleft 更严格，不能读成「随便用」
    restricted      明确禁止再分发

用法：
    python tools/license_audit.py check     # CI 用，不一致即非零退出
    python tools/license_audit.py stats
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "library" / "licenses.yaml"
REGISTRY = ROOT / "registry" / "models.yaml"

# 封闭词表：证据种类决定「这份证据能不能单独支撑 clear」。
# installed_description 优先级最高——它描述的是本机实际运行的那个包，
# 抓网页可能抓到的是别的版本。
EVIDENCE_KINDS = {
    "installed_description",     # 私有库内 DESCRIPTION 的 License 字段
    "repo_license_file",         # 仓库内 LICENSE / COPYING 全文
    "repo_description_field",    # 仓库内 DESCRIPTION 的 License 字段
    "cran_description",          # CRAN 上 DESCRIPTION 的 License 字段
    "gov_public_domain",         # 美国政府作品声明（17 U.S.C. §105）
}

# 这些 SPDX 值不足以支撑 clear：许可证本身没定版，义务无法列举。
AMBIGUOUS_SPDX = {"EUPL", "NOASSERTION", "UNKNOWN", "NONE"}

VERDICTS = {"clear", "review_required", "unknown", "restricted"}


def repo_raw(repo: str | None, branch: str, path: str) -> str | None:
    if not repo or "github.com" not in repo:
        return None
    slug = "/".join(repo.rstrip("/").split("github.com/")[-1].split("/")[:2])
    return f"https://raw.githubusercontent.com/{slug}/{branch}/{path}"


# --------------------------------------------------------------------------- #
# 数据层：43 条
#
# 每条字段说明：
#   code.spdx               SPDX 标识；不确定就写 null，不猜
#   code.evidence_kind      见 EVIDENCE_KINDS
#   code.evidence_locator   可复现的定位（URL 或 installed:<路径>）
#   code.evidence_quote     原文片段，必须能直接在 locator 处搜到
#   data.paths              本库内实际存在的第三方数据路径（空表示未重分发）
#   probe_log               未找到证据时，记录试过什么。empty 说明是「没查」而不是「查不到」
# --------------------------------------------------------------------------- #
def build_entries() -> list[dict[str, Any]]:
    S = "GPL-2.0-only"
    S_PLUS = "GPL-2.0-or-later"
    G3 = "GPL-3.0-only"
    G3_PLUS = "GPL-3.0-or-later"
    MIT = "MIT"
    GOV = "LicenseRef-public-domain-us-gov"

    def entry(
        model_id: str,
        *,
        spdx: str | None,
        kind: str | None,
        locator: str | None,
        quote: str | None,
        version_seen: str | None = None,
        data_paths: list[str] | None = None,
        data_basis: str | None = None,
        verdict: str = "clear",
        rationale: str = "",
        obligations: list[str] | None = None,
        probe_log: list[str] | None = None,
        spdx_note: str | None = None,
    ) -> dict[str, Any]:
        code: dict[str, Any] = {
            "spdx": spdx,
            "evidence_kind": kind,
            "evidence_locator": locator,
            "evidence_quote": quote,
            "version_seen": version_seen,
        }
        if spdx_note:
            code["spdx_note"] = spdx_note
        data = {
            "redistributed_in_repo": bool(data_paths),
            "paths": data_paths or [],
            "basis": data_basis,
        }
        out: dict[str, Any] = {
            "model_id": model_id,
            "code": code,
            "data": data,
            "verdict": verdict,
            "rationale": rationale,
        }
        if obligations:
            out["obligations"] = obligations
        if probe_log:
            out["probe_log"] = probe_log
        return out

    common_gpl_obligation = (
        "本库只调用已安装的包、不重分发其代码，故 GPL 的再分发义务不触发；"
        "一旦把本库打成含该包的镜像或发行版，义务立即触发（须附许可证全文与对应源码）。"
    )

    e: list[dict[str, Any]] = []

    e.append(entry(
        "spict", spdx=G3_PLUS, kind="installed_description",
        locator="installed:.rlib/spict/DESCRIPTION",
        quote="License: GPL (>=3)", version_seen="1.3.9",
        # 2026-11-23：原来这里挂着两份由 pol$albacore 导出的 CSV，构成真实再分发，
        # 因此长期停在 review_required。改为运行时导出（core/official_inputs.py +
        # tools/export_official_example.R），产物落到 runs/inputs/（.gitignore 覆盖）。
        # 仓库里不再含第三方数据，policy 的 clear 条件（代码有证据 + 未重分发）才成立。
        data_basis="pol$albacore（南大西洋长鳍金枪鱼）是 spict 包内置示例。本库不再入库其导出物，"
                   "改由 tools/export_official_example.R 在运行时从用户已安装的包导出到 "
                   "runs/inputs/spict_official/。",
        verdict="clear",
        rationale="代码许可有原文证据（DESCRIPTION 字段）。数据层不再构成本库的再分发："
                  "导出物落在 runs/inputs/，由用户自己的包生成，仓库内不含该数据。"
                  "按 policy「代码有证据且未重分发」判为 clear。"
                  "注意 clear 只描述本库的分发行为，不等于确认 pol 数据可任意再分发。",
        obligations=[common_gpl_obligation,
                     "不得把 runs/inputs/ 下的导出物提交入库（.gitignore 已覆盖 runs/）。",
                     "若将来要对外分发这些数据，仍须先确认 ICCAT 对该数据集的条款。"],
    ))

    e.append(entry(
        "jabba", spdx="EUPL", kind="repo_description_field",
        locator=repo_raw("https://github.com/jabbamodel/JABBA", "master", "DESCRIPTION"),
        quote="License: EUPL", version_seen="2.3.7",
        verdict="review_required",
        rationale="有声明但版本未指定：EUPL 有 1.1 与 1.2，两者的兼容性条款不同"
                  "（1.2 增加了与 GPL/AGPL/MPL 的兼容条款）。写 EUPL 而不写版本，"
                  "等于把「能否与其它许可证共存」这个问题留着不答。",
        spdx_note="DESCRIPTION 仅写 `EUPL`，未标版本；SPDX 值是占位，不代表已确定 1.1 或 1.2。",
        obligations=["确认 EUPL 版本后补全；未确认前不得以「与 X 兼容」为由把它并入其它许可证的作品。"],
    ))

    e.append(entry(
        "cmsy", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="仓库只有 R 脚本、示例数据与用户指南，无 LICENSE 文件；README 通篇讲方法与用法，"
                  "无一字提许可证。法律上「未声明」= 保留所有权利，比 copyleft 更严格："
                  "这不能读成「开源所以随便用」。",
        probe_log=[
            "https://raw.githubusercontent.com/SISTA16/cmsy/master/LICENSE → 404",
            "https://raw.githubusercontent.com/SISTA16/cmsy/master/LICENSE.md → 404",
            "https://raw.githubusercontent.com/SISTA16/cmsy/master/DESCRIPTION → 404（非 R 包）",
            "https://raw.githubusercontent.com/SISTA16/cmsy/master/README.md → 200，全文无 license 字样",
            "https://api.github.com/repos/SISTA16/cmsy → license 字段为 null（GitHub 未识别出许可证文件）",
        ],
    ))

    e.append(entry(
        "cmsypp", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="同 cmsy：仓库根目录只有 .R 脚本、UserGuide PDF 与示例 CSV，无 LICENSE。"
                  "CMSY++ 是渔业数据贫乏评估里使用最广的方法之一，但它的代码没有任何许可证声明。",
        probe_log=[
            "https://api.github.com/repos/SISTA16/cmsyPlusPlus → license 字段为 null",
            "根目录文件清单（GitHub contents API）：CMSY++16.R, CMSY++16HW.R, README.md, "
            "CMSYUserGuideMarch2021.pdf, 若干 csv/bin，无 LICENSE",
        ],
    ))

    e.append(entry(
        "aspic", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="ASPIC 是 NOAA 的分发式可执行程序，没有公开代码仓库；许可证在发布页或随包文档里，"
                  "本轮未取得原文。程序本身是可执行的 fortran 二进制，本机沙箱亦无法运行（见 environment_pending）。",
        probe_log=[
            "registry 无 repo 字段",
            "https://api.github.com/repos/NOAA-EDAB/ASAP → 404（ASAP 与 ASPIC 是两个程序，都不在 GitHub）",
            "未取得 NOAA 发布页的许可证段落",
        ],
    ))

    e.append(entry(
        "dbsra", spdx=S_PLUS, kind="installed_description",
        locator="installed:.rlib/fishmethods/DESCRIPTION",
        quote="License: GPL (>= 2)", version_seen="1.13-1",
        rationale="代码许可有原文证据。示例数据 cowcod 未复制进仓库——"
                  "本库通过 data(cowcod) 从已装包读取，因此数据层不存在再分发。",
        obligations=[common_gpl_obligation,
                     "不要把 data(cowcod) 落成 CSV 提交进仓库；落了就从「读用」变成「再分发」。"],
    ))

    e.append(entry(
        "dcac", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="DCAC（Depletion Corrected Average Catch）没有 CRAN 包，"
                  "公认实现在 Danio Consulting 的分发页与 DLMtool 内嵌版本里，两者条款不同且都未取得原文。",
        probe_log=[
            "https://cloud.r-project.org/src/contrib/PACKAGES.gz → 无名为 DCAC 的包（25819 个包全量检索）",
            "registry 无 repo 字段",
        ],
    ))

    e.append(entry(
        "lbspr", spdx=G3, kind="installed_description",
        locator="installed:.rlib/LBSPR/DESCRIPTION",
        quote="License: GPL-3", version_seen="0.1.6",
        rationale="代码许可有原文证据。本库锁的是 CRAN 0.1.6，上游 master 已是 0.1.9；"
                  "版本差异记录在 model.yaml 的 version_pin 注释里。未复制包内示例数据。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "lbb", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="LBB（Length-Based Bayesian biomass estimator）以单文件 R 脚本形式分发，"
                  "常见来源是作者论文附件与 GitHub 上的第三方镜像；未确定哪一个是被授权的主分发点，"
                  "故不引用其许可证。",
        probe_log=[
            "https://api.github.com/repos/AdrianHordyk/LBB → 404（该账号下无此仓库）",
            "registry 无 repo 字段",
        ],
    ))

    e.append(entry(
        "ss_dl_tool", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="SS-DL-tool 是 shiny 应用，仓库根目录无 LICENSE。作者在 CITATION.cff 里要求引用，"
                  "但引用要求不等于许可授权——这两件事经常被混为一谈。",
        probe_log=[
            "https://api.github.com/repos/shcaba/SS-DL-tool → license 字段为 null",
            "根目录清单：无 LICENSE / COPYING；有 CITATION.cff（引用信息，不是许可）",
            "https://raw.githubusercontent.com/shcaba/SS-DL-tool/master/LICENSE → 404",
        ],
    ))

    e.append(entry(
        "tropfishr", spdx=G3, kind="repo_description_field",
        locator=repo_raw("https://github.com/tokami/TropFishR", "master", "DESCRIPTION"),
        quote="License: GPL-3",
        rationale="有原文证据。亦在 CRAN 上，两处声明一致。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "mlz", spdx=S, kind="cran_description",
        locator="https://cloud.r-project.org/web/packages/MLZ/DESCRIPTION",
        quote="License: GPL-2", version_seen="0.1.5",
        rationale="有原文证据（CRAN DESCRIPTION 字段）。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "lfda", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="CRAN 上的 `lfda` 是 Local Fisher Discriminant Analysis（机器学习包），与渔业的"
                  "长度频率分布分析（LFDA）是同名不同物——这一点本身就要写进台账，"
                  "否则很容易把 MIT 误挂到渔业条目上。渔业 LFDA 由 TOMREC 分发，未取得条款原文。",
        probe_log=[
            "CRAN 全量索引检索：`lfda` 存在，但 License 为 MIT + file LICENSE，"
            "其 Description 是 Local Fisher Discriminant Analysis，与渔业无关，不可引用",
            "https://api.github.com/repos/... 未找到 TOMREC 的公开仓库",
        ],
    ))

    e.append(entry(
        "fisat", spdx=S_PLUS, kind="cran_description",
        locator="https://cloud.r-project.org/web/packages/FSA/DESCRIPTION",
        quote="License: GPL (>= 2)", version_seen="0.10.1",
        rationale="条目指向 FSA 包（FAO-ICLARM Stock Assessment Tools 的 R 重实现所在生态），"
                  "FSA 本身许可清楚。注意 FIAS 图形界面本体是 Windows 程序，不在本库执行范围内。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "ss3", spdx="CC0-1.0", kind="repo_license_file",
        locator=repo_raw("https://github.com/nmfs-ost/ss3-source-code", "main", "LICENSE"),
        quote="Creative Commons Legal Code / CC0 1.0 Universal",
        rationale="LICENSE 全文是 CC0-1.0：放弃版权，无再分发义务。"
                  "但 SS3 的示例模型与数据不在该 LICENSE 覆盖范围内，需另计。",
        obligations=["CC0 不要求署名，但学术使用仍应引用 Methot & Wetzel；"
                     "示例输入文件另核。"],
    ))

    e.append(entry(
        "sam", spdx=S, kind="repo_description_field",
        locator=repo_raw("https://github.com/fishfollower/SAM", "master", "stockassessment/DESCRIPTION"),
        quote="License: GPL-2", version_seen="0.12.1",
        # 2026-11-23：原来 models/sam/reference/data/ 里放着 11 个 .dat 与
        # fit.expected.Rdata，是真再分发，因此停在 review_required。两条 obligations
        # 里写明的出路已执行：.dat 改由 tools/export_sam_official_data.R 从
        # 用户已安装的 stockassessment 包还原到 runs/inputs/sam_official/；
        # 基准对象改由 sam_fit.R 在 .vendor/SAM_repo 或 FAH_SAM_BASELINE 处查找，
        # 找不到就写 skipped_reason（不假装比对过）。
        data_basis="nscod（北海鳕鱼）示例的 11 个 .dat 由 stockassessment 包内置的 nscodData 在运行时还原"
                   "（还原映射逐项核对过：cn 与上游副本差 9.3e-10，其余 0，survey 1.3e-11；"
                   "写出的文件与上游副本逐字节相同，cn 只差浮点末位）。上游回归基准 "
                   "fit.expected.Rdata 不再入库，改为在本地 vendored 上游仓库中查找。",
        verdict="clear",
        rationale="代码许可有原文证据（stockassessment/DESCRIPTION 的 License: GPL-2）。"
                  "数据层不再重分发：11 个 .dat 由用户自己的包在运行时还原，基准对象按本地路径查找、"
                  "缺失即写 skipped_reason。按 policy「代码有证据且未重分发」判为 clear。"
                  "clear 只描述本库的分发行为，不等于确认 ICES 对该数据的条款。",
        obligations=[
            "不得把 runs/inputs/ 下的还原物提交入库（.gitignore 已覆盖 runs/）。",
            "若将来要对外分发 nscod 数据，仍须先确认 ICES 的条款，以更严格者为准。",
            "上游基准比对依赖本地 vendored 仓库（.vendor/SAM_repo），不入库；"
            "缺少它时 upstream_check 会显式 skipped，不得据此声称实现一致。",
        ],
    ))

    e.append(entry(
        "wham", spdx=GOV, kind="repo_license_file",
        locator=repo_raw("https://github.com/timjmiller/wham", "master", "LICENSE"),
        quote="Software code created by U.S. Government employees is not subject to copyright "
              "in the United States (17 U.S.C.",
        rationale="美国联邦雇员作品在本国不受版权保护。注意该声明只覆盖美国境内，"
                  "境外权利由商务部保留——这不是「全球公有领域」。",
        obligations=["境外再分发需另核商务部条款；不得笼统写成 public domain。"],
    ))

    e.append(entry(
        "asap", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="ASAP 是 NOAA NEFSC 的 Windows 程序，以安装包分发；许可证在安装包内或发布页，"
                  "本轮未取得原文。与 ASPIC 同理：独立可执行程序，本机亦无法运行。",
        probe_log=[
            "https://api.github.com/repos/NOAA-EDAB/ASAP → 404",
            "registry 无 repo 字段，docs 指向 nefsc.noaa.gov 的 nft 页面（未取得许可证段落）",
        ],
    ))

    e.append(entry(
        "multifan_cl", spdx="BSD-2-Clause", kind="repo_license_file",
        locator=repo_raw("https://github.com/PacificCommunity/multifan-cl", "master", "LICENSE"),
        quote="MULTIFAN-CL is provided under the general terms of the Simplified B",
        rationale="LICENSE 原文写明 Simplified BSD（= BSD-2-Clause）。"
                  "该仓库 2025 年才转为开源，历史版本的条款不同——只对当前 main 生效。",
        obligations=["保留版权声明与免责声明；BSD-2 不要求衍生作品同许可。"],
    ))

    e.append(entry(
        "sporc", spdx=G3, kind="repo_description_field",
        locator=repo_raw("https://github.com/chengmatt/SPoRC", "master", "DESCRIPTION"),
        quote="License: GPL-3",
        rationale="有原文证据。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "amak", spdx=MIT, kind="repo_license_file",
        locator=repo_raw("https://github.com/afsc-assessments/AMAK", "master", "LICENSE"),
        quote="The MIT License (MIT) / Copyright (c) 2014 NMFS-toolbox",
        rationale="LICENSE 全文是 MIT。",
        obligations=["保留版权与许可声明。"],
    ))

    e.append(entry(
        "casal", spdx=S, kind="repo_license_file",
        locator=repo_raw("https://github.com/Casal2/CASAL2", "master", "LICENSE"),
        quote="GNU GENERAL PUBLIC LICENSE / Version 2, June 1991",
        rationale="LICENSE 全文是 GPL-2。registry 的 repo 写的是 Casal2/Casal2，"
                  "GitHub 会重定向到 Casal2/CASAL2（大小写），raw 抓取需用后者。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "gadget2", spdx=S, kind="repo_license_file",
        locator=repo_raw("https://github.com/gadget-framework/gadget2", "master", "LICENSE.md"),
        quote="GNU GENERAL PUBLIC LICENSE / Version 2, June 1991",
        rationale="LICENSE.md 全文是 GPL-2。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "gadget3", spdx=S, kind="repo_license_file",
        locator=repo_raw("https://github.com/gadget-framework/gadget3", "master", "LICENSE"),
        quote="GNU GENERAL PUBLIC LICENSE / Version 2, June 1991",
        rationale="LICENSE 全文是 GPL-2。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "gmacs", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="GMACS 是 ADMB/TMB 模板代码（.TPL），仓库根目录无 LICENSE。"
                  "模板代码以 .TPL + C++ 头文件分发，许可证通常写在文档里，本轮未见。",
        probe_log=[
            "https://api.github.com/repos/GMACS-project/GMACS_tpl-cpp_code → license 字段为 null",
            "根目录清单：CMakeLists.txt, gmacsbase.TPL, include/, src/, quarto/ —— 无 LICENSE",
        ],
    ))

    e.append(entry(
        "xsa", spdx=S, kind="repo_description_field",
        locator=repo_raw("https://github.com/flr/FLXSA", "master", "DESCRIPTION"),
        quote="License: GPL-2",
        rationale="XSA 的 R 实现在 FLXSA 包，DESCRIPTION 声明 GPL-2。"
                  "registry 的 xsa 条目原无 repo，本轮补上 FLXSA 作为证据来源。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "fims", spdx=G3, kind="repo_license_file",
        locator=repo_raw("https://github.com/NOAA-FIMS/FIMS", "master", "LICENSE"),
        quote="GNU General Public License / ========================== / _Version 3, 29 June 2007_",
        rationale="LICENSE 全文是 GPL-3。NOAA 项目选 GPL-3 而非公有领域，是项目方的选择，"
                  "不因为是联邦项目就自动失去版权。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "flr", spdx=S, kind="repo_description_field",
        locator=repo_raw("https://github.com/flr/FLAssess", "master", "DESCRIPTION"),
        quote="License: GPL-2",
        verdict="review_required",
        rationale="条目是家族级（FLR），本轮只核了 FLAssess 一个包。FLCore、FLXSA、FLSAM 等"
                  "各自有 DESCRIPTION，条款未必相同（FLSAM 页面另标 GPL）。"
                  "家族级条目核一个成员就判 clear 是过度概括。",
        obligations=["逐个核 FLCore / FLXSA / FLSAM / FLBRP 的 DESCRIPTION 后再升级。"],
    ))

    e.append(entry(
        "vast", spdx=G3, kind="repo_license_file",
        locator=repo_raw("https://github.com/James-Thorson-NOAA/VAST", "master", "LICENSE"),
        quote="GNU GENERAL PUBLIC LICENSE / Version 3, 29 June 2007 / Copyright (C) 2007 Free Software Foundation",
        rationale="LICENSE 全文是 GPL-3。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "sdmtmb", spdx=G3, kind="repo_description_field",
        locator=repo_raw("https://github.com/pbs-assess/sdmTMB", "master", "DESCRIPTION"),
        quote="License: GPL-3",
        rationale="有原文证据（DESCRIPTION 字段）。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "rceattle", spdx=S_PLUS, kind="repo_description_field",
        locator=repo_raw("https://github.com/grantdadams/Rceattle", "master", "DESCRIPTION"),
        quote="License: GPL (>= 2)", version_seen="5.67.3",
        rationale="有原文证据（DESCRIPTION 字段）。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "atlantis", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="Atlantis 是 CSIRO 的生态系统模型，主分发在 code.google 迁移后的 GitLab/官网，"
                  "非 GitHub。本轮未取得许可证原文，也未确认其是否允许再分发。",
        probe_log=[
            "https://api.github.com/repos/Atlantis-Ecosystem-Model/Atlantis → 404",
            "https://api.github.com/repos/NOAA-EDAB/Atlantis → 404",
            "registry 无 repo 字段",
        ],
    ))

    e.append(entry(
        "rpath", spdx=GOV, kind="repo_license_file",
        locator=repo_raw("https://github.com/NOAA-EDAB/Rpath", "main", "LICENSE"),
        quote="Software code created by U.S. Government employees is not subject to",
        rationale="与 wham 同一套政府作品声明；DESCRIPTION 的 License 字段写 `file LICENSE`，"
                  "即指向该文件。",
        obligations=["仅美国境内无版权；境外权利由商务部保留。"],
    ))

    e.append(entry(
        "mizer", spdx=G3, kind="cran_description",
        locator="https://cloud.r-project.org/web/packages/mizer/DESCRIPTION",
        quote="License: GPL-3",
        rationale="有原文证据（CRAN DESCRIPTION 字段）。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "openmse", spdx=G3, kind="repo_description_field",
        locator=repo_raw("https://github.com/Blue-Matter/openMSE", "master", "DESCRIPTION"),
        quote="License: GPL-3",
        verdict="review_required",
        rationale="openMSE 是元包（只负责安装与加载家族成员）。它自己的 DESCRIPTION 是 GPL-3，"
                  "但家族里的 MSEtool / SAMtool / DLMtool 各有 DESCRIPTION，"
                  "DLMtool 里还内嵌了 DBSRA 等第三方方法的实现，条款需逐项核。",
        obligations=["逐个核 MSEtool / SAMtool / DLMtool 后再升级；"
                     "DLMtool 内嵌方法的原始许可需单独确认（见 dbsra 条目：两条实现不可互换）。"],
    ))

    e.append(entry(
        "ss3sim", spdx=MIT, kind="repo_license_file",
        locator=repo_raw("https://github.com/ss3sim/ss3sim", "master", "LICENSE"),
        quote="YEAR: 2019 / COPYRIGHT HOLDER: Kelli F. Johnson",
        rationale="LICENSE 是 R 生态的 MIT 模板（YEAR / COPYRIGHT HOLDER 两行 + MIT 正文）。",
        obligations=["保留版权与许可声明。"],
    ))

    e.append(entry(
        "ssmse", spdx=MIT, kind="repo_description_field",
        locator=repo_raw("https://github.com/nmfs-ost/SSMSE", "master", "DESCRIPTION"),
        quote="License: MIT + file LICENSE.md",
        rationale="DESCRIPTION 声明 MIT 并指向仓库内 LICENSE.md。",
        obligations=["保留版权与许可声明。"],
    ))

    e.append(entry(
        "fishpath", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="FishPath 是 NOAA 的在线决策支持工具（网页应用），不是可执行模型；"
                  "其使用条款在网站服务条款里，本轮未取得。",
        probe_log=["registry 无 repo 字段；docs 指向 fishpath 网页工具，未取得条款页面"],
    ))

    e.append(entry(
        "frdc_toolbox", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="FRDC Stock Assessment Toolbox 是方法索引网站，条目本身就是文档级；"
                  "网站内容的再利用条款未核。它引用的各实现许可另计（dbsra 条目即由它点名）。",
        probe_log=["registry 无 repo 字段；website 指向 toolbox.frdc.com.au"],
    ))

    e.append(entry(
        "r4ss", spdx=G3, kind="repo_description_field",
        locator=repo_raw("https://github.com/r4ss/r4ss", "master", "DESCRIPTION"),
        quote="License: GPL-3",
        rationale="有原文证据（DESCRIPTION 字段）。r4ss 是 SS3 的 R 后处理包，"
                  "与 ss3 本体（CC0）许可证不同——同一模型的工具链可以分属不同许可证。",
        obligations=[common_gpl_obligation],
    ))

    e.append(entry(
        "ss3diags", spdx="EUPL", kind="repo_description_field",
        locator=repo_raw("https://github.com/nmfs-ost/ss3diags", "master", "DESCRIPTION"),
        quote="License: EUPL", version_seen="2.2.2",
        verdict="review_required",
        rationale="同 jabba：声明 EUPL 但未标版本，1.1 与 1.2 的兼容条款不同。",
        spdx_note="DESCRIPTION 仅写 `EUPL`，未标版本。",
        obligations=["确认版本后补全。"],
    ))

    e.append(entry(
        "ramlegacy", spdx=MIT, kind="repo_license_file",
        locator=repo_raw("https://github.com/ropensci/ramlegacy", "master", "LICENSE"),
        quote="YEAR: 2019 / COPYRIGHT HOLDER: Kshitiz Gupta, Carl Boettiger",
        rationale="包的 LICENSE 是 MIT 模板，许可清楚。**但 RAM 数据库本体不是 MIT**——"
                  "包的许可证不能推断其下载的数据的条款，这是本条目最容易误判的地方，"
                  "所以台账把「包」与「数据」写在同一行的两个层面里。",
        obligations=["引用 RAM Legacy 数据库时按其自身要求署名；不得以包的 MIT 为由再分发数据库。"],
    ))

    e.append(entry(
        "fishbase_fishlife", spdx=None, kind=None, locator=None, quote=None,
        verdict="unknown",
        rationale="FishBase / FishLife 是数据库与在线服务，不是软件。FishBase 的条款明确限制"
                  "商业性批量使用并要求署名，属「有条款但非软件许可证」的情形，需单独列，"
                  "不能塞进软件许可证的四个档位里当 clear。",
        probe_log=["registry 无 repo 字段；未取得 FishBase 使用条款页面的原文摘录"],
    ))

    return e


def build_ledger() -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "generated_at": "2026-11-22",
        "purpose": (
            "许可证台账。registry 的 license_status 是结论，这里是结论的依据。"
            "两者由 tools/license_audit.py 强制一致——不允许只改一边。"
        ),
        "policy": {
            "clear": "代码有原文证据（可定位、可复述），且本库未重分发其代码或数据。",
            "review_required": "代码有证据，但有未满足的条件：库内重分发、许可证版本未指定、"
                               "或条目是家族级而只核了其中一个成员。",
            "unknown": "未找到任何许可证声明。法律上等于保留所有权利，比 copyleft 更严格——"
                       "不能读成「开源可随便用」。每条 unknown 必须附 probe_log。",
            "restricted": "明确禁止再分发。",
        },
        "layers": {
            "code": "软件许可证，覆盖仓库里的源代码与包内代码。",
            "data": "示例数据、评估输入、基准文件。GPL 覆盖代码不等于覆盖数据；"
                    "包的许可证也不能推断其下载的数据库条款。两层必须分开判。",
        },
        "entries": build_entries(),
    }


# --------------------------------------------------------------------------- #
# 校验
# --------------------------------------------------------------------------- #
def load(ledger_path: Path | None = None, registry_path: Path | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    ledger = yaml.safe_load((ledger_path or LEDGER).read_text(encoding="utf-8"))
    registry = yaml.safe_load((registry_path or REGISTRY).read_text(encoding="utf-8"))
    return ledger, registry


def check(ledger_path: Path | None = None, registry_path: Path | None = None) -> int:
    """返回 0 = 通过。路径可覆盖，测试靠它把台账复制到临时目录改一处再验。

    为什么校验函数要接受路径而不是写死：如果它只认固定路径，测试就只能改真文件，
    而「为了测校验器去改真台账」是自找麻烦——测试会互相污染。
    """
    ledger_file = ledger_path or LEDGER
    if not ledger_file.exists():
        print(f"FAIL 台账不存在: {ledger_file}")
        return 2

    ledger, registry = load(ledger_file, registry_path)
    entries = {e["model_id"]: e for e in ledger["entries"]}
    reg = {m["model_id"]: m for m in registry["models"]}
    problems: list[str] = []

    # 1. 全覆盖：registry 的每条都要有台账条目，反之亦然
    for mid in reg:
        if mid not in entries:
            problems.append(f"registry 有 {mid}，台账无对应条目")
    for mid in entries:
        if mid not in reg:
            problems.append(f"台账有 {mid}，registry 无此模型（改名了？）")

    for mid in sorted(set(entries) & set(reg)):
        e = entries[mid]
        m = reg[mid]
        verdict = e.get("verdict")

        # 2. 词表
        if verdict not in VERDICTS:
            problems.append(f"{mid}: verdict={verdict} 不在 {sorted(VERDICTS)} 内")
            continue

        # 3. 台账结论 == registry 结论。只改一边就是「说过但没做到」
        if verdict != m.get("license_status"):
            problems.append(
                f"{mid}: 台账 verdict={verdict} 与 registry license_status={m.get('license_status')} 不一致"
            )

        code = e.get("code") or {}
        data = e.get("data") or {}

        # 4. clear 必须有可定位、可复述的原文证据
        if verdict == "clear":
            if not code.get("spdx"):
                problems.append(f"{mid}: clear 但无 SPDX")
            if not code.get("evidence_locator"):
                problems.append(f"{mid}: clear 但无 evidence_locator（凭什么 clear？）")
            if not code.get("evidence_quote"):
                problems.append(f"{mid}: clear 但无 evidence_quote（无法复述原文）")
            if code.get("evidence_kind") not in EVIDENCE_KINDS:
                problems.append(f"{mid}: evidence_kind={code.get('evidence_kind')} 不在词表内")
            if code.get("spdx") in AMBIGUOUS_SPDX:
                problems.append(
                    f"{mid}: SPDX={code['spdx']} 本身不指明版本，义务无法列举，不能判 clear"
                )
            if data.get("redistributed_in_repo"):
                problems.append(
                    f"{mid}: 库内重分发了数据却判 clear——数据层权利未确认时不得 clear"
                )

        # 5. unknown 必须能证明「查过」
        if verdict == "unknown" and not e.get("probe_log"):
            problems.append(f"{mid}: unknown 但无 probe_log——无法区分「查不到」与「没查」")

        # 6. 重分发标记必须指向真实存在的路径
        for p in data.get("paths") or []:
            if not (ROOT / p).exists():
                problems.append(f"{mid}: data.paths 里的 {p} 不存在（台账与仓库脱节）")
        if data.get("paths") and not data.get("basis"):
            problems.append(f"{mid}: 重分发数据但未写 basis（来源与权利依据）")

        # 7. registry 侧的 license_evidence 必须指回台账，不允许各写各的
        ev = (m.get("sources") or {}).get("license_evidence") or ""
        if f"library/licenses.yaml#{mid}" not in ev:
            problems.append(f"{mid}: registry.license_evidence 未指向 library/licenses.yaml#{mid}")

    if problems:
        print(f"FAIL 发现 {len(problems)} 项问题：")
        for p in problems:
            print("  -", p)
        return 1

    print(f"通过：台账 {len(entries)} 条与 registry 完全一致，clear 条目证据齐全。")
    return 0


def stats() -> int:
    if not LEDGER.exists():
        print("台账不存在，先运行 build")
        return 2
    ledger, registry = load()
    entries = ledger["entries"]
    c = Counter(e["verdict"] for e in entries)
    print(f"台账条目: {len(entries)}   registry 模型: {len(registry['models'])}")
    for k in ("clear", "review_required", "unknown", "restricted"):
        print(f"  {k:16s} {c.get(k, 0):3d}")
    red = [e["model_id"] for e in entries if e["data"]["redistributed_in_repo"]]
    print(f"  库内重分发数据的条目: {red or '无'}")
    kinds = Counter((e["code"].get("evidence_kind") or "none") for e in entries)
    print("  证据种类:", dict(kinds))
    amb = [e["model_id"] for e in entries if e["code"].get("spdx") in AMBIGUOUS_SPDX]
    print(f"  许可证版本未指定: {amb or '无'}")
    return 0


def build() -> int:
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(
        yaml.safe_dump(build_ledger(), allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8",
    )
    print(f"已写 {LEDGER}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["build", "check", "stats"])
    args = ap.parse_args()
    return {"build": build, "check": check, "stats": stats}[args.cmd]()


if __name__ == "__main__":
    sys.exit(main())
