// The workspace's Lights panel (right): the boundary lights as a list (also the way to select one without a pointer),
// and the selected light's phases (LightPanel). Selecting a light on the map opens this panel on it.
import { ArrowLeft } from "lucide-react";
import { Badge, Button, Icon, StatusPill } from "@rhoe/ui";
import type { LightOverride, LightReport, Overrides } from "../../api/types";
import { useLocale } from "../../i18n";
import { LightPanel } from "./LightPanel";
import { LIGHT_TONE } from "./status";

interface LightsPanelProps {
  lights: LightReport[];
  selected: LightReport | null;
  onSelect: (id: string | null) => void;
  overrides: Overrides;
  onOverride: (id: string, next: LightOverride | undefined) => void;
}

export function LightsPanel({ lights, selected, onSelect, overrides, onOverride }: LightsPanelProps) {
  const { t, fmt } = useLocale();
  if (selected)
    return (
      <div className="atc-dock">
        <div>
          <Button size="sm" variant="ghost" iconStart={<Icon icon={ArrowLeft} size="sm" />} onPress={() => onSelect(null)}>
            {t.workspace.allLights}
          </Button>
        </div>
        <LightPanel light={selected} override={overrides[selected.id]} onChange={(o) => onOverride(selected.id, o)} onClose={() => onSelect(null)} />
      </div>
    );
  if (!lights.length) return <p className="app-muted">{t.workspace.noLights}</p>;
  return (
    <ul className="atc-light-list" aria-label={t.workspace.lightsLabel}>
      {lights.map((l) => (
        <li key={l.id}>
          <button type="button" className="atc-light-row" onClick={() => onSelect(l.id)}>
            <span className="atc-light-name">{t.light.title(l.id)}</span>
            <span className="atc-light-tags">
              {l.gate && <Badge tone="info">{t.gates.gate}</Badge>}
              <StatusPill tone={LIGHT_TONE[l.status]}>{t.light.status[l.status]}</StatusPill>
            </span>
            <span className="app-muted">
              {t.light.colIn} {fmt.number(l.crossings_in)} · {t.light.colOut} {fmt.number(l.crossings_out)} · {t.light.colPhases.toLowerCase()} {fmt.number(l.phases.filter((p) => p.green).length)}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
