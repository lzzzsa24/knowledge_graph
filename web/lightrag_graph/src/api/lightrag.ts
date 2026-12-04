const doc = new URLSearchParams(location.search).get('doc')

export type PdfEvidence = { doc_id: string; title: string; page: number; page_end: number; href: string }
export type GraphLabel = { id: string; label: string; store?: string }
type GraphPayload = {
  nodes: { id: string; labels: string[]; properties: Record<string, string> }[]
  edges: { id: string; source: string; target: string; type?: string;
    properties: Record<string, string>; evidence: PdfEvidence[] }[]
}

async function fetchGraph<T>(params: Record<string, string>, signal?: AbortSignal): Promise<T> {
  const query = new URLSearchParams(params)
  if (doc) query.set('doc', doc)
  const response = await fetch('/api/native/graph/viewer?' + query, { signal })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : '暂时无法读取文献图谱。')
  }
  return response.json()
}

export const getGraphLabels = (query: string, signal?: AbortSignal) =>
  fetchGraph<GraphLabel[]>({ labels: 'true', q: query }, signal)

export const queryGraphs = (label: string, maxDepth: number, minDegree: number, signal?: AbortSignal) =>
  fetchGraph<GraphPayload>({
    label,
    depth: String(maxDepth),
    min_degree: String(minDegree)
  }, signal)
