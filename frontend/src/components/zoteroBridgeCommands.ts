export type BridgeShell = 'cmd' | 'powershell'
interface Options { filename: string; server: string; libraryType: string; library: string; scope: string; roots: string[]; loopback: boolean }

export function bridgeCommands(shell: BridgeShell, options: Options) {
  // CMD expands %variables% even inside quotes, and an inherited /v:on expands !variables!.
  // Offer PowerShell for these folder names instead of executing a changed path.
  const values = [options.filename, options.server, options.libraryType, options.library, options.scope, ...options.roots]
  if (shell === 'cmd' && values.some(value => /[%!"]/.test(value) || [...value].some(char => char.charCodeAt(0) < 32))) {
    return { pair: '', run: '', error: '目录包含 CMD 会展开的字符，请切换为 PowerShell 后复制命令。' }
  }
  const quote = shell === 'cmd'
    ? (value: string) => '"' + value.replace(/(\\+)$/g, '$1$1') + '"'
    : (value: string) => "'" + value.replaceAll("'", "''") + "'"
  const prefix = ['python', quote('great-zotero-bridge.py'), '--config', quote(options.filename)]
  const pair = [...prefix, 'pair', '--server', quote(options.server), '--library-type', quote(options.libraryType), '--library-id', quote(options.library),
    ...(options.scope ? ['--collection-key', quote(options.scope)] : []), ...options.roots.flatMap(value => ['--root', quote(value)]), ...(options.loopback ? ['--allow-loopback-http'] : [])].join(' ')
  return { pair, run: [...prefix, 'run'].join(' '), error: '' }
}
