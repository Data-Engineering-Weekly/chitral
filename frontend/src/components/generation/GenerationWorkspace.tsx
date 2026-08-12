import { useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, BarChart3, CheckCircle2, ChevronDown, Clock3, Download, GitBranch, Loader2, Play, Plus, RefreshCw, Route, Save, Send, Sparkles, StopCircle, X, XCircle } from 'lucide-react';
import { useGenerationSpecWorkspace } from '../../hooks/useGenerationSpecWorkspace';
import { useDataSources } from '../../hooks/useDataSources';
import { createSpecificationFromCanvas, diagnosticsByField, splitColumns } from '../../lib/generationSpec';
import { generationSpecClient } from '../../lib/generationSpecClient';
import { API_ROOT } from '../../types/api';
import type { CanvasView, EventDefinition, GenerationCapabilities, GenerationDiagnostic, GenerationSpecification, TemporalConstraint, Transition } from '../../types/generation';

interface CanvasDataset {
  id: string;
  name: string;
  fields: { name: string; dataType: string; primaryKey: boolean }[];
}

interface CanvasRelationship {
  id: string;
  source_id: string;
  target_id: string;
}

interface Props {
  isOpen: boolean;
  onClose: () => void;
  capabilities: GenerationCapabilities;
  datasets: CanvasDataset[];
  relationships: CanvasRelationship[];
  canvasView: CanvasView;
  onCanvasViewChange: (view: CanvasView) => void;
  onSpecificationChange: (specification: GenerationSpecification | null) => void;
}

const fieldClass = 'w-full rounded-md border border-white/10 bg-zinc-950 px-2.5 py-2 text-xs text-zinc-100 focus:border-purple-400 focus:outline-none focus:ring-2 focus:ring-purple-400/30';
const labelClass = 'space-y-1 text-[11px] font-medium text-zinc-400';

function safeId(prefix: string): string {
  return `${prefix}-${crypto.randomUUID().slice(0, 8)}`;
}

function FieldError({ diagnostics }: { diagnostics?: GenerationDiagnostic[] }) {
  if (!diagnostics?.length) return null;
  return <p role="alert" className="mt-1 text-[11px] text-red-300">{diagnostics.map((item) => item.message).join(' ')}</p>;
}

