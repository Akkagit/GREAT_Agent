import { expect, it } from 'vitest'
import chatStyles from '../components/ChatPanel.css?raw'
import knowledgeStyles from '../pages/KnowledgeWorkspace.css?raw'
import researchStyles from '../pages/ResearchWorkspace.css?raw'
import solverStyles from '../pages/SolverConfigurationWorkspace.css?raw'

it.each([
  ['.chat-panel .composer .ant-input', chatStyles],
  ['.kw-composer textarea.ant-input', knowledgeStyles],
  ['.research-composer textarea.ant-input', researchStyles],
  ['.solver-composer textarea', solverStyles],
])('%s caps growth and scrolls inside the composer', (selector, css) => {
  const rule = css.split(selector).find(part => part.trimStart().startsWith('{'))
  const declarations = rule?.split('}')[0].replace(/\s/g, '')
  // AntD autoSize sets both max-height and overflow-y inline.
  const priority = selector.includes('.ant-input') ? '!important' : ''
  expect(declarations).toContain(`max-height:clamp(110px,24vh,220px)${priority}`)
  expect(declarations).toContain(`overflow-y:auto${priority}`)
  expect(declarations).toContain('scrollbar-width:thin')
  expect(declarations).toContain('scroll-padding-block:4px')
  expect(declarations).toContain('resize:none')
  expect(declarations).not.toContain('resize:vertical')
  if (!priority) expect(declarations).toContain('field-sizing:content')
})
