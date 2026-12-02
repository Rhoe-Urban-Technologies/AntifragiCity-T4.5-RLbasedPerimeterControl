// The workspace's Details panel (right): Region A (draw it, take the map view, or the reference region on LuST),
// the perimeter the API finds for it (controlled lights, the action range, crossings, problems, minimum green) and
// the gates to add at its entries without a traffic light.
import { Check, Crosshair, Pencil, RotateCcw, Scan, Undo2, X } from "lucide-react";
import { Button, ErrorState, Icon, NumberField, Skeleton, StatusPill } from "@rhoe/ui";
import type { Polygon } from "geojson";
import type { Analysis, LightStatus } from "../../api/types";
import { useLocale } from "../../i18n";
import { GatesPanel } from "./GatesPanel";
import { LIGHT_TONE } from "./status";
import { SuggestPerimeter } from "./SuggestPerimeter";

interface DetailsPanelProps {
  regionLabel: string;
  drawing: boolean;
  draftLength: number;
  onDraw: () => void;
  onFinish: () => void;
  onUndo: () => void;
  onStopDrawing: () => void;
  /** null: the map has not reported its view yet */
  onUseView: (() => void) | null;
  /** null: no reference region on this network (a package) */
  onReference: (() => void) | null;
  analysis: Analysis | undefined;
  analysisError: unknown;
  onRetry: () => void;
  minGreen: number;
  onMinGreen: (v: number) => void;
  /** perimeter suggestions: the package (null: LuST), Region A's polygon now, and making a suggestion Region A */
  pkg: string | null;
  polygon: Polygon | null;
  onSuggestion: (polygon: Polygon) => void;
  /** the chosen gates (junction ids) */
  gates: string[];
  onGates: (gates: string[]) => void;
}

export function DetailsPanel(p: DetailsPanelProps) {
  const { t, fmt } = useLocale();
  const a = p.analysis;
  const counts: Record<LightStatus, number> = { ok: 0, warning: 0, error: 0, excluded: 0 };
  a?.lights.forEach((l) => counts[l.status]++);

  return (
    <div className="atc-dock">
      <section className="atc-dock-section" aria-labelledby="atc-region">
        <h3 id="atc-region">{t.perimeter.regionTitle}</h3>
        <p className="app-muted">{p.regionLabel}</p>
        {p.drawing ? (
          <>
            <p className="app-muted">{t.perimeter.drawHelp}</p>
            <div className="atc-buttons">
              <Button size="sm" variant="primary" iconStart={<Icon icon={Check} size="sm" />} isDisabled={p.draftLength < 3} onPress={p.onFinish}>
                {t.perimeter.finish(p.draftLength)}
              </Button>
              <Button size="sm" iconStart={<Icon icon={Undo2} size="sm" />} isDisabled={!p.draftLength} onPress={p.onUndo}>
                {t.perimeter.undo}
              </Button>
              <Button size="sm" variant="ghost" iconStart={<Icon icon={X} size="sm" />} onPress={p.onStopDrawing}>
                {t.common.cancel}
              </Button>
            </div>
          </>
        ) : (
          <div className="atc-buttons">
            <Button size="sm" iconStart={<Icon icon={Pencil} size="sm" />} onPress={p.onDraw}>
              {t.perimeter.draw}
            </Button>
            <Button size="sm" iconStart={<Icon icon={Scan} size="sm" />} isDisabled={!p.onUseView} onPress={() => p.onUseView?.()}>
              {t.perimeter.useView}
            </Button>
            {p.onReference && (
              <Button size="sm" variant="ghost" iconStart={<Icon icon={RotateCcw} size="sm" />} onPress={p.onReference}>
                {t.perimeter.reference}
              </Button>
            )}
          </div>
        )}
        {!p.drawing && <SuggestPerimeter pkg={p.pkg} minGreen={p.minGreen} current={p.polygon} onUse={p.onSuggestion} />}
        {a && (
          <dl className="app-facts">
            <div>
              <dt>{t.perimeter.edges}</dt>
              <dd>{fmt.number(a.region_edge_count)}</dd>
            </div>
            <div>
              <dt>{t.perimeter.length}</dt>
              <dd>{t.common.km(fmt.number(a.region_length_km))}</dd>
            </div>
          </dl>
        )}
      </section>

      <section className="atc-dock-section" aria-labelledby="atc-perimeter">
        <h3 id="atc-perimeter">{t.perimeter.perimeterTitle}</h3>
        {p.analysisError && !a ? (
          <ErrorState title={t.perimeter.analysisFailed} error={p.analysisError} onRetry={p.onRetry} headingLevel={4} />
        ) : !a ? (
          p.regionLabel === t.perimeter.noRegion ? <p className="app-muted">{t.workspace.noLights}</p> : <Skeleton lines={5} />
        ) : (
          <>
            <div>{a.valid ? <StatusPill tone="success">{t.perimeter.ready}</StatusPill> : <StatusPill tone="danger">{t.perimeter.notReady}</StatusPill>}</div>
            <dl className="app-facts">
              <div>
                <dt>{t.perimeter.lightsIncluded}</dt>
                <dd>{t.perimeter.ofLights(counts.ok + counts.warning, a.lights.length)}</dd>
              </div>
              <div>
                <dt>{t.perimeter.actionBounds}</dt>
                <dd>{a.action_bounds ? t.common.range(fmt.number(a.action_bounds[0]), fmt.number(a.action_bounds[1])) : "—"}</dd>
              </div>
              <div>
                <dt>{t.perimeter.controlled}</dt>
                <dd>{fmt.number(a.crossings.controlled)}</dd>
              </div>
              <div>
                <dt>{t.perimeter.uncontrolled}</dt>
                <dd>{fmt.number(a.crossings.other_lights + a.crossings.unsignalised)}</dd>
              </div>
            </dl>
            <ul className="atc-counts" aria-label={t.perimeter.byStatus}>
              {(["ok", "warning", "error", "excluded"] as const).map((k) => (
                <li key={k}>
                  <StatusPill tone={LIGHT_TONE[k]}>{t.light.status[k]}</StatusPill>
                  <span className="atc-count">{fmt.number(counts[k])}</span>
                </li>
              ))}
            </ul>
            {a.errors.length > 0 && (
              <ul className="atc-messages" aria-label={t.perimeter.problems}>
                {a.errors.map((e) => (
                  <li key={e} data-tone="danger">
                    {e}
                  </li>
                ))}
              </ul>
            )}
            <NumberField
              label={t.perimeter.minGreen}
              description={t.perimeter.minGreenHint}
              value={p.minGreen}
              onChange={(v) => p.onMinGreen(Number.isNaN(v) ? 5 : v)}
              minValue={1}
              maxValue={30}
              size="sm"
            />
            <p className="app-muted">
              <Icon icon={Crosshair} size="sm" /> {t.perimeter.selectHint}
            </p>
          </>
        )}
      </section>

      {a?.gate_candidates && (
        <section className="atc-dock-section" aria-labelledby="atc-gates">
          <h3 id="atc-gates">{t.gates.title}</h3>
          <GatesPanel candidates={a.gate_candidates} value={p.gates} onChange={p.onGates} />
        </section>
      )}
    </div>
  );
}
