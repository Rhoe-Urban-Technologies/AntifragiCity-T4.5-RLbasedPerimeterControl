// Suggest a perimeter (POST /perimeter/suggest): regions A that carry a lot of the package's demand for their size (the
// demand built in SUMA; without it, the road network alone) and are bounded, as far as possible, by lights ATC controls.
// One per size; every one is trainable. "Use" makes it Region A (a polygon, like a drawn one).
import { useState } from "react";
import { Sparkles } from "lucide-react";
import type { Polygon } from "geojson";
import { Button, Icon } from "@rhoe/ui";
import { perimeterApi } from "../../api/queries";
import type { Suggestions } from "../../api/types";
import { useLocale } from "../../i18n";
import { errorText } from "../../app/page";

interface SuggestPerimeterProps {
  /** the package (null: LuST) */
  pkg: string | null;
  minGreen: number;
  /** Region A's polygon now, to mark the suggestion in use */
  current: Polygon | null;
  onUse: (polygon: Polygon) => void;
}

export function SuggestPerimeter({ pkg, minGreen, current, onUse }: SuggestPerimeterProps) {
  const { t, fmt } = useLocale();
  const [result, setResult] = useState<Suggestions | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setResult(await perimeterApi.suggest({ ...(pkg ? { package: pkg } : {}), min_green: minGreen }));
    } catch (e) {
      setError(errorText(e, t));
    } finally {
      setBusy(false);
    }
  };
  const pct = (x: number) => `${Math.round(x * 100)} %`;

  return (
    <div className="atc-suggest">
      <div>
        <Button size="sm" variant="secondary" iconStart={<Icon icon={Sparkles} size="sm" />} isPending={busy} onPress={() => void run()}>
          {t.perimeter.suggest}
        </Button>
      </div>
      {!result && !error && <p className="app-muted">{t.perimeter.suggestHint}</p>}
      {error && (
        <p className="atc-error" role="alert">
          {error}
        </p>
      )}
      {result && (
        <>
          <p className="app-muted">
            {result.basis === "demand" && result.demand ? t.perimeter.basisDemand(result.demand.title, fmt.number(result.demand.vehicles ?? 0)) : t.perimeter.basisNetwork}
          </p>
          {result.items.length === 0 ? (
            <p className="app-muted">{t.perimeter.noSuggestion}</p>
          ) : (
            <ul className="atc-light-list" aria-label={t.perimeter.suggestions}>
              {result.items.map((s) => {
                const used = current !== null && JSON.stringify(current) === JSON.stringify(s.polygon);
                return (
                  <li key={s.size} className="atc-suggestion">
                    <span className="atc-light-name">{t.perimeter.suggestionTitle(t.perimeter.sizes[s.size], fmt.number(s.region_edge_count))}</span>
                    <Button size="sm" variant={used ? "ghost" : "primary"} isDisabled={used} onPress={() => onUse(s.polygon)}>
                      {used ? t.perimeter.inUse : t.perimeter.use}
                    </Button>
                    <span className="app-muted">
                      {t.perimeter.suggestionLine(fmt.number(s.lights), pct(s.controlled_share), s.demand_density != null ? fmt.number(s.demand_density) : null)}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
