// 服务端指标和原始日志保留毫秒。Agno 内容追踪沿用原生的带单位字符串。
export function formatDuration(value?: number | string | null) {
  if (value == null) return '—'
  if (typeof value === 'string') {
    const match = /^(\d+(?:\.\d+)?)\s*(ms|s)$/.exec(value)
    if (!match) return value
    value = Number(match[1]) * (match[2] === 's' ? 1000 : 1)
  }
  if (value >= 1000) return Number((value / 1000).toFixed(3)) + ' s'
  return value > 0 && value < 0.01 ? '<0.01 ms' : Number(value.toFixed(2)) + ' ms'
}
