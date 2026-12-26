import { z } from 'zod'
import { Unauthorized } from './client'

// 追踪响应来自 Agno 的查询接口，先按约定校验，再交给页面。
const traceId = z.string().regex(/^[a-f0-9]{32}$/)
const revision = z.string().regex(/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/).optional()
const instant = z.string().datetime({ offset: true })
const status = z.enum(['OK', 'ERROR', 'UNSET']).catch('UNSET')
// 输入输出约定为文本，接口会省略空值。出现其他类型时按 JSON 展示，不丢弃内容。
const text = z.unknown().optional().transform((value) => {
  if (value === undefined || value === null) return undefined
  return typeof value === 'string' ? value : JSON.stringify(value)
})
const count = z.number().nullish()

export interface TraceNode {
  id: string
  name: string
  type: string
  duration: string
  start_time: string
  end_time: string
  status: TraceStatus
  input?: string
  output?: string
  error?: string
  spans?: TraceNode[]
}

export type TraceStatus = z.infer<typeof status>
export const traceNodeSchema: z.ZodType<TraceNode> = z.lazy(() =>
  z.object({
    id: z.string(),
    name: z.string(),
    type: z.string(),
    duration: z.string(),
    start_time: instant,
    end_time: instant,
    status,
    input: text,
    output: text,
    error: text,
    spans: z.array(traceNodeSchema).optional(),
  }))

export const traceSummarySchema = z.object({
  trace_id: traceId,
  name: z.string(),
  status,
  duration: z.string(),
  start_time: instant,
  end_time: instant,
  total_spans: z.number(),
  error_count: z.number(),
  input: text,
  run_id: z.string().optional(),
  agent_id: z.string().optional(),
  team_id: z.string().optional(),
  workflow_id: z.string().optional(),
})
export type TraceSummary = z.infer<typeof traceSummarySchema>

export const tracePageSchema = z.object({
  data: z.array(traceSummarySchema),
  meta: z.object({
    page: z.number(),
    limit: z.number(),
    total_pages: z.number(),
    total_count: z.number(),
  }),
})
export type TracePage = z.infer<typeof tracePageSchema>

export const traceDetailSchema = traceSummarySchema.extend({
  output: text,
  session_id: z.string().optional(),
  tree: z.array(traceNodeSchema),
})
export type TraceDetail = z.infer<typeof traceDetailSchema>

// 平台并入追踪记录的用量、标识和运行结果。未上报的分项保持为空，不按 0 处理。
export const traceUsageSchema = z.object({
  trace_id: traceId,
  revision,
  config_revision: revision,
  correlation_id: z.string().regex(/^[a-zA-Z0-9._-]{1,64}$/).optional(),
  run_id: z.string().optional(),
  entry_id: z.string().optional(),
  entry_kind: z.enum(['api', 'agent', 'team', 'workflow']).optional(),
  protocol: z.enum(['http', 'json', 'agui', 'events', 'native', 'python']).optional(),
  status: count, method: z.string().optional(), route: z.string().optional(),
  // 非成功的运行结果附带稳定的失败类别，用于区分追踪本身出错和运行出错。
  outcome: z.enum(['success', 'error', 'timeout', 'cancelled']).optional(),
  error_code: z.string().optional(),
  error_type: z.string().optional(),
  duration_ms: count,
  ttft_ms: count,
  input_tokens: count,
  output_tokens: count,
  cache_read_tokens: count,
  reasoning_tokens: count,
  model_calls: count,
  metered_calls: count,
  tool_calls: count,
  tool_errors: count,
  tool_limit_rejections: z.number().int().nonnegative().nullish(),
  workflow_steps: count,
  step_errors: count,
})
export type TraceUsage = z.infer<typeof traceUsageSchema>

const metrics = z.object({
  success: z.number(), p50_ms: count, p95_ms: count, p95_ttft_ms: count, ttft_samples: count,
  input_tokens: count, output_tokens: count, cache_read_tokens: count, model_calls: count, metered_calls: count,
})
const rollup = metrics.extend({ runs: z.number() })
const stage = z.enum(['model.finished', 'tool.finished', 'workflow.step.finished'])
const labels = z.object({
  component_id: z.string().optional(), model_id: z.string().optional(),
  tool_name: z.string().optional(), step_name: z.string().optional(),
  skill_name: z.string().nullish(), model_round: z.number().int().positive().optional(),
})
const run = traceUsageSchema.extend({ end_time: instant, version: z.string().optional() })
const overview = z.object({
  store: z.literal('ready'), runs: z.number(), has_more: z.boolean(), items: z.array(run),
  totals: metrics, bucket_seconds: z.number(),
  buckets: z.array(rollup.extend({ start: instant })),
  entries: z.array(rollup.extend({ entry_id: z.string(), entry_kind: z.string() })),
  errors: z.record(z.string(), z.number()),
  stages: z.array(labels.extend({
    name: stage, calls: z.number(), timed_calls: z.number(), total_ms: count, error: z.number(),
  })),
})
export type Overview = z.infer<typeof overview>
const overviewResult = z.union([overview, z.object({ store: z.enum(['missing', 'uninitialized']) })])
const timeline = z.array(traceUsageSchema.extend({
  ...labels.shape, name: z.string(), start_time: instant, offset_ms: count, task_id: z.string().optional(),
  span_id: z.string(), parent_span_id: z.string().nullable(), step_id: z.string().optional(),
}))
export type Timeline = z.infer<typeof timeline>

