import type { SynthesisConfig } from '../../../types/api';

export interface FieldLike {
    name: string;
    data_type: string;
    is_primary_key: boolean;
}

/** Drop config entries referencing columns that no longer exist, and
 * incomplete editor rows, before persisting. */
export function sanitizeSynthesisConfig(
    config: SynthesisConfig,
    fields: FieldLike[],
): SynthesisConfig | null {
    const known = new Set(fields.map(f => f.name));
    const rules = (config.ordering_rules ?? []).filter(
        r => r.lower && r.higher && r.lower !== r.higher
            && known.has(r.lower) && known.has(r.higher),
    );
    const groups = (config.composite_unique_keys ?? []).filter(
        g => g.length >= 2 && g.every(c => known.has(c)),
    );
    const disc = config.discriminator_column && known.has(config.discriminator_column)
        ? config.discriminator_column
        : null;

    if (rules.length === 0 && groups.length === 0 && !disc) return null;
    return {
        discriminator_column: disc,
        ordering_rules: rules,
        composite_unique_keys: groups,
    };
}
