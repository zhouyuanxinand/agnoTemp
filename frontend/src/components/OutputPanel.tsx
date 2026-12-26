import { formatDuration } from './duration'
import { CheckCircleFilled, ClockCircleOutlined, CopyOutlined, DownOutlined, NodeIndexOutlined } from '@ant-design/icons'
import { Alert, App, Button, Spin, Tabs, Tooltip, Typography } from 'antd'
import { useState } from 'react'
import type { Health, Protocol } from '../api/protocol'
import type { RunState } from '../hooks/useAgentRun'

function EmptyResult() {
  return (
    <div className="empty">
      <svg width="120" height="96" viewBox="0 0 120 96" fill="none" aria-hidden="true">
        <ellipse cx="58" cy="84" rx="40" ry="5" fill="#eaf3f1" />
        <path d="M29 15h40a5 5 0 0 1 5 5v51a5 5 0 0 1-5 5H29a5 5 0 0 1-5-5V20a5 5 0 0 1 5-5Z"
          fill="#deeee9" stroke="#adcfc4" transform="rotate(-12 49 45)" />
        <rect x="36" y="12" width="53" height="68" rx="7" fill="white" stroke="#83b5a7" strokeWidth="1.7" />
        <path d="M48 28h19m-19 10h29M48 48h23M48 58h13" stroke="#93baaf" strokeWidth="3" strokeLinecap="round" />
        <circle cx="84" cy="68" r="15" fill="#187767" />
        <path d="m81 63 8 5-8 5Z" fill="white" stroke="white" strokeWidth="2" strokeLinejoin="round" />
        <path d="M100 18v10m-5-5h10M15 45v6m-3-3h6" stroke="#91b9ae" strokeWidth="2" strokeLinecap="round" />
      </svg>
      <strong>等待运行</strong>
      <p>提交输入后，在这里查看结果</p>
    </div>
  )
}

interface Props {
  run: RunState
  profile: Health['profile']
  protocol: 'json' | Protocol
  tab: string
  onTab: (tab: string) => void
  // 提供后可在运行诊断中打开本次请求的追踪。
  onTrace?: (correlationId: string) => void
}

const protocolNames = { json: 'JSON', agui: 'AG-UI', events: '步骤流 SSE' }
const resultNames = {
  idle: '等待运行', running: '运行中', cancelling: '正在取消', completed: '校验通过',
  failed: '失败', cancelled: '已取消', timeout: '执行超时', unknown: '结果未确认',
}
// closed 表示响应已正常读完，异常中断记为 disconnected。
const connections = { connecting: '连接中', connected: '已连接', closed: '已结束', disconnected: '已断开' }

function RunFooter({ run, protocol, profile, onTrace }: Pick<Props, 'run' | 'protocol' | 'profile' | 'onTrace'>) {
  const { message } = App.useApp()
  const [expanded, setExpanded] = useState(false)
  const canInspect = run.id && run.duration !== undefined
  const rejected = run.status !== 'cancelled' && run.httpStatus !== undefined && run.httpStatus >= 400 && run.httpStatus < 500
  const command = 'uv run --locked python -m app.core.trace_report --profile ' + profile
    + ' --correlation-id=' + run.id
  // 回调里会丢失属性的类型收窄，先取出请求 ID。
  const correlationId = run.id
  const openTrace = onTrace && correlationId ? () => onTrace(correlationId) : undefined
  async function copyDiagnostics() {
    // 仅复制白名单标识、结果和计时，不序列化整个状态、事件或步骤名。
    const data = {
      correlationId: run.id, runId: run.runId, gatewayId: run.gatewayId, profile, protocol, httpStatus: run.httpStatus,
      status: run.status, code: run.code, connection: run.connection, stopped: run.stopped,
      durationMs: run.duration, headersMs: run.headersMs,
      firstEventMs: run.firstEventMs, firstContentMs: run.firstContentMs,
      chunks: protocol === 'json' ? undefined : run.chunks,
      heartbeats: protocol === 'json' ? undefined : run.heartbeats,
    }
    try {
      await navigator.clipboard.writeText(JSON.stringify(data, null, 2))
      void message.success('已复制本次运行诊断')
    } catch {
      void message.info('浏览器未授权剪贴板，请手动复制诊断信息')
    }
  }
  return (
    <footer>
      <div className="run-meta" aria-live="polite">
        {run.status === 'completed' && <span className="succeeded"><CheckCircleFilled /> 已完成</span>}
        {run.duration !== undefined && <span><ClockCircleOutlined /> {formatDuration(run.duration)}</span>}
        {run.id ? <div className="run-actions">
          <Typography.Text className="trace" title={run.id} copyable={{ text: run.id }}>
            ID {run.id.slice(0, 8)}
          </Typography.Text>
          {canInspect && <Button type="link" size="small" aria-expanded={expanded}
            onClick={() => setExpanded(!expanded)}>
            运行诊断 <DownOutlined aria-hidden="true" rotate={expanded ? 180 : 0} />
          </Button>}
        </div> : <span>运行后显示耗时与请求 ID</span>}
      </div>
      {canInspect && expanded && (
        <section className="run-details" aria-label="本次运行诊断">
          <dl>
            <div><dt>调用协议</dt><dd>{protocolNames[protocol]}</dd></div>
            <div><dt>响应状态</dt><dd>{run.httpStatus ? 'HTTP ' + run.httpStatus : '未收到响应头'}</dd></div>
            {run.connection && <div><dt>连接状态</dt><dd>{connections[run.connection]}</dd></div>}
            <div><dt>客户端结果</dt><dd>{run.stopped ? '已停止接收' : resultNames[run.status]}</dd></div>
            <div><dt>客户端耗时</dt><dd>{formatDuration(run.duration)}</dd></div>
            {run.headersMs !== undefined && <div><dt>响应头耗时</dt><dd>{formatDuration(run.headersMs)}</dd></div>}
            {run.firstEventMs !== undefined && <div><dt>首个事件</dt><dd>{formatDuration(run.firstEventMs)}</dd></div>}
            {run.firstContentMs !== undefined &&
              <div><dt>首段内容</dt><dd>{formatDuration(run.firstContentMs)}</dd></div>}
            {protocol !== 'json' && <div><dt>文本分片</dt><dd>{run.chunks}</dd></div>}
            {protocol !== 'json' && <div><dt>心跳次数</dt><dd>{run.heartbeats}</dd></div>}
          </dl>
          <p>请求 ID <code>{run.id}</code></p>
          {run.gatewayId && <p>网关 ID <code>{run.gatewayId}</code>，用它查询网关日志中的 <code>gateway_id</code>。</p>}
          {run.runId && <p>运行 ID <code>{run.runId}</code></p>}
          {run.code && <p>错误码 <code>{run.code}</code></p>}
          <div className="run-details-actions">
            <Button size="small" icon={<CopyOutlined aria-hidden="true" />}
              onClick={() => void copyDiagnostics()}>复制诊断</Button>
            {openTrace && <Button size="small" icon={<NodeIndexOutlined aria-hidden="true" />}
              onClick={openTrace}>查看追踪</Button>}
          </div>
          {!run.httpStatus && <p>浏览器未收到响应头。用请求 ID 检查请求是否到达服务端。</p>}
          {rejected && !run.gatewayId && <p>按 <code>correlation_id</code> 查找 <code>
            {run.httpStatus === 403 ? 'auth.denied' : 'http.request.rejected'}
          </code>，核对请求是否被拒绝。</p>}
          {!!run.httpStatus && !rejected && <>
            {run.code === 'TRANSPORT_TIMEOUT'
              ? <p>核对网关日志，再用请求 ID 查找服务端的 <code>run.finished</code>。请勿直接重发。</p>
              : run.httpStatus >= 500
              ? <p>按 <code>correlation_id</code> 查找 <code>http.request.failed</code>。
                如有 <code>run.started</code>，再核对 <code>run.finished</code>。</p>
              : <p>服务日志写在启动后端的终端，容器部署用 <code>docker compose logs agent</code> 查看。
                按 <code>correlation_id</code> 检索，查看 <code>run.finished</code> 的运行结果。</p>}
            <p>点击「查看追踪」按已开放的权限排查本次运行。下面的命令在 <code>backend/</code> 目录执行，
              按请求 ID 列出各环节的耗时和用量。</p>
            <Typography.Text className="trace-command" copyable={{ text: command }}>{command}</Typography.Text>
          </>}
        </section>
      )}
    </footer>
  )
}

