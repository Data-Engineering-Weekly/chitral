export type GenerationMode = 'relational_snapshot' | 'temporal_dataset' | 'journey_scenario';
export type CanvasView = 'relational' | 'journey' | 'combined';
export type CorrelationAction = 'inherit' | 'regenerate' | 'prohibit';
export type TransitionSelection = 'independent' | 'exclusive';

export interface GenerationCapabilities {
  schema_version: 1;
  generation: {
    generation_specs: boolean;
    temporal_generation: boolean;
    journey_generation: boolean;
    generation_preview: boolean;
    lakehouse_publication: boolean;
    execution_max_tables: number;
    execution_max_rows: number;
    execution_max_active_jobs: number;
  };
}

export interface GenerationDataset {
  dataset_id: string;
  table_name: string;
  output_rows?: number | null;
  ordinal?: number | null;
}

export interface GenerationRelationship {
  id: string;
  source_dataset_id: string;
  target_dataset_id: string;
}

export interface EventDefinition {
  id: string;
  dataset_id: string;
  name: string;
  representation: 'table' | 'discriminator';
  timestamp_column: string;
  actor: {
    entity_dataset_id: string;
    entity_key_columns: string[];
    event_key_columns: string[];
  };
  correlation_columns: string[];
  discriminator?: { column: string; value: string | number | boolean } | null;
  occurrence: { min_occurrences: number; max_occurrences: number };
}

export type TimestampReference =
  | { kind: 'event'; event_id: string }
  | { kind: 'field'; dataset_id: string; column: string };

export interface TemporalConstraint {
  id: string;
  rule_type: 'not_before' | 'not_after' | 'within' | 'same_or_after';
  anchor: TimestampReference;
  target: TimestampReference;
  null_behavior: 'reject' | 'propagate_null' | 'skip_when_anchor_null';
  min_delay_ms?: number;
  max_delay_ms?: number;
}

export type DelayDistribution =
  | { distribution_type: 'constant'; value_ms: number }
  | { distribution_type: 'uniform'; min_ms: number; max_ms: number }
  | { distribution_type: 'bounded_lognormal'; mu: number; sigma: number; min_ms: number; max_ms: number }
  | { distribution_type: 'empirical_quantiles'; min_ms: number; max_ms: number; quantiles: { quantile: string; delay_ms: number }[] };

export interface Transition {
  id: string;
  from_event_id: string;
  to_event_id: string;
  probability: string;
  selection: TransitionSelection;
  group_id?: string | null;
  delay_distribution: DelayDistribution;
  occurrence?: { min_occurrences: number; max_occurrences: number } | null;
  correlation_policy: {
    actor: CorrelationAction;
    columns: { column: string; action: CorrelationAction }[];
  };
}

export interface OutputDefinition {
  output_type: 'parquet' | 'lakehouse';
  id: string;
  destination_id?: string;
  namespace?: string;
  write_policy?: 'create' | 'append' | 'replace_snapshot';
  tables: { dataset_id: string; table_name: string; partition_columns?: string[] }[];
}

export interface GenerationSpecification {
  schema_version: 1;
  name: string;
  mode: GenerationMode;
  profile_ref: { id: string; version: string };
  datasets: GenerationDataset[];
  relationship_policy: { preserve: boolean; cycle_strategy: 'reject' | 'legacy_input_order' };
  relationships: GenerationRelationship[];
  event_definitions: EventDefinition[];
  temporal_constraints: TemporalConstraint[];
  transitions: Transition[];
  outputs: OutputDefinition[];
  seed_policy: { explicit_seed?: number | null };
  privacy_policy_ref: string;
}

export interface GenerationDiagnostic {
  code: string;
  message: string;
  path: string;
  severity?: 'error' | 'warning';
  details?: Record<string, string | number | boolean | null>;
}

export interface CompilationResult {
  valid: boolean;
  diagnostics: GenerationDiagnostic[];
  plan: null | {
    spec_hash: string;
    estimated_rows: number | null;
    graph_nodes: number;
    graph_edges: number;
    dependency_view: {
      relational_nodes: string[];
      relational_edges: { edge_id: string; source_node_id: string; target_node_id: string; edge_type: 'relational' }[];
      temporal_nodes: string[];
      temporal_edges: { edge_id: string; source_node_id: string; target_node_id: string; edge_type: 'temporal'; rule_type: string }[];
      temporal_order: string[];
    };
    events: { event_id: string; dataset_id: string }[];
    transitions: { transition_id: string; from_event_id: string; to_event_id: string; probability: number; delay: { distribution_type: string; minimum_delay_ms: number; maximum_delay_ms: number } }[];
    outputs: OutputDefinition[];
  };
}

export interface GenerationDraft {
  spec_id: string;
  name: string;
  state: string;
  draft_revision: number;
  etag: string;
  specification: GenerationSpecification;
  content_hash: string;
  last_published_version: number | null;
  updated_at: string;
}

export interface PublishedGenerationSpec {
  spec_id: string;
  version: number;
  state: 'published';
  specification: GenerationSpecification;
  compilation: NonNullable<CompilationResult['plan']>;
  content_hash: string;
  published_at: string;
}

export interface PreviewResponse {
  schema_version: 1;
  spec_id: string;
  version: number;
  execution_id: string;
  effective_seed: number;
  serialized_bytes: number;
  projection: {
    estimated_rows: number | null;
    estimated_anchor_rows: number | null;
    estimated_anchor_bytes: number | null;
    estimated_journey_rows: number | null;
    physical_table_count: number;
  };
  tables: { dataset_id: string; table_name: string; projected_rows: number | null; sample_rows: Record<string, string | number | boolean | null>[] }[];
  timestamp_histograms: { dataset_id: string; timestamp_column: string; bins: { start_utc: string; end_utc: string; count: number }[] }[];
  transitions: { transition_id: string; eligible: number; selected_predecessors: number; emitted_successors: number; selection_rate: number; delay_quantiles_ms: Record<string, number> | null }[];
  diagnostics: Record<string, string | number | boolean | null>[];
  quality: { signature: string; report: { accepted: boolean; results: { gate_id: string; safe_message: string; violation_count: number; severity: string }[] } };
}

export interface GenerationApiErrorPayload {
  code: string;
  message: string;
  path?: string;
  details?: { current_revision?: number; current_etag?: string; diagnostics?: GenerationDiagnostic[]; errors?: { path: string; message: string }[] };
}

export interface GenerationExecutionJob {
  job_id: string;
  status: 'pending' | 'running' | 'done' | 'failed' | 'cancelled';
  progress_message: string;
  progress_step: string | null;
  quality_score: number | null;
  diagnostic_warnings: string[];
  download_url: string | null;
  error: string | null;
  engine: string | null;
  engine_version: string | null;
  seed: number | null;
  sink_name: string | null;
  spec_id: string | null;
  spec_version: number | null;
  publication_status: 'unpublished' | 'accepted';
  quality_results: Record<string, string | number | boolean | null>[];
}
