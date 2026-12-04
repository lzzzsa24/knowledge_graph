import { useCallback } from 'react'
import { RefreshCw } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import { getGraphLabels, type GraphLabel } from '@/api/lightrag'
import { AsyncSelect } from '@/components/ui/AsyncSelect'
import Button from '@/components/ui/Button'
import { controlButtonVariant } from '@/lib/constants'
import { useGraphStore } from '@/stores/graph'
import { useSettingsStore } from '@/stores/settings'

const overview: GraphLabel = { id: '*', label: '全部实体' }

function labelText(item: GraphLabel) {
  return (
    <span className="flex min-w-0 items-center gap-1">
      <span className="truncate" title={item.label}>{item.label}</span>
      {item.store === 'gao_adeia' && <span className="shrink-0 text-xs text-muted-foreground">留存</span>}
    </span>
  )
}

export default function GraphLabels() {
  const { t } = useTranslation()
  const label = useSettingsStore.use.queryLabel()
  const refresh = useGraphStore.use.refresh()
  const refreshVersion = useGraphStore.use.refreshVersion()
  const splitAt = label.indexOf(':')
  const current = label === '*' ? overview : {
    id: label, label: label.slice(splitAt + 1), store: label.slice(0, splitAt)
  }
  const options = useCallback(async (query: string, signal: AbortSignal) => {
    const results = await getGraphLabels(query, signal)
    return query.trim() ? results : [overview, ...results]
  }, [])

  return (
    <div className="flex items-center">
      <Button size="icon" variant={controlButtonVariant} onClick={refresh}
        tooltip={t('graphPanel.graphLabels.refreshTooltip')} className="mr-1">
        <RefreshCw className="h-4 w-4" />
      </Button>
      <AsyncSelect<GraphLabel>
        key={refreshVersion}
        className="ml-2"
        triggerClassName="max-h-8 max-w-50"
        searchInputClassName="max-h-8"
        triggerTooltip="按实体搜索图谱"
        fetcher={options}
        renderOption={labelText}
        getOptionValue={(item) => item.id}
        valueLabel={labelText(current)}
        notFound={<div className="py-6 text-center text-sm">未找到匹配实体</div>}
        label="图谱实体"
        placeholder="搜索实体…"
        value={label}
        onChange={(id) => useSettingsStore.getState().setQueryLabel(id === label ? '*' : id)}
        clearable={false}
      />
    </div>
  )
}