export function OutputPanel({ run, profile, protocol, tab, onTab, onTrace }: Props) {
  const { message } = App.useApp()
  const { result } = run
  const running = run.status === 'running' || run.status === 'cancelling'
  async function copyJson() {
    if (!result) return
    try {
      await navigator.clipboard.writeText(result.json)
      void message.success('已复制 JSON')
    } catch {
      onTab('json')
      void message.info('浏览器未授权剪贴板，请手动复制')
    }
  }

  return (
    <section className="panel output-panel" aria-label="运行结果">
      <Tabs
        activeKey={tab}
        onChange={onTab}
        tabBarExtraContent={<Tooltip title="复制 JSON">
          <Button type="text" aria-label="复制 JSON" icon={<CopyOutlined />}
            disabled={!result} onClick={() => void copyJson()} />
        </Tooltip>}
        items={[
          { key: 'preview', label: '结果预览' },
          { key: 'json', label: 'JSON' },
          { key: 'events', label: '事件流', disabled: protocol === 'json' },
        ]}
      />
      <div className="output-body">
        {run.status === 'idle' ? <EmptyResult /> : (
          <>
            {run.error && <Alert showIcon type={run.status === 'cancelled' ? 'info' : 'error'} title={run.error} />}
            {run.cancelWarning && <Alert showIcon type="warning" title={run.cancelWarning} />}
            {run.stopped &&
              <Alert showIcon type="info" title="已停止接收响应，服务端执行结果未确认。重新运行前请核对日志。" />}
            {tab !== 'json' && run.truncated &&
              <p className="event-note">仅显示最近 {run.events.length} 组事件，连续文本分片合并展示。</p>}
            {tab === 'events' ? (
              <ol className="event-log" aria-label="运行事件">
                {run.events.map((event, index) => (
                  <li key={index}>
                    <code>{event.type}</code>
                    <small>+{formatDuration(event.offsetMs)}</small>
                    {event.stepName && <span>{event.stepId && event.stepId + ' · '}{event.stepName}</span>}
                  </li>
                ))}
              </ol>
            ) : tab === 'preview' && result ? result.preview : (
              result && <pre>{result.json}</pre>
            )}
            {tab === 'preview' && protocol !== 'json' && run.events.some((e) => e.stepName) &&
              <ol className="steps" aria-label="工作流步骤">
                {run.events.filter((e) => e.stepName).map((e, i) => (
                  <li key={i}>{e.stepId && e.stepId + ' · '}{e.stepName} · {e.type === 'STEP_STARTED' ? '开始' : '完成'}</li>
                ))}
              </ol>}
            {running && <div className="processing" role="status"><Spin size="small" />
              {run.status === 'cancelling' ? '正在取消，等待服务端确认…' : '正在生成…'}</div>}
          </>
        )}
      </div>
      <RunFooter key={run.id} run={run} profile={profile} protocol={protocol} onTrace={onTrace} />
    </section>
  )
}
