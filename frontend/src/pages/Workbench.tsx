import {
  ApiOutlined, AppstoreOutlined, ClearOutlined, CodeOutlined,
  PlayCircleFilled, ReadOutlined, SnippetsOutlined, StopOutlined,
} from '@ant-design/icons'
import { Alert, Button, Input, Segmented } from 'antd'
import { useState } from 'react'
import { MAX_INPUT, parseFields, prepareText, type Fields, type Mode } from '../api/protocol'
import { Connection, type WorkspaceView } from '../components/Connection'
import { OutputPanel } from '../components/OutputPanel'
import { RequestExample } from '../components/RequestExample'
import { TracesPanel } from '../components/TracesPanel'
import { kindNames, type Entry } from '../features/catalog'
import { useAgentRun } from '../hooks/useAgentRun'
import { useHealth, type ConnectionState } from '../hooks/useHealth'

export function Workbench() {
  const { connection, connect, lock } = useHealth()
  const [view, setView] = useState<WorkspaceView>('run')
  const ready = connection.state === 'ready'
  const retry = () => connect(ready ? connection.token : '')
  if (ready && connection.entries[0]) {
    return <Runner first={connection.entries[0]} connection={connection} retry={retry} lock={lock} />
  }
  const showLogs = ready && connection.capabilities.logViewer
  return (
    <>
      <Connection connection={connection} retry={retry} view={showLogs ? view : undefined} onView={setView} />
      <main className="frame workspace" hidden={showLogs && view === 'trace'}>
        {connection.state === 'offline' &&
          <Alert showIcon type="error" title={connection.error} />}
        {connection.state === 'locked' &&
          <Access connect={connect} error={connection.error} />}
        {ready && <EmptyWorkbench />}
      </main>
      {showLogs && view === 'trace' &&
        <TracesPanel requiresKey={false} logs hidden={false} profile={connection.health.profile} />}
    </>
  )
}

function Access({ connect, error }: { connect: (value: string) => void; error?: string }) {
  const [token, setToken] = useState('')
  return (
    <form className="setup access" onSubmit={(event) => {
      event.preventDefault()
      if (token.trim()) connect(token.trim())
    }}>
      <h1>连接调试台</h1>
      <p>使用服务令牌加载入口。令牌只保留在本页内存中。</p>
      <label htmlFor="access-key">服务令牌</label>
      <Input.Password id="access-key" autoComplete="off" placeholder="输入 AGENT_API_KEY"
        value={token} onChange={(event) => setToken(event.target.value)} />
      {error && <Alert showIcon type="error" title={error} />}
      <Button type="primary" htmlType="submit" disabled={!token.trim()}>加载入口</Button>
    </form>
  )
}

function EmptyWorkbench() {
  return (
    <section className="setup" aria-labelledby="setup-title">
      <div className="setup-icon"><ApiOutlined /></div>
      <h1 id="setup-title">尚未接入 Agent</h1>
      <p>当前没有公开入口。注册后重启后端，点击右上角刷新即可调试。</p>
      <ol>
        <li>
          <CodeOutlined />
          <div><strong>注册 Agent、Team 或 Workflow</strong><code>backend/app/registry.py</code></div>
        </li>
        <li>
          <AppstoreOutlined />
          <div><strong>按需定制结果展示</strong><code>frontend/src/features/</code></div>
        </li>
      </ol>
      <p className="setup-guide"><ReadOutlined /> 接入步骤见 <code>documents/Agent开发操作手册.md</code></p>
    </section>
  )
}

interface RunnerProps {
  first: Entry
  connection: Extract<ConnectionState, { state: 'ready' }>
  retry: () => void
  lock: (error: string) => void
}

