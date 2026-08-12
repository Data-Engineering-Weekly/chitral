import type { CanvasView, GenerationDiagnostic, GenerationSpecification } from '../types/generation';

export function splitColumns(value: string): string[] {
  return [...new Set(value.split(',').map((item) => item.trim()).filter(Boolean))];
}

export function diagnosticFieldId(path: string): string | null {
  const normalized = path.replace(/^body\.(specification\.)?/, '').replace(/\[(\d+)\]/g, '.$1');
  const match = normalized.match(/^(event_definitions|temporal_constraints|transitions)\.(\d+)(?:\.(.+))?$/);
  if (!match) return null;
  return `${match[1]}-${match[2]}-${(match[3] ?? 'section').replaceAll('.', '-')}`;
}

export function diagnosticsByField(diagnostics: GenerationDiagnostic[]): Map<string, GenerationDiagnostic[]> {
  const result = new Map<string, GenerationDiagnostic[]>();
  for (const diagnostic of diagnostics) {
    const id = diagnosticFieldId(diagnostic.path);
    if (!id) continue;
    result.set(id, [...(result.get(id) ?? []), diagnostic]);
  }
  return result;
}

export function datasetIdsForView(specification: GenerationSpecification | null, view: CanvasView): Set<string> | null {
  if (!specification || view === 'relational' || view === 'combined') return null;
  return new Set(specification.event_definitions.map((event) => event.dataset_id));
}

export function journeyEdges(specification: GenerationSpecification | null) {
  if (!specification) return [];
  const datasets = new Map(specification.event_definitions.map((event) => [event.id, event.dataset_id]));
  return specification.transitions.flatMap((transition) => {
    const source = datasets.get(transition.from_event_id);
    const target = datasets.get(transition.to_event_id);
    if (!source || !target) return [];
    return [{
      id: `journey:${transition.id}`,
      source,
      target,
      type: 'journey' as const,
      data: {
        transitionId: transition.id,
        probability: Number(transition.probability),
        delayType: transition.delay_distribution.distribution_type,
        fromEventId: transition.from_event_id,
        toEventId: transition.to_event_id,
      },
    }];
  });
}

export function createSpecificationFromCanvas(
  name: string,
  datasets: { id: string; name: string }[],
  relationships: { id: string; source_id: string; target_id: string }[],
): GenerationSpecification {
  return {
    schema_version: 1,
    name,
    mode: 'relational_snapshot',
    profile_ref: { id: 'canvas', version: 'current' },
    datasets: datasets.map((dataset, ordinal) => ({ dataset_id: dataset.id, table_name: dataset.name, ordinal })),
    relationship_policy: { preserve: true, cycle_strategy: 'reject' },
    relationships: relationships.map((relationship) => ({
      id: relationship.id,
      source_dataset_id: relationship.source_id,
      target_dataset_id: relationship.target_id,
    })),
    event_definitions: [],
    temporal_constraints: [],
    transitions: [],
    outputs: [{
      output_type: 'parquet',
      id: 'download',
      tables: datasets.map((dataset) => ({ dataset_id: dataset.id, table_name: dataset.name })),
    }],
    seed_policy: { explicit_seed: null },
    privacy_policy_ref: 'local-development',
  };
}
