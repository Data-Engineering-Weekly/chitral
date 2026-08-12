import { describe, expect, it } from 'vitest'
import type { Edge, Node } from '@xyflow/react'

import {
  SOURCE_FILTER_ALL,
  SOURCE_FILTER_UNASSIGNED,
  applyEdgeVisibility,
  applyNodeVisibility,
  buildSourceFilterOptions,
} from './canvasSourceFilter'

const nodes: Node[] = [
  {
    id: 'customers',
    type: 'dataset',
    position: { x: 0, y: 0 },
    data: {
      label: 'Customers',
      datasourceId: 'warehouse-a',
      datasourceName: 'Warehouse A',
      columns: [{ name: 'customer_id', type: 'UUID' }],
    },
  },
  {
    id: 'orders',
    type: 'dataset',
    position: { x: 0, y: 0 },
    data: { label: 'Orders', columns: [{ name: 'order_id', type: 'INTEGER' }] },
  },
]

it('builds stable source and unassigned options', () => {
  expect(buildSourceFilterOptions(nodes)).toEqual([
    { value: SOURCE_FILTER_ALL, label: 'All data sources' },
    { value: 'source:warehouse-a', label: 'Warehouse A' },
    { value: SOURCE_FILTER_UNASSIGNED, label: 'Unassigned / manual' },
  ])
})

describe('visibility composition', () => {
  it('composes source and column search filters', () => {
    const visible = applyNodeVisibility(nodes, 'customer_id', 'source:warehouse-a')
    expect(visible.map((node) => node.hidden)).toEqual([false, true])
  })

  it('restores all nodes when filters clear', () => {
    const hidden = applyNodeVisibility(nodes, 'customers', 'source:warehouse-a')
    const restored = applyNodeVisibility(hidden, '', SOURCE_FILTER_ALL)
    expect(restored.every((node) => !node.hidden)).toBe(true)
  })

  it('hides edges with either endpoint hidden', () => {
    const edges: Edge[] = [{ id: 'edge', source: 'customers', target: 'orders' }]
    const filteredNodes = applyNodeVisibility(nodes, '', 'source:warehouse-a')
    expect(applyEdgeVisibility(edges, filteredNodes)[0].hidden).toBe(true)
  })
})
