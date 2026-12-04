import { create } from 'zustand'
import { createSelectors } from '@/lib/utils'

const store = create<{
  message: string
  setErrorMessage: (message: string) => void
}>()((set) => ({
  message: '',
  setErrorMessage: (message) => set({ message })
}))

export const useBackendState = createSelectors(store)
