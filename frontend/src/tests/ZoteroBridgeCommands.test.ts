import { expect, test } from 'vitest'
import { bridgeCommands } from '../components/zoteroBridgeCommands'

const options = { filename: 'device-test.json', server: 'https://great-assistant.com', libraryType: 'users', library: '0', scope: '', roots: ['D:\\Zotero\\论文 storage'], loopback: false }
test('CMD uses double quotes, preserves spaces and doubles trailing backslashes for Python argv', () => {
  const commands = bridgeCommands('cmd', { ...options, roots: ['D:\\Zotero\\论文 storage\\'] })
  expect(commands.error).toBe('')
  expect(commands.pair).toContain('python "great-zotero-bridge.py" --config "device-test.json"')
  expect(commands.pair).toContain('--root "D:\\Zotero\\论文 storage\\\\"')
  expect(commands.pair).not.toContain("'great-zotero-bridge.py'")
  expect(commands.run).toBe('python "great-zotero-bridge.py" --config "device-test.json" run')
})
test('PowerShell keeps single quote escaping and does not expand command expressions', () => {
  const commands = bridgeCommands('powershell', { ...options, roots: ["D:\\研究者' $(unsafe)\\storage"] })
  expect(commands.error).toBe('')
  expect(commands.pair).toContain("--root 'D:\\研究者'' $(unsafe)\\storage'")
})
test('CMD refuses environment and delayed expansion characters rather than emitting a different path', () => {
  for (const root of ['D:\\%TEMP%\\storage', 'D:\\A!B\\storage', 'D:\\bad"name']) {
    const commands = bridgeCommands('cmd', { ...options, roots: [root] })
    expect(commands.error).toContain('PowerShell')
    expect(commands.pair).toBe('')
  }
})
test('selected library, collection, additional folders and local origin options remain intact', () => {
  const commands = bridgeCommands('cmd', { ...options, roots: ['D:\\one', 'E:\\two'], libraryType: 'groups', library: '42', scope: 'ABCD1234', loopback: true })
  expect(commands.pair).toContain('--library-type "groups" --library-id "42" --collection-key "ABCD1234"')
  expect(commands.pair).toContain('--root "D:\\one" --root "E:\\two" --allow-loopback-http')
})
