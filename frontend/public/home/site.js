// Older desktop and connector links target /#connector_code=… . The code
// must stay in the fragment even when the browser needs to sign in first.
function followPairingLink() {
  const hash = new URLSearchParams(location.hash.replace(/^#\??/, ''))
  const pairs = new URLSearchParams()
  for (const key of ['connector_code', 'connector_request', 'connector_authorization', 'authorization_id']) {
    const value = hash.get(key)
    if (value && /^[A-Za-z0-9_-]{8,100}$/.test(value)) pairs.set(key, value)
  }
  if (pairs.size) location.replace('/?workspace=research#' + pairs)
}
followPairingLink()
window.addEventListener('hashchange', followPairingLink)

// Keep the embedded preview visible on a slow or failed request. Cached
// images and browsers without JavaScript can paint the picture immediately.
const satellite = document.querySelector('.satellite img')
if (!satellite.naturalWidth) {
  satellite.classList.add('pending')
  satellite.addEventListener('load', () => satellite.classList.remove('pending'), { once: true })
}

const menu = document.querySelector('.mobile-toggle')
const nav = document.querySelector('#navigation')
function showMenu(open) {
  nav.classList.toggle('opened', open)
  menu.setAttribute('aria-expanded', String(open))
}
menu.onclick = () => showMenu(!nav.classList.contains('opened'))
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) showMenu(false)
})
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && nav.classList.contains('opened')) {
    showMenu(false)
    menu.focus()
  }
})

const examples = {
  enu: ['逐历元查看定位误差', '打开 FLT 文件，查看东、北、天三个方向的误差曲线。选中任意历元，同时查看三个方向的读数。'],
  comparison: ['对比两种解算方案', '把两份 FLT 文件放到同一时间轴上，逐项对比误差曲线、均方根误差和收敛时间。'],
  cdf: ['查看收敛时间分布', '一次选取多份 FLT 文件，查看达到水平、垂直和联合判据的累计比例。未收敛的文件也计入总数。'],
}
const image = document.querySelector('.screen img')
const choices = document.querySelectorAll('[data-img]')
for (const button of choices) {
  button.onclick = () => {
    const key = button.dataset.img
    const [title, description] = examples[key]
    for (const choice of choices) choice.setAttribute('aria-pressed', String(choice === button))
    document.querySelector('.spread h2').textContent = title
    document.querySelector('.spread .intro p').textContent = description
    image.alt = '桌面版' + button.textContent.trim() + '，使用模拟测站数据'
    image.src = '/home/' + key + '.png'
  }
}
const zoom = document.querySelector('#zoom')
for (const button of document.querySelectorAll('.screen, .expand')) {
  button.onclick = () => {
    const large = zoom.querySelector('img')
    large.src = image.src
    large.alt = image.alt
    zoom.showModal()
  }
}
zoom.querySelector('button').onclick = () => zoom.close()
zoom.onclick = event => { if (event.target === zoom) zoom.close() }

// A narrow Windows browser can still use the direct link in the guide.
const phone = window.matchMedia('(max-width: 700px), (pointer: coarse) and (max-width: 1024px)')
const download = document.querySelector('[data-exe-download]')
const original = download.innerHTML
const copyIcon = '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V3H3v12h2"/></svg>'
function syncDownload() {
  download.innerHTML = phone.matches ? copyIcon + '复制 EXE 链接' : original
  download.setAttribute('aria-label', phone.matches ? '复制 EXE 链接，在 Windows 电脑上下载普通版' : '下载普通版 Windows x64 安装包')
}
phone.addEventListener('change', syncDownload)
syncDownload()
download.onclick = async event => {
  if (!phone.matches) return
  event.preventDefault()
  try {
    await navigator.clipboard.writeText(download.href)
    download.textContent = '链接已复制'
    setTimeout(syncDownload, 1800)
  } catch {
    window.prompt('复制链接，在 Windows 电脑上打开', download.href)
  }
}
