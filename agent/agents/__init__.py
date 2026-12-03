# -*- coding: utf-8 -*-
"""多智能体运行时。

与旧的 `agent.orchestrator`（确定性流水线）并列存在：
  · 智能体模式：规划智能体调度，各角色自己调模型决策（本包）；
  · 规则模式：旧流程，保留给离线/无凭据环境与既有测试。

入口在 `agent.chat`：默认走智能体模式，`--rules` 才走旧流程。
"""

from agent.agents.base import State, available
from agent.agents.runtime import AgentRuntime, run

__all__ = ["AgentRuntime", "State", "available", "run"]