function EventEditor({ event, index, datasets, errors, update, remove }: {
  event: EventDefinition;
  index: number;
  datasets: CanvasDataset[];
  errors: Map<string, GenerationDiagnostic[]>;
  update: (mutate: (event: EventDefinition) => void) => void;
  remove: () => void;
}) {
  const dataset = datasets.find((item) => item.id === event.dataset_id);
  const fields = dataset?.fields ?? [];
  const entities = datasets.filter((item) => item.fields.some((field) => field.primaryKey));
  const id = (field: string) => `event_definitions-${index}-${field}`;
  return (
    <fieldset className="rounded-lg border border-purple-400/20 bg-purple-500/[0.04] p-3">
      <legend className="flex w-full items-center justify-between px-1 text-xs font-semibold text-purple-200">
        <span className="flex items-center gap-1.5"><Sparkles size={12} /> Event {index + 1}</span>
        <button type="button" onClick={remove} aria-label={`Remove event ${event.name}`} className="text-zinc-500 hover:text-red-300"><X size={14} /></button>
      </legend>
      <div className="mt-2 grid grid-cols-2 gap-2">
        <label className={labelClass}>Stable ID<input id={id('id')} className={fieldClass} value={event.id} onChange={(e) => update((value) => { value.id = e.target.value; })} /><FieldError diagnostics={errors.get(id('id'))} /></label>
        <label className={labelClass}>Display name<input id={id('name')} className={fieldClass} value={event.name} onChange={(e) => update((value) => { value.name = e.target.value; })} /></label>
        <label className={labelClass}>Event dataset<select id={id('dataset_id')} className={fieldClass} value={event.dataset_id} onChange={(e) => update((value) => { value.dataset_id = e.target.value; })}>{datasets.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select><FieldError diagnostics={errors.get(id('dataset_id'))} /></label>
        <label className={labelClass}>Representation<select id={id('representation')} className={fieldClass} value={event.representation} onChange={(e) => update((value) => { value.representation = e.target.value as EventDefinition['representation']; value.discriminator = value.representation === 'discriminator' ? { column: fields[0]?.name ?? '', value: value.id } : null; })}><option value="table">Table per event</option><option value="discriminator">Discriminator table</option></select></label>
        <label className={labelClass}>Timestamp column<select id={id('timestamp_column')} className={fieldClass} value={event.timestamp_column} onChange={(e) => update((value) => { value.timestamp_column = e.target.value; })}><option value="">Select timestamp</option>{fields.map((field) => <option key={field.name} value={field.name}>{field.name} · {field.dataType}</option>)}</select><FieldError diagnostics={errors.get(id('timestamp_column'))} /></label>
        <label className={labelClass}>Actor entity<select id={id('actor-entity_dataset_id')} className={fieldClass} value={event.actor.entity_dataset_id} onChange={(e) => update((value) => { value.actor.entity_dataset_id = e.target.value; })}>{entities.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
        <label className={labelClass}>Entity key columns<input id={id('actor-entity_key_columns')} className={fieldClass} value={event.actor.entity_key_columns.join(', ')} onChange={(e) => update((value) => { value.actor.entity_key_columns = splitColumns(e.target.value); })} /></label>
        <label className={labelClass}>Event key columns<input id={id('actor-event_key_columns')} className={fieldClass} value={event.actor.event_key_columns.join(', ')} onChange={(e) => update((value) => { value.actor.event_key_columns = splitColumns(e.target.value); })} /></label>
        <label className={`${labelClass} col-span-2`}>Correlation columns<input id={id('correlation_columns')} className={fieldClass} value={event.correlation_columns.join(', ')} onChange={(e) => update((value) => { value.correlation_columns = splitColumns(e.target.value); })} placeholder="session_id, campaign_id" /></label>
        {event.representation === 'discriminator' && <>
          <label className={labelClass}>Discriminator column<select id={id('discriminator-column')} className={fieldClass} value={event.discriminator?.column ?? ''} onChange={(e) => update((value) => { value.discriminator = { column: e.target.value, value: value.discriminator?.value ?? value.id }; })}>{fields.map((field) => <option key={field.name} value={field.name}>{field.name}</option>)}</select></label>
          <label className={labelClass}>Discriminator value<input id={id('discriminator-value')} className={fieldClass} value={String(event.discriminator?.value ?? '')} onChange={(e) => update((value) => { value.discriminator = { column: value.discriminator?.column ?? '', value: e.target.value }; })} /></label>
        </>}
        <label className={labelClass}>Minimum occurrences<input id={id('occurrence-min_occurrences')} type="number" min={0} className={fieldClass} value={event.occurrence.min_occurrences} onChange={(e) => update((value) => { value.occurrence.min_occurrences = Number(e.target.value); })} /></label>
        <label className={labelClass}>Maximum occurrences<input id={id('occurrence-max_occurrences')} type="number" min={0} className={fieldClass} value={event.occurrence.max_occurrences} onChange={(e) => update((value) => { value.occurrence.max_occurrences = Number(e.target.value); })} /></label>
      </div>
      <p className="mt-2 text-[10px] text-zinc-500">Actor keys must follow a persisted relational path. The server compiler is authoritative.</p>
    </fieldset>
  );
}

function TransitionEditor({ transition, index, events, errors, update, remove }: {
  transition: Transition; index: number; events: EventDefinition[]; errors: Map<string, GenerationDiagnostic[]>;
  update: (mutate: (value: Transition) => void) => void; remove: () => void;
}) {
  const id = (field: string) => `transitions-${index}-${field}`;
  const delay = transition.delay_distribution;
  return <fieldset className="rounded-lg border border-fuchsia-400/20 bg-zinc-900/60 p-3">
    <legend className="flex w-full items-center justify-between px-1 text-xs font-semibold text-fuchsia-200"><span className="flex items-center gap-1.5"><Route size={12} /> Transition {index + 1}</span><button type="button" onClick={remove} aria-label={`Remove transition ${transition.id}`}><X size={14} /></button></legend>
    <div className="mt-2 grid grid-cols-2 gap-2">
      <label className={labelClass}>Stable ID<input id={id('id')} className={fieldClass} value={transition.id} onChange={(e) => update((value) => { value.id = e.target.value; })} /></label>
      <label className={labelClass}>Probability<input id={id('probability')} type="number" min="0" max="1" step="0.01" className={fieldClass} value={transition.probability} aria-describedby={`${id('probability')}-help`} onChange={(e) => update((value) => { value.probability = e.target.value; })} /><span id={`${id('probability')}-help`} className="text-[10px] text-zinc-500">0–1 probability per eligible predecessor.</span><FieldError diagnostics={errors.get(id('probability'))} /></label>
      <label className={labelClass}>From event<select id={id('from_event_id')} className={fieldClass} value={transition.from_event_id} onChange={(e) => update((value) => { value.from_event_id = e.target.value; })}>{events.map((event) => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label>
      <label className={labelClass}>To event<select id={id('to_event_id')} className={fieldClass} value={transition.to_event_id} onChange={(e) => update((value) => { value.to_event_id = e.target.value; })}>{events.map((event) => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label>
      <label className={labelClass}>Selection<select id={id('selection')} className={fieldClass} value={transition.selection} onChange={(e) => update((value) => { value.selection = e.target.value as Transition['selection']; value.group_id = value.selection === 'exclusive' ? value.group_id ?? 'outcome' : null; })}><option value="independent">Independent</option><option value="exclusive">Exclusive group</option></select></label>
      {transition.selection === 'exclusive' && <label className={labelClass}>Group ID<input id={id('group_id')} className={fieldClass} value={transition.group_id ?? ''} onChange={(e) => update((value) => { value.group_id = e.target.value; })} /></label>}
      <label className={labelClass}>Delay model<select id={id('delay_distribution-distribution_type')} className={fieldClass} value={delay.distribution_type} aria-describedby={`${id('delay_distribution-distribution_type')}-help`} onChange={(e) => update((value) => { const kind = e.target.value; value.delay_distribution = kind === 'constant' ? { distribution_type: 'constant', value_ms: 0 } : kind === 'uniform' ? { distribution_type: 'uniform', min_ms: 0, max_ms: 86400000 } : kind === 'bounded_lognormal' ? { distribution_type: 'bounded_lognormal', mu: 1, sigma: 1, min_ms: 0, max_ms: 86400000 } : { distribution_type: 'empirical_quantiles', min_ms: 0, max_ms: 86400000, quantiles: [{ quantile: '0', delay_ms: 0 }, { quantile: '1', delay_ms: 86400000 }] }; })}><option value="constant">Constant</option><option value="uniform">Uniform</option><option value="bounded_lognormal">Bounded lognormal</option><option value="empirical_quantiles">Empirical quantiles</option></select><span id={`${id('delay_distribution-distribution_type')}-help`} className="text-[10px] text-zinc-500">Delay from predecessor timestamp.</span></label>
      {delay.distribution_type === 'constant' && <label className={labelClass}>Delay milliseconds<input type="number" min={0} className={fieldClass} value={delay.value_ms} onChange={(e) => update((value) => { if (value.delay_distribution.distribution_type === 'constant') value.delay_distribution.value_ms = Number(e.target.value); })} /></label>}
      {'min_ms' in delay && <><label className={labelClass}>Minimum delay (ms)<input type="number" min={0} className={fieldClass} value={delay.min_ms} onChange={(e) => update((value) => { if ('min_ms' in value.delay_distribution) value.delay_distribution.min_ms = Number(e.target.value); })} /></label><label className={labelClass}>Maximum delay (ms)<input type="number" min={0} className={fieldClass} value={delay.max_ms} onChange={(e) => update((value) => { if ('max_ms' in value.delay_distribution) value.delay_distribution.max_ms = Number(e.target.value); })} /></label></>}
      {delay.distribution_type === 'bounded_lognormal' && <><label className={labelClass}>Lognormal μ<input type="number" step="0.1" className={fieldClass} value={delay.mu} onChange={(e) => update((value) => { if (value.delay_distribution.distribution_type === 'bounded_lognormal') value.delay_distribution.mu = Number(e.target.value); })} /></label><label className={labelClass}>Lognormal σ<input type="number" min="0.01" step="0.1" className={fieldClass} value={delay.sigma} onChange={(e) => update((value) => { if (value.delay_distribution.distribution_type === 'bounded_lognormal') value.delay_distribution.sigma = Number(e.target.value); })} /></label></>}
      <label className={labelClass}>Actor correlation<select className={fieldClass} value={transition.correlation_policy.actor} onChange={(e) => update((value) => { value.correlation_policy.actor = e.target.value as Transition['correlation_policy']['actor']; })}><option value="inherit">Inherit</option><option value="regenerate">Regenerate</option><option value="prohibit">Prohibit</option></select></label>
      <label className={labelClass}>Correlation columns<input className={fieldClass} value={transition.correlation_policy.columns.map((item) => item.column).join(', ')} onChange={(e) => update((value) => { value.correlation_policy.columns = splitColumns(e.target.value).map((column) => ({ column, action: 'inherit' })); })} /></label>
    </div>
  </fieldset>;
}

export function GenerationWorkspace({ isOpen, onClose, capabilities, datasets, relationships, canvasView, onCanvasViewChange, onSpecificationChange }: Props) {
  const workspace = useGenerationSpecWorkspace();
  const [name, setName] = useState('Customer journey');
  const [drafts, setDrafts] = useState<{ spec_id: string; name: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const [selectedSourceId, setSelectedSourceId] = useState('');
  const errorSummary = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  const dataSources = useDataSources(isOpen && Boolean(workspace.published));
  const diagnostics = useMemo(
    () => workspace.compilation?.diagnostics ?? workspace.error?.payload?.details?.diagnostics ?? [],
    [workspace.compilation?.diagnostics, workspace.error?.payload?.details?.diagnostics],
  );
  const errors = useMemo(() => diagnosticsByField(diagnostics), [diagnostics]);

  useEffect(() => { onSpecificationChange(workspace.working); }, [onSpecificationChange, workspace.working]);
  useEffect(() => {
    if (!isOpen || !capabilities.generation.generation_specs) return;
    generationSpecClient.list().then((value) => setDrafts(value.items)).catch(() => setDrafts([]));
  }, [capabilities.generation.generation_specs, isOpen]);
  useEffect(() => { if (diagnostics.length) errorSummary.current?.focus(); }, [diagnostics.length]);
  useEffect(() => { onCloseRef.current = onClose; }, [onClose]);
  useEffect(() => {
    if (!isOpen) return;
    restoreFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const focusTimer = window.setTimeout(() => closeButton.current?.focus(), 0);
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onCloseRef.current(); return; }
      if (event.key !== 'Tab' || !panel.current) return;
      const focusable = [...panel.current.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), select:not([disabled]), summary, [tabindex]:not([tabindex="-1"])')];
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    };
    document.addEventListener('keydown', onKeyDown);
    return () => {
      window.clearTimeout(focusTimer);
      document.removeEventListener('keydown', onKeyDown);
      restoreFocus.current?.focus();
    };
  }, [isOpen]);

  if (!isOpen) return null;
  const specification = workspace.working;
  const canJourney = capabilities.generation.journey_generation;

  const create = async () => {
    if (!datasets.length) return;
    setBusy(true);
    try { await workspace.create(createSpecificationFromCanvas(name, datasets, relationships)); }
    finally { setBusy(false); }
  };
  const addEvent = () => workspace.update((spec) => {
    const eventDataset = datasets.find((item) => item.fields.some((field) => /DATE|TIME/i.test(field.dataType))) ?? datasets[0];
    const actorDataset = datasets.find((item) => item.fields.some((field) => field.primaryKey)) ?? datasets[0];
    const actorKey = actorDataset.fields.find((field) => field.primaryKey)?.name ?? actorDataset.fields[0]?.name ?? '';
    const eventKey = eventDataset.fields.find((field) => field.name === actorKey)?.name ?? eventDataset.fields[0]?.name ?? '';
    const timestamp = eventDataset.fields.find((field) => /DATE|TIME/i.test(field.dataType))?.name ?? '';
    spec.event_definitions.push({ id: safeId('event'), dataset_id: eventDataset.id, name: 'New event', representation: 'table', timestamp_column: timestamp, actor: { entity_dataset_id: actorDataset.id, entity_key_columns: [actorKey], event_key_columns: [eventKey] }, correlation_columns: [], discriminator: null, occurrence: { min_occurrences: 0, max_occurrences: 1 } });
    spec.mode = spec.transitions.length ? 'journey_scenario' : 'temporal_dataset';
  });
  const addTransition = () => workspace.update((spec) => {
    if (spec.event_definitions.length < 2) return;
    spec.transitions.push({ id: safeId('transition'), from_event_id: spec.event_definitions[0].id, to_event_id: spec.event_definitions[1].id, probability: '0.5', selection: 'independent', group_id: null, delay_distribution: { distribution_type: 'uniform', min_ms: 0, max_ms: 86400000 }, correlation_policy: { actor: 'inherit', columns: [] } });
    spec.mode = 'journey_scenario';
  });
  const addTemporal = () => workspace.update((spec) => {
    if (spec.event_definitions.length < 2) return;
    spec.temporal_constraints.push({ id: safeId('time'), rule_type: 'within', anchor: { kind: 'event', event_id: spec.event_definitions[0].id }, target: { kind: 'event', event_id: spec.event_definitions[1].id }, null_behavior: 'reject', min_delay_ms: 0, max_delay_ms: 86400000 });
  });
  const validateExact = async () => {
    setBusy(true);
    try { await workspace.validate(); }
    finally { setBusy(false); }
  };
  const publishExact = async () => {
    setBusy(true);
    try { await workspace.publish(); }
    finally { setBusy(false); }
  };

  return <aside ref={panel} role="dialog" aria-modal="true" aria-labelledby="generation-workspace-title" className="absolute inset-y-0 right-0 z-40 flex w-[min(720px,96vw)] flex-col border-l border-white/10 bg-zinc-950/95 shadow-2xl backdrop-blur-xl">
    <header className="flex items-center justify-between border-b border-white/10 px-5 py-4"><div><h2 id="generation-workspace-title" className="font-semibold text-zinc-100">Journey specification</h2><p className="text-xs text-zinc-500">Optional temporal and customer-journey overlay</p></div><button ref={closeButton} onClick={onClose} aria-label="Close journey specification"><X /></button></header>
    {!capabilities.generation.generation_specs ? <div className="m-5 rounded-lg border border-amber-400/30 bg-amber-400/10 p-4 text-sm text-amber-100">Generation specifications are disabled by this server.</div> : !specification ? <div className="space-y-5 p-5"><div className="rounded-lg border border-white/10 p-4"><h3 className="font-medium">Create from this canvas</h3><p className="mt-1 text-xs text-zinc-500">Relational datasets and edges are copied into an independently versioned specification.</p><label className={`${labelClass} mt-4 block`}>Specification name<input className={fieldClass} value={name} onChange={(e) => setName(e.target.value)} /></label><button disabled={busy || !datasets.length} onClick={create} className="mt-3 flex items-center gap-2 rounded-md bg-purple-500 px-3 py-2 text-sm font-medium disabled:opacity-40">{busy ? <Loader2 className="animate-spin" size={15} /> : <Plus size={15} />} Create draft</button></div>{drafts.length > 0 && <div><h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-zinc-500">Existing drafts</h3>{drafts.map((item) => <button key={item.spec_id} onClick={async () => workspace.open(await generationSpecClient.draft(item.spec_id))} className="mb-2 block w-full rounded-md border border-white/10 px-3 py-2 text-left text-sm hover:border-purple-400/40">{item.name}</button>)}</div>}</div> : <>
      <div className="flex items-center justify-between border-b border-white/10 px-5 py-2 text-xs"><div className="flex items-center gap-2" role="status" aria-live="polite"><Save size={13} /> {workspace.saveState === 'saving' ? 'Saving…' : workspace.saveState === 'saved' ? 'Saved' : workspace.saveState === 'conflict' ? 'Conflict requires action' : workspace.saveState === 'dirty' ? 'Unsaved changes' : `Revision ${workspace.draft?.draft_revision}`}</div><div className="flex rounded-md border border-white/10 p-0.5" aria-label="Canvas view">{(['relational', 'journey', 'combined'] as CanvasView[]).map((view) => <button key={view} onClick={() => onCanvasViewChange(view)} aria-pressed={canvasView === view} className={`rounded px-2 py-1 capitalize ${canvasView === view ? 'bg-purple-500 text-white' : 'text-zinc-400'}`}>{view}</button>)}</div></div>
      {workspace.saveState === 'conflict' && <div role="alert" className="m-4 rounded-lg border border-amber-400/40 bg-amber-500/10 p-3 text-xs text-amber-100"><p className="font-semibold">This draft changed on the server. Your edits were not overwritten.</p><div className="mt-2 flex gap-2"><button onClick={workspace.reloadConflict} className="rounded bg-amber-400 px-2 py-1 text-zinc-950"><RefreshCw size={12} className="mr-1 inline" />Reload server draft</button><button onClick={() => workspace.create({ ...structuredClone(specification), name: `${specification.name} conflict copy` })} className="rounded border border-amber-400 px-2 py-1">Keep edits as new draft</button></div></div>}
      <div className="flex-1 space-y-5 overflow-y-auto p-5">
        <section className="grid grid-cols-2 gap-3 rounded-lg border border-white/10 p-3"><label className={labelClass}>Name<input className={fieldClass} value={specification.name} onChange={(e) => workspace.update((spec) => { spec.name = e.target.value; })} /></label><label className={labelClass}>Mode<select className={fieldClass} value={specification.mode} onChange={(e) => workspace.update((spec) => { spec.mode = e.target.value as GenerationSpecification['mode']; if (spec.mode === 'relational_snapshot') { spec.event_definitions = []; spec.temporal_constraints = []; spec.transitions = []; } else if (spec.mode === 'temporal_dataset') spec.transitions = []; })}><option value="relational_snapshot">Relational snapshot</option><option value="temporal_dataset">Temporal dataset</option>{canJourney && <option value="journey_scenario">Journey scenario</option>}</select></label></section>
        {specification.mode !== 'relational_snapshot' && <section className="space-y-3"><div className="flex items-center justify-between"><h3 className="flex items-center gap-2 text-sm font-semibold"><Sparkles size={15} /> Events</h3><button onClick={addEvent} className="rounded border border-purple-400/30 px-2 py-1 text-xs text-purple-200"><Plus size={12} className="mr-1 inline" />Add event</button></div>{specification.event_definitions.map((event, index) => <EventEditor key={`${index}-${event.id}`} event={event} index={index} datasets={datasets} errors={errors} update={(mutate) => workspace.update((spec) => mutate(spec.event_definitions[index]))} remove={() => workspace.update((spec) => { spec.event_definitions.splice(index, 1); })} />)}</section>}
        {specification.event_definitions.length >= 2 && <section className="space-y-3"><div className="flex items-center justify-between"><h3 className="flex items-center gap-2 text-sm font-semibold"><Clock3 size={15} /> Temporal rules</h3><button onClick={addTemporal} className="rounded border border-blue-400/30 px-2 py-1 text-xs text-blue-200"><Plus size={12} className="mr-1 inline" />Add rule</button></div>{specification.temporal_constraints.map((rule, index) => <TemporalEditor key={`${index}-${rule.id}`} rule={rule} events={specification.event_definitions} update={(mutate) => workspace.update((spec) => mutate(spec.temporal_constraints[index]))} remove={() => workspace.update((spec) => { spec.temporal_constraints.splice(index, 1); })} />)}</section>}
        {specification.mode === 'journey_scenario' && <section className="space-y-3"><div className="flex items-center justify-between"><h3 className="flex items-center gap-2 text-sm font-semibold"><GitBranch size={15} /> Transitions</h3><button disabled={specification.event_definitions.length < 2} onClick={addTransition} className="rounded border border-fuchsia-400/30 px-2 py-1 text-xs text-fuchsia-200 disabled:opacity-40"><Plus size={12} className="mr-1 inline" />Add transition</button></div>{specification.transitions.map((transition, index) => <TransitionEditor key={`${index}-${transition.id}`} transition={transition} index={index} events={specification.event_definitions} errors={errors} update={(mutate) => workspace.update((spec) => mutate(spec.transitions[index]))} remove={() => workspace.update((spec) => { spec.transitions.splice(index, 1); })} />)}</section>}
        {diagnostics.length > 0 && <div ref={errorSummary} tabIndex={-1} role="alert" aria-label="Validation errors" className="rounded-lg border border-red-400/30 bg-red-500/10 p-3 focus:ring-2 focus:ring-red-400"><h3 className="flex items-center gap-2 text-sm font-semibold text-red-200"><AlertTriangle size={15} /> Validation diagnostics</h3><ul className="mt-2 space-y-1 text-xs text-red-100">{diagnostics.map((item, index) => <li key={`${item.code}-${index}`}><button className="text-left underline decoration-red-400/40" onClick={() => { const field = errors.size ? [...errors.entries()].find(([, values]) => values.includes(item))?.[0] : null; if (field) document.getElementById(field)?.focus(); }}>{item.message} <span className="text-red-300/60">{item.path}</span></button></li>)}</ul></div>}
        {workspace.error && diagnostics.length === 0 && <div role="alert" className="rounded-lg border border-red-400/30 bg-red-500/10 p-3 text-xs text-red-200">{workspace.error.payload?.message ?? workspace.error.message}</div>}
        {workspace.published && <PreviewSection preview={workspace.preview} canPreview={capabilities.generation.generation_preview} run={workspace.runPreview} />}
        {workspace.published && <ExecutionSection sources={dataSources.sources.filter((item) => item.role === 'source')} sourceId={selectedSourceId} setSourceId={setSelectedSourceId} execution={workspace.execution} execute={() => workspace.execute(selectedSourceId)} cancel={workspace.cancelExecution} />}
      </div>
      <footer className="flex items-center justify-between border-t border-white/10 p-4"><div className="text-xs text-zinc-500">{workspace.compilation?.valid ? <span className="text-emerald-300"><CheckCircle2 size={13} className="mr-1 inline" />Server validated</span> : 'Validate before publishing'}</div><div className="flex gap-2"><button disabled={busy || workspace.saveState === 'dirty' || workspace.saveState === 'saving' || workspace.saveState === 'conflict'} onClick={validateExact} className="rounded-md border border-white/15 px-3 py-2 text-xs disabled:opacity-40">Validate</button><button disabled={busy || workspace.saveState === 'dirty' || workspace.saveState === 'saving' || workspace.saveState === 'conflict'} onClick={publishExact} className="flex items-center gap-1 rounded-md bg-purple-500 px-3 py-2 text-xs font-semibold disabled:opacity-40"><Send size={13} />Publish exact revision</button></div></footer>
    </>}
  </aside>;
}

function ExecutionSection({ sources, sourceId, setSourceId, execution, execute, cancel }: {
  sources: { id: string; name: string; connector_type: string }[];
  sourceId: string;
  setSourceId: (value: string) => void;
  execution: ReturnType<typeof useGenerationSpecWorkspace>['execution'];
  execute: () => Promise<unknown>;
  cancel: () => Promise<void>;
}) {
  const active = execution?.status === 'pending' || execution?.status === 'running';
  return <section aria-labelledby="execution-title" className="rounded-lg border border-purple-400/20 p-3">
    <h3 id="execution-title" className="flex items-center gap-2 text-sm font-semibold"><Play size={14} /> Execute published version</h3>
    {!execution ? <div className="mt-3 flex gap-2"><label className={`${labelClass} flex-1`}>Saved source<select aria-label="Execution source" className={fieldClass} value={sourceId} onChange={(event) => setSourceId(event.target.value)}><option value="">Select source</option>{sources.map((source) => <option key={source.id} value={source.id}>{source.name} · {source.connector_type}</option>)}</select></label><button disabled={!sourceId} onClick={execute} className="mt-5 rounded-md bg-purple-500 px-3 py-2 text-xs font-semibold disabled:opacity-40">Start job</button></div> : <div className="mt-3 space-y-2" aria-live="polite">
      <div className="flex items-center justify-between rounded bg-zinc-900 p-2 text-xs"><span className="flex items-center gap-2">{active ? <Loader2 size={13} className="animate-spin" /> : execution.status === 'done' ? <CheckCircle2 size={13} className="text-emerald-400" /> : <XCircle size={13} className="text-red-400" />}<strong className="capitalize">{execution.status}</strong> · {execution.progress_message || 'Waiting for worker'}</span>{active && <button onClick={cancel} className="flex items-center gap-1 rounded border border-red-400/40 px-2 py-1 text-red-200"><StopCircle size={12} />Cancel</button>}</div>
      <p className="text-[11px] text-zinc-500">Stage: {execution.progress_step ?? 'queued'} · Publication: {execution.publication_status}</p>
      {execution.quality_score !== null && <p className="text-xs text-emerald-200">Profile quality: {execution.quality_score.toFixed(1)}% · {execution.quality_results.length} journey/temporal results</p>}
      {execution.error && <p role="alert" className="text-xs text-red-300">{execution.error}</p>}
      {execution.diagnostic_warnings.map((warning, index) => <p key={index} className="text-xs text-amber-200">{warning}</p>)}
      {execution.status === 'done' && execution.download_url && <a href={`${API_ROOT}${execution.download_url}`} className="inline-flex items-center gap-1 rounded bg-emerald-500 px-2 py-1 text-xs font-semibold text-zinc-950"><Download size={12} />Download accepted output</a>}
    </div>}
  </section>;
}

function TemporalEditor({ rule, events, update, remove }: { rule: TemporalConstraint; events: EventDefinition[]; update: (mutate: (value: TemporalConstraint) => void) => void; remove: () => void }) {
  return <fieldset className="rounded-lg border border-blue-400/20 p-3"><legend className="flex w-full items-center justify-between px-1 text-xs font-semibold text-blue-200"><span>Temporal rule</span><button type="button" onClick={remove} aria-label={`Remove temporal rule ${rule.id}`}><X size={14} /></button></legend><div className="mt-2 grid grid-cols-2 gap-2"><label className={labelClass}>Rule ID<input className={fieldClass} value={rule.id} onChange={(e) => update((value) => { value.id = e.target.value; })} /></label><label className={labelClass}>Constraint<select className={fieldClass} value={rule.rule_type} onChange={(e) => update((value) => { value.rule_type = e.target.value as TemporalConstraint['rule_type']; })}><option value="within">Within</option><option value="not_before">Not before</option><option value="not_after">Not after</option><option value="same_or_after">Same or after</option></select></label><label className={labelClass}>Anchor event<select className={fieldClass} value={rule.anchor.kind === 'event' ? rule.anchor.event_id : ''} onChange={(e) => update((value) => { value.anchor = { kind: 'event', event_id: e.target.value }; })}>{events.map((event) => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label><label className={labelClass}>Target event<select className={fieldClass} value={rule.target.kind === 'event' ? rule.target.event_id : ''} onChange={(e) => update((value) => { value.target = { kind: 'event', event_id: e.target.value }; })}>{events.map((event) => <option key={event.id} value={event.id}>{event.name}</option>)}</select></label>{rule.rule_type !== 'same_or_after' && rule.rule_type !== 'not_after' && <label className={labelClass}>Minimum delay (ms)<input type="number" min={0} className={fieldClass} value={rule.min_delay_ms ?? 0} onChange={(e) => update((value) => { value.min_delay_ms = Number(e.target.value); })} /></label>}{rule.rule_type !== 'same_or_after' && rule.rule_type !== 'not_before' && <label className={labelClass}>Maximum delay (ms)<input type="number" min={0} className={fieldClass} value={rule.max_delay_ms ?? 0} onChange={(e) => update((value) => { value.max_delay_ms = Number(e.target.value); })} /></label>}<label className={labelClass}>Null behavior<select className={fieldClass} value={rule.null_behavior} onChange={(e) => update((value) => { value.null_behavior = e.target.value as TemporalConstraint['null_behavior']; })}><option value="reject">Reject</option><option value="propagate_null">Propagate null</option><option value="skip_when_anchor_null">Skip if anchor null</option></select></label></div></fieldset>;
}

function PreviewSection({ preview, canPreview, run }: { preview: ReturnType<typeof useGenerationSpecWorkspace>['preview']; canPreview: boolean; run: () => Promise<unknown> }) {
  const [open, setOpen] = useState(true);
  return <section className="rounded-lg border border-emerald-400/20 bg-emerald-500/[0.04] p-3"><div className="flex items-center justify-between"><button onClick={() => setOpen(!open)} className="flex items-center gap-2 text-sm font-semibold text-emerald-200"><ChevronDown size={14} className={open ? '' : '-rotate-90'} />Published preview</button><button disabled={!canPreview} onClick={run} className="rounded bg-emerald-500 px-2 py-1 text-xs font-medium text-zinc-950 disabled:opacity-40"><BarChart3 size={12} className="mr-1 inline" />{canPreview ? 'Generate preview' : 'Preview disabled'}</button></div>{open && preview && <div className="mt-3 space-y-3"><div className="grid grid-cols-3 gap-2 text-center text-xs"><div className="rounded bg-zinc-900 p-2"><strong className="block text-lg">{preview.projection.physical_table_count}</strong>tables</div><div className="rounded bg-zinc-900 p-2"><strong className="block text-lg">{preview.projection.estimated_journey_rows ?? '—'}</strong>journey rows</div><div className="rounded bg-zinc-900 p-2"><strong className="block text-lg">{preview.serialized_bytes}</strong>bytes</div></div>{preview.tables.map((table) => <details key={table.dataset_id} className="rounded border border-white/10 p-2"><summary className="cursor-pointer text-xs font-medium">{table.table_name} · {table.sample_rows.length} samples</summary><div className="mt-2 overflow-x-auto"><table className="w-full text-[10px]"><thead><tr>{Object.keys(table.sample_rows[0] ?? {}).map((key) => <th key={key} className="px-2 py-1 text-left text-zinc-500">{key}</th>)}</tr></thead><tbody>{table.sample_rows.slice(0, 5).map((row, index) => <tr key={index}>{Object.values(row).map((value, cell) => <td key={cell} className="max-w-36 truncate border-t border-white/5 px-2 py-1">{String(value ?? '')}</td>)}</tr>)}</tbody></table></div></details>)}{preview.timestamp_histograms.map((histogram) => <div key={`${histogram.dataset_id}-${histogram.timestamp_column}`} aria-label={`Timestamp histogram ${histogram.timestamp_column}`} className="rounded border border-white/10 p-2"><p className="text-xs">{histogram.timestamp_column}</p><div className="mt-2 flex h-16 items-end gap-1">{histogram.bins.map((bin, index) => <div key={index} title={`${bin.start_utc}: ${bin.count}`} className="min-w-2 flex-1 bg-emerald-400/70" style={{ height: `${Math.max(4, bin.count * 8)}px` }} />)}</div></div>)}<div className={`rounded p-2 text-xs ${preview.quality.report.accepted ? 'bg-emerald-500/10 text-emerald-200' : 'bg-red-500/10 text-red-200'}`}>{preview.quality.report.accepted ? 'Quality accepted' : 'Quality blocked'} · {preview.quality.report.results.length} gates</div></div>}</section>;
}
