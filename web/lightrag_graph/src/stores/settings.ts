import { create } from 'zustand'
import { persist, createJSONStorage } from 'zustand/middleware'
import { createSelectors } from '@/lib/utils'
import { defaultQueryLabel } from '@/lib/constants'

type Theme = 'dark' | 'light' | 'system'

interface SettingsState {
  theme: Theme
  setTheme: (theme: Theme) => void
  showPropertyPanel: boolean
  showNodeSearchBar: boolean
  showNodeLabel: boolean
  enableNodeDrag: boolean
  showEdgeLabel: boolean
  enableHideUnselectedEdges: boolean
  enableEdgeEvents: boolean
  graphQueryMaxDepth: number
  graphMinDegree: number
  graphLayoutMaxIterations: number
  queryLabel: string
  setQueryLabel: (label: string) => void
}

const store = create<SettingsState>()(
  persist(
    (set) => ({
      theme: 'system',
      setTheme: (theme) => set({ theme }),
      showPropertyPanel: true,
      showNodeSearchBar: true,
      showNodeLabel: true,
      enableNodeDrag: true,
      showEdgeLabel: false,
      enableHideUnselectedEdges: true,
      enableEdgeEvents: true,
      graphQueryMaxDepth: 3,
      graphMinDegree: 0,
      graphLayoutMaxIterations: 15,
      queryLabel: defaultQueryLabel,
      setQueryLabel: (queryLabel) => set({ queryLabel })
    }),
    {
      name: 'kg-lightrag-graph-v1',
      storage: createJSONStorage(() => localStorage),
      partialize: ({ queryLabel, ...preferences }) => preferences
    }
  )
)

const useSettingsStore = createSelectors(store)
export { useSettingsStore, type Theme }
