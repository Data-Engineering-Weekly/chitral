import { API_BASE } from '../types/api';
import type {
  CompilationResult,
  GenerationApiErrorPayload,
  GenerationCapabilities,
  GenerationDraft,
  GenerationExecutionJob,
  GenerationSpecification,
  PreviewResponse,
  PublishedGenerationSpec,
} from '../types/generation';

export class GenerationApiError extends Error {
  readonly status: number;
  readonly payload: GenerationApiErrorPayload;

  constructor(
    status: number,
    payload: GenerationApiErrorPayload,
  ) {
    super(payload.message);
    this.status = status;
    this.payload = payload;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, init);
  const payload = await response.json().catch(() => null) as T | GenerationApiErrorPayload | null;
  if (!response.ok) {
    const raw = payload as (GenerationApiErrorPayload & { detail?: unknown }) | null;
    const normalized = raw && typeof raw === 'object' && typeof raw.message !== 'string'
      ? { code: 'REQUEST_REJECTED', message: typeof raw.detail === 'string' ? raw.detail : 'The server rejected the request.' }
      : raw;
    throw new GenerationApiError(response.status, (normalized ?? {
      code: 'NETWORK_RESPONSE_ERROR',
      message: 'The server could not complete the request.',
    }) as GenerationApiErrorPayload);
  }
  return payload as T;
}

const json = (body: unknown, headers?: HeadersInit): RequestInit => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json', ...headers },
  body: JSON.stringify(body),
});

export const generationSpecClient = {
  capabilities: () => request<GenerationCapabilities>('/capabilities'),
  create: (specification: GenerationSpecification) =>
    request<GenerationDraft>('/generation-specs', json({ specification })),
  list: () => request<{ items: { spec_id: string; name: string; draft_revision: number; last_published_version: number | null; updated_at: string }[] }>('/generation-specs'),
  draft: (specId: string) => request<GenerationDraft>(`/generation-specs/${specId}/draft`),
  version: (specId: string, version: number) => request<PublishedGenerationSpec>(`/generation-specs/${specId}/versions/${version}`),
  replace: (draft: GenerationDraft, specification: GenerationSpecification) =>
    request<GenerationDraft>(`/generation-specs/${draft.spec_id}/draft`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', 'If-Match': draft.etag },
      body: JSON.stringify({ expected_revision: draft.draft_revision, specification }),
    }),
  validate: (specId: string) =>
    request<{ spec_id: string; draft_revision: number; content_hash: string; compilation: CompilationResult }>(`/generation-specs/${specId}/validate`, json({})),
  publish: (draft: GenerationDraft) =>
    request<PublishedGenerationSpec>(`/generation-specs/${draft.spec_id}/publish`, json({ expected_revision: draft.draft_revision })),
  preview: (published: PublishedGenerationSpec, rowsPerTable = 25) =>
    request<PreviewResponse>(`/generation-specs/${published.spec_id}/versions/${published.version}/preview`, json({ rows_per_table: rowsPerTable })),
  clone: (published: PublishedGenerationSpec, name?: string) =>
    request<GenerationDraft>(`/generation-specs/${published.spec_id}/versions/${published.version}/clone`, json({ name: name ?? null })),
  execute: (published: PublishedGenerationSpec, datasourceId: string, outputId = 'download') =>
    request<{ job_id: string; status: 'pending'; message: string }>(`/generation-specs/${published.spec_id}/versions/${published.version}/execute`, json({ datasource_id: datasourceId, output_id: outputId })),
  job: (jobId: string) => request<GenerationExecutionJob>(`/synthetic/jobs/${jobId}`),
  cancel: (jobId: string) => request<{ job_id: string; status: GenerationExecutionJob['status']; cancellation_requested: boolean }>(`/synthetic/jobs/${jobId}/cancel`, json({})),
};
