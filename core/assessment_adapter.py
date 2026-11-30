#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""评估模型适配器的通用骨架。

四件事在这里做掉，具体模型适配器只关心「怎么把数据喂进去、怎么把结果掏出来」：
  1. 有界执行：墙钟超时 + 重试次数上限 + 指数退避加抖动，不做无上限循环；
  2. 幂等：同一份输入 + 同一份配置 + 同一版本，落到同一个 run 目录，可复用；
  3. 异常分类：可重试 / 需人工 / 终止，三类走不同路径，不混为一谈；
  4. 产物可追溯：每次运行都有 trace_id 与 run 目录，日志不写数据原文。

设计上刻意不引入 pandas：输入用轻量的 dict-of-list，减少依赖，也让适配器可以在
最小环境里被测试。
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import shutil
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger("fishassesshub.adapter")


# --------------------------------------------------------------------------- #
# 异常分类：三类，处理方式完全不同
# --------------------------------------------------------------------------- #
class AdapterError(Exception):
    """适配器错误基类。code 用于机器判定，message 给人看。"""

    code = "E_ADAPTER"

    def __init__(self, message: str, *, detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class InputValidationError(AdapterError):
    """输入不合格。确定性错误，重试无意义。"""

    code = "E_INPUT"


class EnvironmentNotReady(AdapterError):
    """运行环境缺失（无解释器、缺包）。必须明确失败，禁止降级出数。"""

    code = "E_ENV"


class ModelRunError(AdapterError):
    """模型执行失败。确定性错误，不重试。"""

    code = "E_RUN"


class RetryableError(ModelRunError):
    """临时性失败（超时、资源争用）。可重试，但有次数上限。"""

    code = "E_RETRYABLE"


class DiagnosticsError(AdapterError):
    """拟合完成但诊断不合格。产物保留，结论不输出。"""

    code = "E_DIAG"


# --------------------------------------------------------------------------- #
# 运行产物
# --------------------------------------------------------------------------- #
@dataclass
class RunArtifact:
    trace_id: str
    run_dir: Path
    exit_code: int
    duration_s: float
    reused: bool = False
    stdout_tail: list[str] = field(default_factory=list)

    def path(self, name: str) -> Path:
        return self.run_dir / name

    def exists(self, name: str) -> bool:
        return (self.run_dir / name).exists()

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "run_dir": str(self.run_dir),
            "exit_code": self.exit_code,
            "duration_s": round(self.duration_s, 3),
            "reused": self.reused,
        }


@dataclass
class Issue:
    """一条输入校验结果。severity=block 表示必须拒绝执行。"""

    rule_id: str
    severity: str
    message: str
    location: str = ""

    def __str__(self) -> str:
        where = f" @{self.location}" if self.location else ""
        return f"[{self.rule_id}/{self.severity}] {self.message}{where}"


