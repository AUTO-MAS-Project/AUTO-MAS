const suppressedCompletionTaskIds = new Set<string>()

/**
 * 登记由原生配置/查看会话自行播报结束反馈的任务，
 * 仅抑制其成功或取消的全局完成提示，不影响错误终态与脚本更新任务。
 */
export function suppressTaskCompletionFeedback(taskId: string) {
  if (suppressedCompletionTaskIds.size >= 100) {
    const oldest = suppressedCompletionTaskIds.values().next().value
    if (oldest !== undefined) suppressedCompletionTaskIds.delete(oldest)
  }
  suppressedCompletionTaskIds.add(taskId)
}

export function consumeSuppressedTaskCompletion(taskId: string): boolean {
  return suppressedCompletionTaskIds.delete(taskId)
}