const event = labels.extend({
  timestamp: instant, level: z.string(), event: z.string(), correlation_id: traceUsageSchema.shape.correlation_id.nullable(),
  trace_id: traceId.nullable(), duration_ms: count, error_code: z.string().nullish(), status: count,
  entry_id: z.string().nullish(), dependency: z.string().nullish(),
  outcome: traceUsageSchema.shape.outcome.nullable().catch(undefined),
  route: z.string().nullish(), method: z.string().nullish(),
  span_id: z.string().nullish(), task_id: z.string().nullish(), input_tokens: count, output_tokens: count,
  reasoning_tokens: count, cache_read_tokens: count, model_calls: count, tool_calls: count,
})
const logs = z.object({
  date: z.string().date(), next: z.string().nullable(),
  items: z.array(z.object({ file: z.string(), line: z.string() }).transform(({ file, line }) => ({
    file, line, ...event.parse(JSON.parse(line)),
  }))),
})

export function getOverview(params: URLSearchParams, token: string, signal: AbortSignal) {
  return request('/api/v1/traces/overview?' + params, token, signal, overviewResult)
}

export function getTimeline(params: URLSearchParams, token: string, signal: AbortSignal) {
  return request('/api/v1/traces/timeline?' + params, token, signal, timeline)
}

export function getLogs(params: URLSearchParams, token: string, signal: AbortSignal) {
  return request('/api/v1/traces/logs?' + params, token, signal, logs)
}
export type LogEntry = z.infer<typeof logs>['items'][number]

export function validRequestId(value: string, token: string) {
  return value !== token && !/^sk-/i.test(value) && /^[a-zA-Z0-9._-]{1,64}$/.test(value)
}

export class TraceError extends Error {
  constructor(message: string, readonly kind: 'disabled' | 'unavailable' | 'invalid' | 'failed' | 'missing') {
    super(message)
  }
}

async function request<T>(path: string, token: string, signal: AbortSignal, schema: z.ZodType<T>) {
  const response = await fetch(path, {
    signal, cache: 'no-store', redirect: 'error',
    headers: { Authorization: 'Bearer ' + token },
  })
  const id = response.headers.get('X-Correlation-ID')
  if (response.status === 401) {
    throw new Unauthorized(id && validRequestId(id, token) ? id : undefined)
  }
  if (!response.ok) throw failure(response)
  return schema.parse(await response.json())
}

function failure(response: Response) {
  const code = response.status
  // 服务未登记追踪接口时返回不带标识的 404。已登记但没有这条记录时，平台接口附带固定标识。
  if (code === 404) {
    return response.headers.get('X-Error-Code') === 'TRACE_NOT_FOUND'
      ? new TraceError('没有找到该请求的追踪', 'missing')
      : new TraceError('服务未开放追踪查看', 'disabled')
  }
  if (code === 503) return new TraceError('追踪存储未启用或暂时不可用', 'unavailable')
  if (code === 422) return new TraceError('标识格式无效', 'invalid')
  return new TraceError('追踪查询失败，请检查服务版本和代理配置', 'failed')
}

export interface TraceQuery {
  page: number
  limit: number
  status?: 'OK' | 'ERROR'
  start?: string
}

export async function listTraces(query: TraceQuery, token: string, signal: AbortSignal) {
  const params = new URLSearchParams({ page: String(query.page), limit: String(query.limit) })
  if (query.status) params.set('status', query.status)
  if (query.start) params.set('start_time', query.start)
  return request('/traces?' + params, token, signal, tracePageSchema)
}

export function getTrace(id: string, token: string, signal: AbortSignal) {
  return request('/traces/' + id, token, signal, traceDetailSchema).catch((error: unknown) => {
    // 列表刷新后记录可能已被清理，按「记录不存在」说明，不提示服务未开放追踪查看。
    if (error instanceof TraceError && error.kind === 'missing') {
      throw new TraceError('这条追踪记录已不存在，请刷新追踪列表', 'missing')
    }
    throw error
  })
}

// 尚无记录只对应带 TRACE_NOT_FOUND 的 404。未开放和存储故障仍交给页面处理。
function queryUsage(path: string, token: string, signal: AbortSignal) {
  return request(path, token, signal, traceUsageSchema).catch((error: unknown) => {
    if (error instanceof TraceError && error.kind === 'missing') return undefined
    throw error
  })
}

export function getTraceUsage(id: string, token: string, signal: AbortSignal) {
  return queryUsage('/api/v1/traces/usage?' + new URLSearchParams({ trace_id: id }), token, signal)
}

export function lookupTrace(correlationId: string, token: string, signal: AbortSignal) {
  const params = new URLSearchParams({ correlation_id: correlationId })
  return queryUsage('/api/v1/traces/lookup?' + params, token, signal)
}

export const traceTypeNames: Record<string, string> = {
  AGENT: 'Agent', TEAM: 'Team', WORKFLOW: 'Workflow', LLM: '模型', TOOL: '工具', UNKNOWN: '环节',
}
// 平台在运行未成功结束时追加的结果环节没有 Agno 类型，按名称标注。
export function traceTypeName(node: Pick<TraceNode, 'name' | 'type'>) {
  return node.name === 'run.failed' ? '结果' : traceTypeNames[node.type] ?? node.type
}
export const traceStatusNames = { OK: '成功', ERROR: '出错', UNSET: '未标记' } as const
export const traceOutcomeNames = { success: '成功', error: '出错', timeout: '超时', cancelled: '已取消' } as const
