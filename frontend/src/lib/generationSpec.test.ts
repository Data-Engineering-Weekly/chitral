import { describe, expect, it } from 'vitest';
import { createSpecificationFromCanvas, datasetIdsForView, diagnosticFieldId, journeyEdges, splitColumns } from './generationSpec';

describe('generation specification UI helpers', () => {
  it('normalizes unique comma-separated columns', () => {
    expect(splitColumns(' customer_id, session_id, customer_id ')).toEqual(['customer_id', 'session_id']);
  });

  it('maps backend diagnostic paths to accessible field ids', () => {
    expect(diagnosticFieldId('event_definitions.1.timestamp_column')).toBe('event_definitions-1-timestamp_column');
    expect(diagnosticFieldId('body.specification.transitions[2].probability')).toBe('transitions-2-probability');
  });

  it('keeps relational and journey graph selectors separate', () => {
    const spec = createSpecificationFromCanvas('test', [{ id: 'customers', name: 'customers' }, { id: 'events', name: 'events' }], []);
    spec.mode = 'journey_scenario';
    spec.event_definitions = [
      { id: 'open', dataset_id: 'events', name: 'Open', representation: 'table', timestamp_column: 'at', actor: { entity_dataset_id: 'customers', entity_key_columns: ['id'], event_key_columns: ['customer_id'] }, correlation_columns: [], occurrence: { min_occurrences: 0, max_occurrences: 1 } },
      { id: 'click', dataset_id: 'events', name: 'Click', representation: 'table', timestamp_column: 'at', actor: { entity_dataset_id: 'customers', entity_key_columns: ['id'], event_key_columns: ['customer_id'] }, correlation_columns: [], occurrence: { min_occurrences: 0, max_occurrences: 1 } },
    ];
    spec.transitions = [{ id: 'open-click', from_event_id: 'open', to_event_id: 'click', probability: '0.5', selection: 'independent', delay_distribution: { distribution_type: 'constant', value_ms: 1000 }, correlation_policy: { actor: 'inherit', columns: [] } }];

    expect(datasetIdsForView(spec, 'journey')).toEqual(new Set(['events']));
    expect(datasetIdsForView(spec, 'relational')).toBeNull();
    expect(journeyEdges(spec)).toHaveLength(1);
    expect(journeyEdges(spec)[0].type).toBe('journey');
  });

  it('selects a 50-node/200-edge combined fixture within the interaction budget', () => {
    const datasets = Array.from({ length: 50 }, (_, index) => ({ id: `dataset-${index}`, name: `table_${index}` }));
    const spec = createSpecificationFromCanvas('scale-fixture', datasets, []);
    spec.mode = 'journey_scenario';
    spec.event_definitions = datasets.map((dataset, index) => ({
      id: `event-${index}`, dataset_id: dataset.id, name: `Event ${index}`,
      representation: 'table', timestamp_column: 'event_at',
      actor: { entity_dataset_id: 'dataset-0', entity_key_columns: ['id'], event_key_columns: ['id'] },
      correlation_columns: [], discriminator: null,
      occurrence: { min_occurrences: 0, max_occurrences: 1 },
    }));
    spec.transitions = Array.from({ length: 200 }, (_, index) => ({
      id: `transition-${index}`,
      from_event_id: `event-${index % 50}`,
      to_event_id: `event-${(index + 1) % 50}`,
      probability: '0.5', selection: 'independent', group_id: null,
      delay_distribution: { distribution_type: 'constant', value_ms: 1 },
      correlation_policy: { actor: 'inherit', columns: [] },
    }));
    const started = performance.now();
    const edges = journeyEdges(spec);
    const ids = datasetIdsForView(spec, 'journey');
    const elapsed = performance.now() - started;

    expect(edges).toHaveLength(200);
    expect(ids?.size).toBe(50);
    expect(elapsed).toBeLessThan(100);
  });
});