# --------------------------------------------------------------------------- #
# 适配器基类
# --------------------------------------------------------------------------- #
class AssessmentAdapter(ABC):
    """统一接口：validate_input / run / extract_results / diagnose。

    子类必须实现 validate_input、_invoke、extract_results、diagnose。
    run 的骨架（超时、重试、幂等、trace）由基类提供，避免每个模型各写一套。
    """

    model_id: str = "unknown"
    adapter_version: str = "0.1.0"

    def __init__(self, workdir: str | Path) -> None:
        self.workdir = Path(workdir)
        (self.workdir / "runs").mkdir(parents=True, exist_ok=True)

    # ---------------- 子类实现 ----------------
    @abstractmethod
    def validate_input(self, data: Any, config: dict[str, Any] | None = None) -> list[Issue]:
        """返回全部问题，而不是遇到第一个就抛——一次告诉用户所有错，省一轮往返。"""

    @abstractmethod
    def _invoke(self, data: Any, config: dict[str, Any], run_dir: Path, timeout_s: float) -> tuple[int, list[str]]:
        """实际调用模型。返回 (exit_code, stdout_tail)。阻塞失败请抛 RetryableError。"""

    @abstractmethod
    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        """把模型私有产物转成统一输出。缺失项用 None 显式表示，禁止填 0。"""

    @abstractmethod
    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        """返回机器可判定的诊断结论。"""

    @abstractmethod
    def preflight(self) -> dict[str, Any]:
        """检查运行环境。缺依赖抛 EnvironmentNotReady，不做任何静默降级。"""

    # ---------------- 基类提供 ----------------
    def _idempotency_key(self, data: Any, config: dict[str, Any]) -> str:
        payload = json.dumps(
            {"model": self.model_id, "adapter": self.adapter_version, "data": data, "config": config},
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def run(
        self,
        data: Any,
        config: dict[str, Any] | None = None,
        *,
        timeout_s: float = 600.0,
        max_attempts: int = 2,
        reuse: bool = True,
    ) -> RunArtifact:
        config = config or {}

        issues = self.validate_input(data, config)
        blocking = [i for i in issues if i.severity == "block"]
        if blocking:
            raise InputValidationError(
                "输入未通过校验，共 %d 项阻断问题" % len(blocking),
                detail={"issues": [str(i) for i in issues]},
            )

        key = self._idempotency_key(data, config)
        run_dir = self.workdir / "runs" / key
        done_marker = run_dir / "COMPLETED"

        if reuse and done_marker.exists():
            logger.info("复用已有运行结果 key=%s", key)
            return RunArtifact(
                trace_id=(run_dir / "TRACE_ID").read_text(encoding="utf-8").strip(),
                run_dir=run_dir,
                exit_code=0,
                duration_s=0.0,
                reused=True,
            )

        # 同一 key 的目录里可能残留上一次「失败尝试」的产物（error.txt、半写的
        # key_quantities.json）。若不清理，就会出现「本次失败了，却读到上次的
        # 结果文件」——这是最难发现的静默错误，宁可整目录重建。
        if run_dir.exists():
            logger.info("清理上次未完成的运行目录 key=%s", key)
            shutil.rmtree(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        trace_id = uuid.uuid4().hex[:12]
        (run_dir / "TRACE_ID").write_text(trace_id, encoding="utf-8")

        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            started = time.monotonic()
            logger.info("开始运行 model=%s trace=%s attempt=%d/%d", self.model_id, trace_id, attempt, max_attempts)
            try:
                exit_code, tail = self._invoke(data, config, run_dir, timeout_s)
                duration = time.monotonic() - started
                if exit_code != 0:
                    raise ModelRunError(
                        f"模型以非零码退出: {exit_code}",
                        detail={"exit_code": exit_code, "stderr_tail": tail[-20:]},
                    )
                (run_dir / "COMPLETED").write_text(
                    json.dumps({"trace_id": trace_id, "duration_s": round(duration, 3)}), encoding="utf-8"
                )
                return RunArtifact(trace_id, run_dir, exit_code, duration, False, tail)
            except RetryableError as exc:
                last_error = exc
                duration = time.monotonic() - started
                if attempt >= max_attempts:
                    logger.error("重试耗尽 trace=%s: %s", trace_id, exc.message)
                    raise
                backoff = min(2.0 ** (attempt - 1), 8.0) + random.uniform(0, 0.5)
                logger.warning(
                    "可重试失败 trace=%s 第%d次，%.2fs 后重试: %s", trace_id, attempt, backoff, exc.message
                )
                time.sleep(backoff)
            except AdapterError:
                raise
            except Exception as exc:  # 未预期异常不能吞
                raise ModelRunError(f"适配器内部异常: {exc!r}") from exc

        raise last_error or ModelRunError("未知失败")

    @staticmethod
    def _tail(lines: Sequence[str], n: int = 20) -> list[str]:
        return list(lines)[-n:]
