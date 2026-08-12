import { useCallback, useEffect, useRef, useState } from 'react';
import { generationSpecClient, GenerationApiError } from '../lib/generationSpecClient';
import type { CompilationResult, GenerationDraft, GenerationExecutionJob, GenerationSpecification, PreviewResponse, PublishedGenerationSpec } from '../types/generation';

export type SaveState = 'idle' | 'dirty' | 'saving' | 'saved' | 'conflict' | 'error';

function asApiError(reason: unknown, fallback: string): GenerationApiError {
  return reason instanceof GenerationApiError
    ? reason
    : new GenerationApiError(0, { code: 'CLIENT_ERROR', message: reason instanceof Error ? reason.message : fallback });
}

export function useGenerationSpecWorkspace() {
  const [draft, setDraft] = useState<GenerationDraft | null>(null);
  const [working, setWorking] = useState<GenerationSpecification | null>(null);
  const [saveState, setSaveState] = useState<SaveState>('idle');
  const [compilation, setCompilation] = useState<CompilationResult | null>(null);
  const [published, setPublished] = useState<PublishedGenerationSpec | null>(null);
  const [preview, setPreview] = useState<PreviewResponse | null>(null);
  const [error, setError] = useState<GenerationApiError | null>(null);
  const [execution, setExecution] = useState<GenerationExecutionJob | null>(null);
  const generation = useRef(0);

  const open = useCallback((value: GenerationDraft) => {
    const marker = ++generation.current;
    setDraft(value);
    setWorking(structuredClone(value.specification));
    setSaveState('idle');
    setCompilation(null);
    setPublished(null);
    setPreview(null);
    setError(null);
    setExecution(null);
    if (value.last_published_version !== null) {
      generationSpecClient.version(value.spec_id, value.last_published_version)
        .then((publishedVersion) => {
          if (marker === generation.current) setPublished(publishedVersion);
        })
        .catch((reason: unknown) => {
          if (marker === generation.current) setError(asApiError(reason, 'Published version failed to load.'));
        });
    }
  }, []);

  const create = useCallback(async (specification: GenerationSpecification) => {
    const value = await generationSpecClient.create(specification);
    open(value);
    return value;
  }, [open]);

  const update = useCallback((mutate: (value: GenerationSpecification) => void) => {
    setWorking((current) => {
      if (!current) return current;
      const next = structuredClone(current);
      mutate(next);
      return next;
    });
    setCompilation(null);
    setPreview(null);
    setSaveState('dirty');
  }, []);

  useEffect(() => {
    if (saveState !== 'dirty' || !draft || !working) return;
    const marker = ++generation.current;
    const timer = window.setTimeout(() => {
      setSaveState('saving');
      generationSpecClient.replace(draft, working)
        .then((saved) => {
          if (marker !== generation.current) return;
          setDraft(saved);
          setWorking(structuredClone(saved.specification));
          setSaveState('saved');
          setError(null);
        })
        .catch((reason: unknown) => {
          if (marker !== generation.current) return;
          const apiError = reason instanceof GenerationApiError ? reason : new GenerationApiError(0, { code: 'NETWORK_ERROR', message: 'Draft save failed.' });
          setError(apiError);
          setSaveState(apiError.status === 409 ? 'conflict' : 'error');
        });
    }, 700);
    return () => window.clearTimeout(timer);
  }, [draft, saveState, working]);

  const reloadConflict = useCallback(async () => {
    if (!draft) return;
    open(await generationSpecClient.draft(draft.spec_id));
  }, [draft, open]);

  const validate = useCallback(async () => {
    if (!draft || saveState === 'dirty' || saveState === 'saving') return null;
    try {
      const result = await generationSpecClient.validate(draft.spec_id);
      setCompilation(result.compilation);
      setError(null);
      return result.compilation;
    } catch (reason) {
      const apiError = asApiError(reason, 'Validation failed.');
      setError(apiError);
      const diagnostics = apiError.payload.details?.diagnostics;
      if (diagnostics) setCompilation({ valid: false, plan: null, diagnostics });
      return null;
    }
  }, [draft, saveState]);

  const publish = useCallback(async () => {
    if (!draft) return null;
    try {
      const result = await generationSpecClient.publish(draft);
      setPublished(result);
      setCompilation({ valid: true, diagnostics: [], plan: result.compilation });
      setError(null);
      return result;
    } catch (reason) {
      const apiError = asApiError(reason, 'Publish failed.');
      setError(apiError);
      const diagnostics = apiError.payload.details?.diagnostics;
      if (diagnostics) setCompilation({ valid: false, plan: null, diagnostics });
      return null;
    }
  }, [draft]);

  const runPreview = useCallback(async () => {
    if (!published) return null;
    try {
      const result = await generationSpecClient.preview(published);
      setPreview(result);
      setError(null);
      return result;
    } catch (reason) {
      setError(asApiError(reason, 'Preview failed.'));
      return null;
    }
  }, [published]);

  const execute = useCallback(async (datasourceId: string) => {
    if (!published) return null;
    try {
      const queued = await generationSpecClient.execute(published, datasourceId);
      const initial: GenerationExecutionJob = {
        job_id: queued.job_id, status: queued.status, progress_message: 'Queued', progress_step: null,
        quality_score: null, diagnostic_warnings: [], download_url: null, error: null,
        engine: 'profile', engine_version: null, seed: null, sink_name: null,
        spec_id: published.spec_id, spec_version: published.version,
        publication_status: 'unpublished', quality_results: [],
      };
      setExecution(initial);
      setError(null);
      return initial;
    } catch (reason) {
      setError(asApiError(reason, 'Execution failed.'));
      return null;
    }
  }, [published]);

  useEffect(() => {
    if (!execution || (execution.status !== 'pending' && execution.status !== 'running')) return;
    const timer = window.setTimeout(() => {
      generationSpecClient.job(execution.job_id)
        .then((value) => { setExecution(value); setError(null); })
        .catch((reason: unknown) => setError(asApiError(reason, 'Job status failed.')));
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [execution]);

  const cancelExecution = useCallback(async () => {
    if (!execution || (execution.status !== 'pending' && execution.status !== 'running')) return;
    try {
      await generationSpecClient.cancel(execution.job_id);
      setExecution(await generationSpecClient.job(execution.job_id));
    } catch (reason) {
      setError(asApiError(reason, 'Cancellation failed.'));
    }
  }, [execution]);

  return { draft, working, saveState, compilation, published, preview, execution, error, create, open, update, reloadConflict, validate, publish, runPreview, execute, cancelExecution };
}
