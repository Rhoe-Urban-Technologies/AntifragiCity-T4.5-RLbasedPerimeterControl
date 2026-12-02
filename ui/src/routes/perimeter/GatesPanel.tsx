// Gates (in Details, after the perimeter): new traffic lights at entries to Region A that have none today, so that
// ATC meters the traffic entering there too. The API lists the candidates (boundary junctions without a light where
// traffic enters Region A, most demand first) and makes each chosen one a light of the perimeter. It is an
// infrastructure scenario: SUMA runs the baseline and the disruption with the gates too, idle, so the comparison is fair.
import { useState } from "react";
import { DoorOpen, X } from "lucide-react";
import { Button, Checkbox, Icon } from "@rhoe/ui";
import type { GateCandidate } from "../../api/types";
import { useLocale } from "../../i18n";

/** How many "Add gates at the busiest entries" adds, and how many candidates show before "Show all". */
export const BUSIEST = 5;
const SHOWN = 30;

/** The suitable candidates, busiest first: by the demand entering there, else by the movements into Region A. */
export function busiestGates(candidates: GateCandidate[], n = BUSIEST): string[] {
  return candidates
    .filter((c) => c.suitable)
    .sort((a, b) => (b.inbound_demand ?? -1) - (a.inbound_demand ?? -1) || b.inbound_crossings - a.inbound_crossings)
    .slice(0, n)
    .map((c) => c.junction);
}

interface GatesPanelProps {
  candidates: GateCandidate[];
  /** the chosen gates (junction ids) */
  value: string[];
  onChange: (gates: string[]) => void;
}

export function GatesPanel({ candidates, value, onChange }: GatesPanelProps) {
  const { t, fmt } = useLocale();
  const [all, setAll] = useState(false);
  const chosen = new Set(value);
  const busiest = busiestGates(candidates);
  const shown = all ? candidates : candidates.slice(0, SHOWN);
  const toggle = (id: string, on: boolean) => onChange(on ? [...value, id] : value.filter((g) => g !== id));

  return (
    <>
      <p className="app-muted">{t.gates.explain}</p>
      <p className="app-muted">{t.gates.fair}</p>
      {candidates.length === 0 ? (
        <p className="app-muted">{t.gates.none}</p>
      ) : (
        <>
          <div className="atc-buttons">
            <Button
              size="sm"
              iconStart={<Icon icon={DoorOpen} size="sm" />}
              isDisabled={busiest.every((g) => chosen.has(g))}
              onPress={() => onChange([...value, ...busiest.filter((g) => !chosen.has(g))])}
            >
              {t.gates.addBusiest}
            </Button>
            <Button size="sm" variant="ghost" iconStart={<Icon icon={X} size="sm" />} isDisabled={!value.length} onPress={() => onChange([])}>
              {t.gates.clear}
            </Button>
          </div>
          <p className="app-muted" role="status">
            {t.gates.chosen(value.length)}
          </p>
          <ul className="atc-light-list" aria-label={t.gates.candidates}>
            {shown.map((c) => (
              <li key={c.junction} className="atc-gate" data-unsuitable={!c.suitable || undefined}>
                <Checkbox isSelected={chosen.has(c.junction)} isDisabled={!c.suitable} onChange={(on) => toggle(c.junction, on)}>
                  <span className="atc-light-name">{t.gates.entry(c.roads[0] ?? c.junction)}</span>
                </Checkbox>
                <span className="app-muted">
                  {c.suitable
                    ? t.gates.line(c.inbound_crossings, c.inbound_demand != null ? fmt.number(c.inbound_demand) : null)
                    : t.gates.unsuitable(c.reason ?? "")}
                </span>
              </li>
            ))}
          </ul>
          {candidates.length > SHOWN && (
            <div>
              <Button size="sm" variant="ghost" onPress={() => setAll((x) => !x)}>
                {all ? t.gates.showFewer : t.gates.showAll(candidates.length)}
              </Button>
            </div>
          )}
        </>
      )}
    </>
  );
}
