import { expect } from 'vitest'
import type { StreamEvent } from '../src/api/protocol'

// 首条覆盖调试台的默认示例。通用页面填写完整 JSON，定制组件可指定关键字段。
export interface ExpectedPreview {
  expected: Record<string, unknown>
  // 仅当 to_agent_input() 改写提交的正文时，给出实际进入组件的文本。
  traceInput?: string
  visible: [string, ...string[]]
  absent?: string[]
}

export interface PreviewCase extends ExpectedPreview {
  text: string
  fields?: Record<string, unknown>
  stream?: ExpectedPreview
  steps?: string[]
}

export const previewCases = new Map<string, [PreviewCase, ...PreviewCase[]]>()

// 输入框统一换行，发送时再去掉两端 Unicode 空白。样例保留原始输入。
export function previewInput(text: string) {
  const draft = text.replace(/\r\n?/g, '\n')
  return { draft, submitted: draft.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '') }
}

export function casesFor(id: string) {
  const cases = previewCases.get(id)
  if (!cases?.length) throw new Error(`${id} 缺少页面验收样例，请更新 tests/previewCases.ts`)
  return cases
}

// 定制结果按整行匹配，保留行内空格。jsdom 和浏览器都使用同一断言。
export function expectCustomPreview(text: string, view: ExpectedPreview, label: string) {
  expect(text.trim(), label).not.toBe('')
  const lines = text.split(/\r?\n/).map((line) => line.trim())
  for (const line of view.visible) expect(lines, label).toContain(line)
  for (const line of view.absent ?? []) expect(lines, label).not.toContain(line)
}

// 通用预览中字段值嵌在 JSON 行内，禁止内容也按片段匹配。
export function expectGenericPreview(text: string, view: ExpectedPreview, label: string) {
  for (const fragment of view.visible) expect(text, label).toContain(fragment)
  for (const fragment of view.absent ?? []) expect(text, label).not.toContain(fragment)
  expect(JSON.parse(text), label).toStrictEqual(view.expected)
}

// 固定流程按完整的完成顺序验收。动态流程也要逐行核对本次运行实际可见的步骤。
export function expectWorkflowSteps(
  events: StreamEvent[], rows: string[][], steps: string[] | undefined, label: string,
) {
  if (steps) {
    const finished = events.filter(e => e.type === 'STEP_FINISHED').map(e => e.stepName)
    expect(finished, label).toEqual(steps)
  }
  const visible = events.slice(-64).filter(e => e.stepName)
  expect(rows, label).toEqual(visible.map(e => [e.type, e.stepId + ' · ' + e.stepName]))
}
