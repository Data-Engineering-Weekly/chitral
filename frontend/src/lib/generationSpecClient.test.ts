import { afterEach, describe, expect, it, vi } from 'vitest';
import { GenerationApiError, generationSpecClient } from './generationSpecClient';

describe('generationSpecClient', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('sends If-Match and the exact expected draft revision', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ spec_id: 'spec-1', draft_revision: 3, etag: '"spec-1-3"', specification: {} }),
    });
    vi.stubGlobal('fetch', fetchMock);
    const draft = { spec_id: 'spec-1', draft_revision: 2, etag: '"spec-1-2"' } as Parameters<typeof generationSpecClient.replace>[0];
    const specification = { name: 'changed' } as Parameters<typeof generationSpecClient.replace>[1];

    await generationSpecClient.replace(draft, specification);

    const init = fetchMock.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>)['If-Match']).toBe('"spec-1-2"');
    expect(JSON.parse(String(init.body))).toEqual({ expected_revision: 2, specification });
  });

  it('narrows FastAPI detail errors into the typed error contract', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({ detail: 'published metadata changed' }),
    }));

    await expect(generationSpecClient.job('job-1')).rejects.toMatchObject<GenerationApiError>({
      status: 409,
      payload: { code: 'REQUEST_REJECTED', message: 'published metadata changed' },
    });
  });

  it('uses the immutable version path for execution', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ job_id: 'job-1', status: 'pending', message: 'queued' }) });
    vi.stubGlobal('fetch', fetchMock);
    const published = { spec_id: 'spec-1', version: 7 } as Parameters<typeof generationSpecClient.execute>[0];

    await generationSpecClient.execute(published, 'source-1');

    expect(String(fetchMock.mock.calls[0][0])).toContain('/generation-specs/spec-1/versions/7/execute');
    expect(JSON.parse(String((fetchMock.mock.calls[0][1] as RequestInit).body))).toEqual({ datasource_id: 'source-1', output_id: 'download' });
  });
});
