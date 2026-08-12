import { useEffect, useState } from 'react';
import { generationSpecClient } from '../lib/generationSpecClient';
import type { GenerationCapabilities } from '../types/generation';

const disabled: GenerationCapabilities = {
  schema_version: 1,
  generation: {
    generation_specs: false,
    temporal_generation: false,
    journey_generation: false,
    generation_preview: false,
    lakehouse_publication: false,
    execution_max_tables: 3,
    execution_max_rows: 1_000_000,
    execution_max_active_jobs: 1,
  },
};

export function useGenerationCapabilities() {
  const [capabilities, setCapabilities] = useState<GenerationCapabilities>(disabled);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    let active = true;
    generationSpecClient.capabilities()
      .then((value) => { if (active) setCapabilities(value); })
      .catch(() => { if (active) setCapabilities(disabled); })
      .finally(() => { if (active) setLoaded(true); });
    return () => { active = false; };
  }, []);

  return { capabilities, loaded };
}
