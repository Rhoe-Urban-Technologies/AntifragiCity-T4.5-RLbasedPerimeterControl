// The training settings of the perimeter configuration, in the workspace's Setup panel (left). Defaults are the
// reference experiment's. They are saved with the perimeter; training itself starts from SUMA's Run panel.
import { useState, type FormEvent } from "react";
import { Save } from "lucide-react";
import { Button, Icon, NumberField, Select, Switch, TextField } from "@rhoe/ui";
import { useDemandProfiles } from "../../api/queries";
import type { Analysis, NetworkInfo, TrainingSettings } from "../../api/types";
import { useLocale } from "../../i18n";

export const DEFAULT_TRAINING: TrainingSettings = {
  episodes: 50,
  generators: 8,
  min_green: 5,
  noise: 2,
  seed: 42,
  sumo_seed: 42,
  exploration_seed: 10000,
  begin: 28800,
  duration: 3600,
  train_sample_size: 1000,
  critic_epochs: 128,
  critic_batch_size: 256,
  critic_validation_fraction: 0.2,
  critic_patience: 20,
  actor_steps: 2,
  target_update_period: 5,
};

export interface Setup {
  /** empty: the suggested name */
  name: string;
  /** "package": the package's own demand; for LuST a demand profile id */
  demand: string;
  training: TrainingSettings;
}

export const defaultSetup = (onPackage: boolean): Setup => ({ name: "", demand: onPackage ? "package" : "baseline", training: DEFAULT_TRAINING });

/** Episodes are whole 90 s control cycles. */
export const durationOk = (s: TrainingSettings) => s.duration % 90 === 0 && s.duration >= 90;

const clock = (seconds: number) => `${String(Math.floor(seconds / 3600)).padStart(2, "0")}:${String(Math.floor((seconds % 3600) / 60)).padStart(2, "0")}`;

interface SetupPanelProps {
  value: Setup;
  onChange: (next: Setup) => void;
  network: NetworkInfo;
  analysis: Analysis | undefined;
  minGreen: number;
  onSave: () => void;
  saving: boolean;
  canSave: boolean;
  /** why Save is off, or null */
  saveNote: string | null;
}

