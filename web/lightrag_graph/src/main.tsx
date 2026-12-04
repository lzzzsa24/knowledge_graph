import { Component, useEffect, type ReactNode } from 'react'
import { createRoot } from 'react-dom/client'
import { Toaster } from 'sonner'
import ThemeProvider from '@/components/ThemeProvider'
import GraphViewer from '@/features/GraphViewer'
import { useBackendState } from '@/stores/state'
import { useGraphStore } from '@/stores/graph'
import { useSettingsStore } from '@/stores/settings'
import './i18n'
import './index.css'

class GraphBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed
      ? <p className="p-4 text-sm" role="alert">图谱无法显示，请确认浏览器支持 WebGL 并刷新重试。</p>
      : this.props.children
  }
}

function ConnectionStatus() {
  const message = useBackendState.use.message()
  const loading = useGraphStore.use.isFetching()
  const status = message ? '读取失败' : loading ? '正在读取' : '已连接'
  return (
    <div className="pointer-events-none fixed right-4 bottom-4 flex items-center gap-2 text-xs text-muted-foreground"
      role="status">
      <span className={'h-2.5 w-2.5 rounded-full ' + (message ? 'bg-red-500' : loading ? 'bg-amber-500' : 'bg-green-500')} />
      <span>{status}</span>
    </div>
  )
}

function GraphPage() {
  const message = useBackendState.use.message()
  useEffect(() => {
    const dark = window.matchMedia('(prefers-color-scheme: dark)')
    const syncTheme = () => {
      let choice
      try { choice = localStorage.getItem('kg-theme') } catch { /* system theme */ }
      useSettingsStore.getState().setTheme(choice === 'light' || choice === 'dark'
        ? choice : dark.matches ? 'dark' : 'light')
    }
    const syncPreference = (event: StorageEvent) => {
      if (event.key === 'kg-theme' || event.key === null) syncTheme()
    }
    syncTheme()
    window.addEventListener('storage', syncPreference)
    dark.addEventListener('change', syncTheme)
    return () => {
      window.removeEventListener('storage', syncPreference)
      dark.removeEventListener('change', syncTheme)
    }
  }, [])
  return (
    <>
      <GraphViewer />
      {message && <p className="absolute left-4 top-14 rounded border bg-background p-3 text-sm text-destructive"
        role="alert">{message}</p>}
      <ConnectionStatus />
      <Toaster />
    </>
  )
}

createRoot(document.getElementById('root')!).render(
  <ThemeProvider>
    <GraphBoundary><GraphPage /></GraphBoundary>
  </ThemeProvider>
)
