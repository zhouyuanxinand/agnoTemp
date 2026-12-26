import { ExportOutlined, NodeIndexOutlined, PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import { Button, Segmented } from 'antd'
import type { ConnectionState } from '../hooks/useHealth'

const profiles = { dev: '开发环境', test: '测试环境', prod: '生产环境' }
const providers = { local: '本地模型', azure: 'Azure', openai: 'OpenAI 兼容' }

export type WorkspaceView = 'run' | 'trace'

export function Connection({ connection, retry, running = false, view, onView, home, observing }: {
  connection: ConnectionState
  retry: () => void
  running?: boolean
  home?: () => void
  observing: boolean
  view?: WorkspaceView
  onView?: (view: WorkspaceView) => void
}) {
  return (
    <header className="topbar">
      <div className={view && onView ? 'frame nav nav-views' : 'frame nav'}>
        <div className="brand">
          <svg width="35" height="35" viewBox="0 0 36 36" aria-hidden="true">
            <rect width="36" height="36" rx="10" fill="#115f55" />
            <path d="M7 25 16.8 8h4.5l-9.8 17H7Z" fill="#f3fffd" />
            <path d="M17 25h12l-6.2-10.6-2.4 4.1 1.6 2.8h-2.8Z" fill="#a5efcf" />
          </svg>
          <strong>中航 Agent</strong>
          <span className="nav-label">{observing ? '日志与观测' : view ? '调试工作台' : '服务首页'}</span>
        </div>
        <div className="connection">
          {home && <Button type="text" onClick={home}>返回首页</Button>}
          {view && onView && (
            <Segmented<WorkspaceView> aria-label="工作区视图" value={view} onChange={onView} options={[
              { value: 'run', label: '运行调试', icon: <PlayCircleOutlined aria-hidden="true" /> },
              { value: 'trace', label: '追踪查看', icon: <NodeIndexOutlined aria-hidden="true" /> },
            ]} />
          )}
          {connection.state === 'checking' && <span>连接中…</span>}
          {connection.state === 'offline' &&
            <Button icon={<ReloadOutlined />} onClick={retry}>重新连接</Button>}
          {(connection.state === 'ready' || connection.state === 'locked') && (
            <>
              <span className="environment">
                <i className="dot" />
                {profiles[connection.health.profile]} · {providers[connection.health.provider]}
              </span>
              {connection.state === 'ready' && !observing &&
                <Button aria-label="刷新入口" title={running ? '运行结束后可刷新入口' : '刷新入口'} type="text" disabled={running}
                  icon={<ReloadOutlined />} onClick={retry} />}
              {connection.health.profile !== 'prod' && !connection.health.auth_required &&
                <a className="docs-link" href="/docs" target="_blank" rel="noreferrer">
                  API 文档 <ExportOutlined />
                </a>}
            </>
          )}
        </div>
      </div>
    </header>
  )
}