export function SetupPanel({ value, onChange, network, analysis, minGreen, onSave, saving, canSave, saveNote }: SetupPanelProps) {
  const { t, fmt } = useLocale();
  const pkg = network.package;
  const profiles = useDemandProfiles(!pkg);
  const [advanced, setAdvanced] = useState(false);
  const s = value.training;
  const set = <K extends keyof TrainingSettings>(k: K, v: number) =>
    onChange({ ...value, training: { ...s, [k]: Number.isNaN(v) ? DEFAULT_TRAINING[k] : v } });

  const lights = analysis?.lights.filter((l) => l.included).length ?? 0;
  const suggested = t.config.defaultName(lights, analysis?.region_edge_count ?? 0);
  const demand = network.demand;
  const demandOptions = pkg
    ? [
        demand
          ? {
              id: "package",
              label: t.config.packageDemandLine(demand.title, demand.vehicles != null ? fmt.number(demand.vehicles) : "—", clock(demand.begin_s), clock(demand.end_s)),
              description: t.config.packageDemandFrom(demand.package_id),
            }
          : { id: "package", label: t.config.packageDemand, description: pkg.title },
      ]
    : (profiles.data?.items ?? []).map((p) => ({ id: p.id, label: p.name, description: t.config.trips(fmt.number(p.trips_08_09)) }));
  const demandHint = pkg
    ? demand
      ? t.config.packageDemandHint
      : t.config.noDemandYet
    : profiles.data?.items.find((p) => p.id === value.demand)?.description;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (canSave) onSave();
  };

  return (
    <form className="app-form" onSubmit={submit} noValidate>
      <section className="app-form-section">
        <TextField label={t.config.name} value={value.name} onChange={(name) => onChange({ ...value, name })} placeholder={suggested} description={t.config.nameHint} />
        <Select
          label={t.config.demand}
          options={demandOptions}
          selectedKey={value.demand}
          onSelectionChange={(k) => k !== null && onChange({ ...value, demand: String(k) })}
          description={demandHint}
        />
      </section>

      <section className="app-form-section">
        <h3>{t.config.run}</h3>
        <div className="app-form-grid">
          <NumberField label={t.config.episodes} description={t.config.episodesHint} value={s.episodes} onChange={(v) => set("episodes", v)} minValue={1} maxValue={1000} />
          <NumberField label={t.config.generators} description={t.config.generatorsHint} value={s.generators} onChange={(v) => set("generators", v)} minValue={1} maxValue={64} />
          <NumberField
            label={t.config.begin}
            description={t.config.beginHint(clock(s.begin))}
            value={s.begin}
            onChange={(v) => set("begin", v)}
            minValue={0}
            maxValue={86400}
            step={900}
            formatOptions={{ useGrouping: false }}
          />
          <NumberField
            label={t.config.duration}
            description={t.config.durationHint(s.duration / 90, s.duration)}
            errorMessage={durationOk(s) ? undefined : t.config.durationError}
            isInvalid={!durationOk(s)}
            value={s.duration}
            onChange={(v) => set("duration", v)}
            minValue={90}
            maxValue={86400}
            step={90}
            formatOptions={{ useGrouping: false }}
          />
          <NumberField label={t.config.noise} description={t.config.noiseHint} value={s.noise} onChange={(v) => set("noise", v)} minValue={0} maxValue={20} step={0.5} />
          <NumberField label={t.config.seed} value={s.seed} onChange={(v) => set("seed", v)} formatOptions={{ useGrouping: false }} />
        </div>
        <p className="app-muted">{t.config.minGreenNote(minGreen)}</p>
      </section>

      <section className="app-form-section">
        <Switch isSelected={advanced} onChange={setAdvanced}>
          {t.config.advanced}
        </Switch>
        {advanced && (
          <div className="app-form-grid">
            <NumberField label={t.config.sumoSeed} value={s.sumo_seed} onChange={(v) => set("sumo_seed", v)} formatOptions={{ useGrouping: false }} />
            <NumberField label={t.config.explorationSeed} value={s.exploration_seed} onChange={(v) => set("exploration_seed", v)} formatOptions={{ useGrouping: false }} />
            <NumberField label={t.config.sampleSize} value={s.train_sample_size} onChange={(v) => set("train_sample_size", v)} minValue={2} />
            <NumberField label={t.config.criticEpochs} value={s.critic_epochs} onChange={(v) => set("critic_epochs", v)} minValue={1} />
            <NumberField label={t.config.criticBatch} value={s.critic_batch_size} onChange={(v) => set("critic_batch_size", v)} minValue={1} />
            <NumberField
              label={t.config.validation}
              value={s.critic_validation_fraction}
              onChange={(v) => set("critic_validation_fraction", v)}
              minValue={0.05}
              maxValue={0.95}
              step={0.05}
            />
            <NumberField label={t.config.patience} value={s.critic_patience} onChange={(v) => set("critic_patience", v)} minValue={1} />
            <NumberField label={t.config.actorSteps} value={s.actor_steps} onChange={(v) => set("actor_steps", v)} minValue={1} />
            <NumberField label={t.config.targetPeriod} value={s.target_update_period} onChange={(v) => set("target_update_period", v)} minValue={1} />
          </div>
        )}
      </section>

      <div className="app-form-actions">
        <Button type="submit" variant="primary" iconStart={<Icon icon={Save} />} isPending={saving} isDisabled={!canSave}>
          {t.workspace.save}
        </Button>
      </div>
      {saveNote && <p className="app-muted">{saveNote}</p>}
      <p className="app-muted">{t.config.trainLater}</p>
      <p className="app-muted">{t.config.cost(s.episodes * s.generators, s.generators)}</p>
    </form>
  );
}
