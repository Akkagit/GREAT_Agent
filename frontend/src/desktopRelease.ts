import release from '../desktop-release.json' with { type: 'json' }

const github = 'https://github.com/Akkagit/GREAT-Assistant-Releases'
const tag = 'v' + release.version
const filename = 'GREAT-Assistant-Setup-' + release.version + '-x64.exe'

export const desktop = {
  github,
  store: 'https://apps.microsoft.com/detail/9P05MHML6STH',
  filename,
  label: tag + (release.prerelease ? ' 预发布版' : ' 正式版'),
  size: (release.bytes / 1024 ** 2).toFixed(2) + ' MiB',
  notes: github + '/releases/tag/' + tag,
  mirror: github + '/releases/download/' + tag + '/' + filename,
  download: '/downloads/' + filename,
  checksum: '/downloads/SHA256SUMS.txt',
  sha256: release.sha256,
}
