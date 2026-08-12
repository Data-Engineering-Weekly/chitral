import type { Edge, Node } from '@xyflow/react'

export const SOURCE_FILTER_ALL = 'all' as const
export const SOURCE_FILTER_UNASSIGNED = 'unassigned' as const

export type SourceFilterValue =
  | typeof SOURCE_FILTER_ALL
  | typeof SOURCE_FILTER_UNASSIGNED
  | `source:${string}`

export interface SourceFilterOption {
  value: SourceFilterValue
  label: string
}

function textValue(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function dataSourceId(node: Node): string | null {
  const value = node.data.datasourceId
  return typeof value === 'string' && value.length > 0 ? value : null
}

function searchableText(node: Node): string {
  const columns = Array.isArray(node.data.columns)
    ? node.data.columns
        .map((column) => {
          if (typeof column !== 'object' || column === null) return ''
          const record = column as Record<string, unknown>
          return `${textValue(record.name)} ${textValue(record.type)}`
        })
        .join(' ')
    : ''

  return [
    node.id,
    node.type ?? '',
    textValue(node.data.label),
    textValue(node.data.description),
    textValue(node.data.datasourceName),
    textValue(node.data.datasourceConnectorType),
    columns,
  ]
    .join(' ')
    .toLocaleLowerCase()
}

function matchesSource(node: Node, filter: SourceFilterValue): boolean {
  if (filter === SOURCE_FILTER_ALL) return true
  const sourceId = dataSourceId(node)
  if (filter === SOURCE_FILTER_UNASSIGNED) return sourceId === null
  return sourceId === filter.slice('source:'.length)
}

export function buildSourceFilterOptions(nodes: Node[]): SourceFilterOption[] {
  const sources = new Map<string, string>()
  let hasUnassigned = false

  for (const node of nodes) {
    if (node.type !== 'dataset') continue
    const sourceId = dataSourceId(node)
    if (sourceId === null) {
      hasUnassigned = true
      continue
    }
    const sourceName = textValue(node.data.datasourceName) || sourceId
    sources.set(sourceId, sourceName)
  }

  const options: SourceFilterOption[] = [
    { value: SOURCE_FILTER_ALL, label: 'All data sources' },
    ...[...sources.entries()]
      .sort((left, right) => left[1].localeCompare(right[1]) || left[0].localeCompare(right[0]))
      .map(([id, label]) => ({ value: `source:${id}` as const, label })),
  ]
  if (hasUnassigned) {
    options.push({ value: SOURCE_FILTER_UNASSIGNED, label: 'Unassigned / manual' })
  }
  return options
}

export function applyNodeVisibility(
  nodes: Node[],
  searchQuery: string,
  sourceFilter: SourceFilterValue,
): Node[] {
  const normalizedQuery = searchQuery.trim().toLocaleLowerCase()
  return nodes.map((node) => {
    const searchMatches = !normalizedQuery || searchableText(node).includes(normalizedQuery)
    return { ...node, hidden: !(searchMatches && matchesSource(node, sourceFilter)) }
  })
}

export function applyEdgeVisibility(edges: Edge[], nodes: Node[]): Edge[] {
  const visibleNodeIds = new Set(nodes.filter((node) => !node.hidden).map((node) => node.id))
  return edges.map((edge) => ({
    ...edge,
    hidden: !(visibleNodeIds.has(edge.source) && visibleNodeIds.has(edge.target)),
  }))
}
