import { ApiOutlined } from '@ant-design/icons'
import { Alert, App as AntApp, Button, ConfigProvider, Space } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { useState } from 'react'
import { Connection } from '../components/Connection'
import { TracesPanel } from '../components/TracesPanel'
import { useHealth } from '../hooks/useHealth'
import { Access, EmptyWorkbench, Workbench } from '../pages/Workbench'
import { usePage, type Observation } from './routes'
import { theme } from './theme'

function Platform() {
  const { page, observation, go } = usePage()
  const { connection, connect, lock } = useHealth(page === 'playground')
  const [running, setRunning] = useState(false)
  const ready = connection.state === 'ready'
  const observing = typeof page === 'object'
  const loaded = ready && connection.loaded
  const caps = ready ? connection.capabilities : undefined
  const firstView = caps?.traceOverview ? 'overview' : caps?.logViewer ? 'logs' : caps?.traceViewer ? 'content' : undefined
  const initial: Observation = { view: firstView ?? 'overview' }
  const retry = () => connect(ready ? connection.token : '')
  const home = page === 'home' ? undefined : () => go('home')
  return (
    <>
      <Connection connection={connection} retry={retry} running={running} observing={observing} home={home}
        view={loaded && page !== 'home' && page !== 'missing' ? observing ? 'trace' : 'run' : undefined}
        onView={(next) => go(next === 'run' ? 'playground' : observation ?? initial)} />
      {page === 'missing' ? <main className="frame workspace"><Alert type="warning" showIcon title="页面不存在" /></main>
        : connection.state === 'offline' ? <main className="frame workspace"><Alert showIcon type="error" title={connection.error} /></main>
        : connection.state === 'locked' ? <main className="frame workspace"><Access connect={connect} error={connection.error} /></main>
        : ready && page === 'home' ? (
          <main className="frame workspace">
            <section className="setup" aria-labelledby="home-title">
              <div className="setup-icon"><ApiOutlined /></div>
              <h1 id="home-title">Agent 服务已就绪</h1>
              <p>{firstView || connection.health.workbenchEnabled ? '选择需要使用的功能。' : '当前没有已开放的控制台页面。'}</p>
              <Space wrap>
                {connection.health.workbenchEnabled && <Button onClick={() => go('playground')}>运行调试</Button>}
                {firstView && <Button type="primary" onClick={() => go(observation ?? initial)}>日志与观测</Button>}
              </Space>
            </section>
          </main>
        ) : ready && page === 'playground' && !connection.health.workbenchEnabled &&
          <main className="frame workspace">
            <Alert showIcon type="info" title="运行调试未开启"
              description={connection.health.profile === 'prod' ? undefined : '如需调试，可设置 AGENT_WORKBENCH_ENABLED=true 并重启后端。'} />
          </main>}
      {/* 页面切换只改变可见性，不中断运行或丢失草稿，也不会自动提交。 */}
      {loaded && <div hidden={page !== 'playground'}>
        {connection.entries[0] ? <Workbench connection={connection} first={connection.entries[0]} lock={lock}
          onRunning={setRunning} onTrace={(id) => go({ ...initial, id })} />
          : <main className="frame workspace"><EmptyWorkbench /></main>}
      </div>}
      {ready && observation && <TracesPanel requiresKey={connection.capabilities.traceViewer}
        overview={connection.capabilities.traceOverview} logs={connection.capabilities.logViewer}
        location={observation} go={go} hidden={!observing} profile={connection.health.profile} serviceToken={connection.token} />}
    </>
  )
}

export function App() {
  return (
    <ConfigProvider locale={zhCN} theme={theme}>
      <AntApp><Platform /></AntApp>
    </ConfigProvider>
  )
}
