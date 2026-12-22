import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { workbenchTheme } from './theme'
import './antd-workbench.css'
import { installAuthClient } from './authClient'

installAuthClient()

const localWorkbench = import.meta.env.MODE === 'workbench'
const webTheme = {
  ...workbenchTheme,
  token: { ...workbenchTheme.token, colorPrimary: '#501e62', colorText: '#211c2c', colorLink: '#602572',
    colorBorder: '#dfdbe8', borderRadius: 7, fontSize: 13 },
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <ConfigProvider locale={zhCN} theme={localWorkbench ? workbenchTheme : webTheme}>
      <App localWorkbench={localWorkbench} />
    </ConfigProvider>
  </StrictMode>,
)
