---
name: mas-worktree
description: "Use when creating an AUTO-MAS worktree, preparing dependencies, diagnosing an unknown or broken Python environment, or handling duplicate virtual environments. Skip read-only inspection, dependency-free checks, and routine commands in a verified environment."
---

# AUTO-MAS worktree

## Python 环境

- 先复用当前仓库或已登记的 `.venv` / `UV_PROJECT_ENVIRONMENT`（跑测试用 `uv run --no-sync` 或直接调对应 `python.exe`）。
- 依赖缺失或版本不匹配时，不要静默新建第二个 `.venv`；先说明缺什么，确认后再执行 `uv sync --locked --group dev`。
- 验证时不要触碰正式版进程和端口 `36163`。