function Runner({ first, connection, retry, lock }: RunnerProps) {
  const { entries: agents, token, capabilities, health: { profile } } = connection
  const { canCancel } = capabilities
  const { run, start, cancel, stopReceiving, reset } = useAgentRun(lock, capabilities)
  const [agent, setAgent] = useState(first)
  const [drafts, setDrafts] = useState(() => new Map<string, string>())
  const [options, setOptions] = useState(() => new Map<string, string>())
  const [mode, setMode] = useState<Mode>('stream')
  const [tab, setTab] = useState('preview')
  const [view, setView] = useState<WorkspaceView>('run')
  // 首次打开后保留追踪页面，切回运行调试时不清空筛选条件和选中的追踪。
  const [tracesVisited, setTracesVisited] = useState(false)
  const [traceRequest, setTraceRequest] = useState<{ id: string; seq: number }>()
  const { draft: text, submitted: content } = prepareText(drafts.get(agent.id) ?? agent.example)
  const running = run.status === 'running' || run.status === 'cancelling'
  const workflow = agent.protocol === 'events'
  const modes = [
    { value: 'stream' as const, label: workflow ? '步骤流 SSE' : 'AG-UI 流式' },
    { value: 'json' as const, label: 'HTTP JSON' },
  ]
  const hasFields = mode === 'json' || workflow
  const draft = options.get(agent.id) ?? ''
  const extra = hasFields ? draft : ''
  let fields: Fields | undefined
  try { fields = parseFields(extra) } catch { fields = undefined }
  const length = Array.from(content).length
  const canRun = fields !== undefined
    && length > 0 && length <= MAX_INPUT && !running

  function clearOutput() {
    reset()
    setTab('preview')
  }

  function edit(value: string) {
    setDrafts((prev) => new Map(prev).set(agent.id, value))
    if (run.status !== 'idle') clearOutput()
  }

  function submit() {
    if (!canRun || !fields) return
    void start(agent, mode, content, token, fields)
  }

  const workspace = (
    <main className="frame workspace">
      <div className="intro">
        <div>
          <h1>{agent.name} · {kindNames[agent.kind]}</h1>
          <p>{agent.description}</p>
        </div>
        <Segmented<string>
          aria-label="选择入口" className="agent-switch" size="large"
          value={agent.id} disabled={running}
          options={agents.map(({ id, name, icon }) => ({ label: name, title: id, value: id, icon }))}
          onChange={(id) => {
            const selected = agents.find((item) => item.id === id)
            if (selected) {
              clearOutput()
              setAgent(selected)
            }
          }}
        />
      </div>
      <div className="panels">
        <section className="panel input-panel" aria-label="输入与运行">
          <div className="input-header">
            <label htmlFor="source">{agent.inputLabel}</label>
            <div>
              {agent.example && <Button type="text" icon={<SnippetsOutlined aria-hidden="true" />} disabled={running}
                onClick={() => edit(agent.example)}>填入示例</Button>}
              <Button type="text" icon={<ClearOutlined aria-hidden="true" />} disabled={running || !text}
                onClick={() => edit('')}>清空</Button>
            </div>
          </div>
          <div className="editor">
            <Input.TextArea id="source" placeholder={agent.placeholder}
              value={text} readOnly={running} aria-describedby="counter"
              count={{ max: MAX_INPUT, strategy: () => length }}
              onChange={(event) => edit(event.target.value)}
              onKeyDown={(event) => {
                if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  submit()
                }
              }}
            />
            <span id="counter" className={length > MAX_INPUT ? 'over' : ''}>
              {length} / {MAX_INPUT}
            </span>
          </div>
          <div className="mode-row">
            <span>调用方式</span>
            <Segmented<Mode> aria-label="调用方式" value={mode} options={modes} disabled={running}
              onChange={(value) => { setMode(value); clearOutput() }} />
          </div>
          {hasFields && <details className="extra-fields">
            <summary>附加参数</summary>
            <label htmlFor="extra">JSON 字段</label>
            <Input.TextArea id="extra" value={extra} readOnly={running} autoSize={{ minRows: 2, maxRows: 6 }}
              placeholder="输入 JSON 对象，正文请使用上方输入框" status={fields ? undefined : 'error'}
              onChange={(event) => {
                const value = event.target.value
                setOptions((prev) => new Map(prev).set(agent.id, value))
                if (run.status !== 'idle') clearOutput()
              }} />
          </details>}
          {!hasFields && draft.trim() &&
            <Alert showIcon type="warning" title="AG-UI 仅发送正文。附加参数已保留，切回 HTTP JSON 可一并发送。" />}
          {!fields && <Alert type="error" showIcon title="附加参数需为有效的 JSON 对象，不能覆盖 text。长编号请使用字符串。" />}
          <div className="endpoint">
            <code><b>POST</b> {agent.endpoints[mode]}</code>
            <RequestExample agent={agent} mode={mode} health={connection.health} capabilities={capabilities} />
          </div>
          <footer className="submit-row">
            {running && canCancel
              ? <Button size="large" onClick={stopReceiving}>停止接收</Button>
              : <span className="shortcut"><kbd>Ctrl</kbd> + <kbd>Enter</kbd> 运行</span>}
            {running && canCancel
              ? <Button danger icon={<StopOutlined aria-hidden="true" />} size="large"
                  disabled={run.status === 'cancelling'} onClick={() => void cancel()}>取消运行</Button>
              : running
                ? <Button size="large" aria-label="停止接收（不会请求后端停止运行）" onClick={stopReceiving}>停止接收</Button>
                : <Button type="primary" icon={<PlayCircleFilled aria-hidden="true" />} size="large" disabled={!canRun}
                    onClick={submit}>运行 {kindNames[agent.kind]}</Button>}
          </footer>
        </section>
        <OutputPanel run={run} profile={profile} protocol={mode === 'json' ? 'json' : agent.protocol}
          tab={tab} onTab={setTab}
          onTrace={(id) => {
            setTraceRequest((prev) => ({ id, seq: (prev?.seq ?? 0) + 1 }))
            setView('trace')
          }} />
      </div>
    </main>
  )
  return (
    <>
      <Connection connection={connection} retry={retry} running={running} view={view}
        onView={(next) => { setView(next); setTracesVisited(tracesVisited || next === 'trace') }} />
      {/* 切到追踪查看时保留运行调试的页面，进行中的流式接收不中断。 */}
      <div hidden={view !== 'run'}>{workspace}</div>
      {(tracesVisited || traceRequest) && (
        <TracesPanel requiresKey={capabilities.traceViewer} overview={capabilities.traceOverview}
          logs={capabilities.logViewer} hidden={view !== 'trace'} profile={profile} lookup={traceRequest} />
      )}
    </>
  )
}
