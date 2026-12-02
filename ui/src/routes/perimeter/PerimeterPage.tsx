// Perimeter control: a map-first workspace like SUMA's #/data (MapWorkspace from @rhoe/ui/gis). The network is a SUMA
// Data module package (?package=, from the SUMA Simulate panel) or LuST. Choose Region A on the map, review the
// boundary traffic lights the API finds and how each green phase is classified, adjust them, add gates (new lights)
// at its entries without one, set the training up and save it all as a configuration that SUMA's Run panel will use. Every change re-runs POST /perimeter/analyze; the
// server is the one source of truth for the perimeter, the action bounds and whether the selection can be trained.
// Panels: Setup and Layers on the left, Details and Lights on the right. Lazy-loaded (MapLibre).
import "@rhoe/ui/maplibre.css";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import type { Feature, Polygon } from "geojson";
import logo from "@antifragicity/theme/assets/logo.svg";
import logoWhite from "@antifragicity/theme/assets/logo-white.svg";
import symbol from "@antifragicity/theme/assets/symbol.svg";
import { ArrowLeft, Info, Layers, Save, Settings2, TrafficCone } from "lucide-react";
import { Badge, Button, ErrorState, Icon, Loader, Select, ThemeSwitch, toast, useResolvedTheme } from "@rhoe/ui";
import { MapWorkspace, type OpenPanels } from "@rhoe/ui/gis";
import type { MapRef } from "react-map-gl/maplibre";
import {
  LayerToggle,
  LineLayer,
  MapLegend,
  PlaceSearch,
  PointLayer,
  RhoeMap,
  featureCollection,
  mapPalette,
  type Bbox,
  type FeatureId,
  type MapStatus,
  type MarkerShape,
} from "@rhoe/ui/maps";
import { isApiError, useApiMutation } from "@rhoe/data";
import { configKeys, configsApi, useAnalysis, useConfigs, useNetworkEdges, useNetworkInfo, useNetworkLights, usePackages } from "../../api/queries";
import type { AnalyzeRequest, ConfigCreate, LightOverride, Overrides, PackageListItem, RegionSource, SavedConfig } from "../../api/types";
import { config, mapTiles } from "../../config";
import { useLocale } from "../../i18n";
import { errorText, usePage } from "../../app/page";
import { DetailsPanel } from "./DetailsPanel";
import { DrawLayer, closeRing, type LngLat } from "./DrawLayer";
import { LightsPanel } from "./LightsPanel";
import { SetupPanel, defaultSetup, durationOk, type Setup } from "./SetupPanel";
import { LIGHT_MAP_STATUS, LIGHT_STATUSES, lightFeatureId, lightIdOf, regionColor } from "./status";

const LAYERS = ["region", "roads", "lights", "gates", "otherLights"] as const;
type LayerId = (typeof LAYERS)[number];

function bboxPolygon([w, s, e, n]: Bbox, inset = 0.08): Polygon {
  const dx = (e - w) * inset;
  const dy = (n - s) * inset;
  return closeRing([
    [w + dx, s + dy],
    [e - dx, s + dy],
    [e - dx, n - dy],
    [w + dx, n - dy],
  ]);
}

/** ?return=: where "Back to SUMA" goes. Only an http(s) address. */
function returnUrl(value: string | null): URL | null {
  if (!value) return null;
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

/** What Save would store, to tell saved from unsaved. */
const snapshotOf = (region: RegionSource | null, overrides: Overrides, minGreen: number, setup: Setup, gates: string[]) =>
  JSON.stringify({ region, overrides, minGreen, setup, gates });

/** ?package=<id> (SUMA's link), "lust" for the reference network; none: the newest SUMA package (the one being built),
 * or LuST when the SUMA Data module has none or can't be reached. The workspace starts afresh for another package. */
export function PerimeterPage() {
  const { t } = useLocale();
  const [params, setParams] = useSearchParams();
  const asked = params.get("package");
  const packages = usePackages();
  useEffect(() => {
    const newest = packages.data?.items[0];
    if (asked === null && newest)
      setParams(
        (p) => {
          const next = new URLSearchParams(p);
          next.set("package", newest.id);
          return next;
        },
        { replace: true },
      );
  }, [asked, packages.data, setParams]);
  const deciding = asked === null && (packages.isLoading || !!packages.data?.items.length);
  if (deciding)
    return (
      <div className="app-loading">
        <Loader variant="pattern" size="lg" label={t.workspace.packageLoading} showLabel />
      </div>
    );
  const pkg = asked && asked !== "lust" ? asked : null;
  const choose = (id: string) =>
    setParams((p) => {
      const next = new URLSearchParams(p);
      next.set("package", id);
      return next;
    });
  return <Workspace key={pkg ?? "lust"} pkg={pkg} packages={packages.data?.items ?? []} onPackage={choose} />;
}

function Workspace({ pkg, packages, onPackage }: { pkg: string | null; packages: PackageListItem[]; onPackage: (id: string) => void }) {
  const { t, fmt, locale, setLocale } = useLocale();
  usePage(t.workspace.title);
  const mapRef = useRef<MapRef | null>(null);
  const [params] = useSearchParams();
  const back = useMemo(() => returnUrl(params.get("return")), [params]);

  const info = useNetworkInfo(pkg);
  const edges = useNetworkEdges(pkg);
  const allLights = useNetworkLights(pkg);
  const configs = useConfigs(pkg);

  const [region, setRegion] = useState<RegionSource | null>(pkg ? null : { preset: "reference" });
  const [overrides, setOverrides] = useState<Overrides>({});
  const [minGreen, setMinGreen] = useState(5);
  // gates: new lights at entries to Region A without one (junction ids), kept while they stay candidates
  const [gates, setGates] = useState<string[]>([]);
  const [setup, setSetup] = useState<Setup>(() => defaultSetup(!!pkg));
  const [drawing, setDrawing] = useState(false);
  const [draft, setDraft] = useState<LngLat[]>([]);
  const [selected, setSelected] = useState<FeatureId | null>(null);
  const [bbox, setBbox] = useState<Bbox | null>(null);
  const [layers, setLayers] = useState<string[]>(["region", "roads", "lights", "gates"]);
  const [open, setOpen] = useState<OpenPanels>({ start: "setup", end: "details", bottom: null });
  const [tiles] = useState(() => mapTiles());
  const visible = (id: LayerId) => layers.includes(id);

  // the configuration being edited: the newest one saved for this network, opened once when the page loads
  const [saved, setSaved] = useState<{ config: SavedConfig; snapshot: string } | null>(null);
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current || !info.data || !(configs.data || configs.isError)) return;
    opened.current = true;
    const c = configs.data?.items.find((x) => x.network.id === info.data.id);
    if (!c) {
      // nothing saved yet: train over the demand built in SUMA (its period, whole 90 s cycles, at most a day)
      const d = info.data.demand;
      if (d) setSetup((x) => ({ ...x, training: { ...x.training, begin: d.begin_s, duration: Math.min(86400, Math.floor((d.end_s - d.begin_s) / 90) * 90) } }));
      return;
    }
    const next = { ...defaultSetup(!!pkg), name: c.name, demand: c.demand, training: c.training };
    setRegion(c.region);
    setOverrides(c.overrides);
    setMinGreen(c.min_green);
    setGates(c.gates ?? []);
    setSetup(next);
    setSaved({ config: c, snapshot: snapshotOf(c.region, c.overrides, c.min_green, next, c.gates ?? []) });
    toast.info(t.workspace.loaded(c.name));
  }, [info.data, configs.data, configs.isError, pkg, t]);

  const request: AnalyzeRequest | null = region
    ? { ...(pkg ? { package: pkg } : {}), ...region, overrides, min_green: minGreen, ...(gates.length ? { gates } : {}) }
    : null;
  const analysis = useAnalysis(request);
  const a = analysis.data;

  // a new Region A keeps the gates that are still candidates on its boundary (or accepted gates) and drops the others
  useEffect(() => {
    if (!a?.gate_candidates || analysis.isPlaceholderData) return;
    const keep = new Set([...(a.gates ?? []), ...a.gate_candidates.filter((c) => c.suitable).map((c) => c.junction)]);
    setGates((g) => (g.every((id) => keep.has(id)) ? g : g.filter((id) => keep.has(id))));
  }, [a, analysis.isPlaceholderData]);

  const newRegion = (next: RegionSource | null) => {
    setRegion(next);
    setOverrides({});
    setSelected(null);
  };

  // drawing. The points live in a ref too: a double-click sends two clicks and then dblclick before React
  // re-renders, and finishing must see all of them.
  const draftRef = useRef<LngLat[]>([]);
  const updateDraft = useCallback((next: LngLat[]) => {
    draftRef.current = next;
    setDraft(next);
  }, []);
  const addPoint = useCallback((p: LngLat) => updateDraft([...draftRef.current, p]), [updateDraft]);
  const undoPoint = useCallback(() => updateDraft(draftRef.current.slice(0, -1)), [updateDraft]);
  const finish = useCallback(() => {
    const points = draftRef.current.filter((p, i, all) => i === 0 || p[0] !== all[i - 1][0] || p[1] !== all[i - 1][1]);
    if (points.length < 3) return;
    setRegion({ polygon: closeRing(points) });
    setOverrides({});
    setSelected(null);
    setDrawing(false);
    updateDraft([]);
  }, [updateDraft]);
  const startDrawing = () => {
    updateDraft([]);
    setDrawing(true);
    setSelected(null);
  };
  useEffect(() => {
    if (!drawing) return;
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") setDrawing(false);
      if (e.key === "Enter") finish();
      if (e.key === "Backspace" && !(e.target instanceof HTMLInputElement)) undoPoint();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [drawing, finish, undoPoint]);

  // map data
  const theme = useResolvedTheme();
  const palette = mapPalette(theme);
  const regionLine = useMemo(() => regionColor(mapPalette(theme)), [theme]); // the tokens change with the theme
  const inA = useMemo(() => new Set(a?.region_a_edges ?? []), [a?.region_a_edges]);
  const edgesA = useMemo(
    () => ({ type: "FeatureCollection" as const, features: (edges.data?.features ?? []).filter((f) => inA.has(String(f.id))) }),
    [edges.data, inA],
  );
  const edgesB = useMemo(
    () => ({ type: "FeatureCollection" as const, features: (edges.data?.features ?? []).filter((f) => !inA.has(String(f.id))) }),
    [edges.data, inA],
  );
  const perimeterLights = useMemo(() => a?.lights ?? [], [a?.lights]);
  const lightById = useMemo(() => new Map(perimeterLights.map((l) => [l.id, l])), [perimeterLights]);
  const lightFc = useMemo(
    () =>
      featureCollection(perimeterLights, (l) => ({ type: "Point", coordinates: l.location }), {
        id: (l) => lightFeatureId(l.id),
        properties: (l) => ({ name: t.light.title(l.id), status: LIGHT_MAP_STATUS[l.status] }),
      }),
    [perimeterLights, t],
  );
  const candidates = useMemo(() => a?.gate_candidates ?? [], [a?.gate_candidates]);
  const gateFc = useMemo(() => {
    const chosen = new Set(gates);
    return featureCollection(candidates, (c) => ({ type: "Point", coordinates: c.location }), {
      id: (c) => `gate:${c.junction}`,
      properties: (c) => ({ name: t.gates.entry(c.roads[0] ?? c.junction), state: chosen.has(c.junction) ? "chosen" : c.suitable ? "suitable" : "unsuitable" }),
    });
  }, [candidates, gates, t]);
  const gateShape = useCallback(
    (f: Feature): MarkerShape => (f.properties?.state === "chosen" ? "square" : f.properties?.state === "suitable" ? "circle" : "ring"),
    [],
  );
  const gateColor = useCallback(
    (f: Feature, p: typeof palette) => (f.properties?.state === "chosen" ? p.focus : f.properties?.state === "suitable" ? p.series[1] : p.textMuted),
    [],
  );
  const otherLights = useMemo(
    () => ({ type: "FeatureCollection" as const, features: (allLights.data?.features ?? []).filter((f) => !lightById.has(f.properties.id)) }),
    [allLights.data, lightById],
  );
  const status$ = useCallback((f: Feature) => f.properties?.status as MapStatus, []);
  const polygon = region && "polygon" in region ? region.polygon : null;
  const selectedLight = lightById.get(lightIdOf(selected) ?? "") ?? null;
  const setOverride = (id: string, next: LightOverride | undefined) =>
    setOverrides((o) => {
      const copy = { ...o };
      if (!next || (next.include == null && !Object.keys(next.roles ?? {}).length)) delete copy[id];
      else copy[id] = next;
      return copy;
    });
  const selectLight = (id: string | null) => {
    setSelected(id ? lightFeatureId(id) : null);
    if (id) setOpen((o) => ({ ...o, end: "lights" }));
  };
  const included = perimeterLights.filter((l) => l.status === "ok" || l.status === "warning").length;

  const regionLabel = !region
    ? t.perimeter.noRegion
    : "preset" in region
      ? t.perimeter.sourceReference
      : "polygon" in region
        ? t.perimeter.sourceDrawn
        : t.perimeter.sourceEdges;

  // saving: the analysis request plus the training settings; the API checks the perimeter again
  const current = snapshotOf(region, overrides, minGreen, setup, gates);
  const dirty = saved ? saved.snapshot !== current : true;
  const pending = useRef(current);
  const save = useApiMutation({
    mutationFn: (body: ConfigCreate) => (saved ? configsApi.update({ id: saved.config.id, body }) : configsApi.create(body)),
    invalidate: () => [configKeys.all],
    onSuccess: (c: SavedConfig) => {
      setSaved({ config: c, snapshot: pending.current });
      toast.success(t.workspace.saved(c.name), {
        description: t.workspace.savedNext,
        action: back ? { label: t.workspace.backToSuma, onAction: goBack } : undefined,
        timeout: 10000,
      });
      // the SUMA tab that opened this one shows the saved configuration at once
      if (back && window.opener)
        window.opener.postMessage({ type: "atc:config-saved", config: { id: c.id, name: c.name, package: c.package_id } }, back.origin);
    },
    onError: (e) => toast.error(t.workspace.saveFailed, { description: errorText(e, t) }),
  });
  const canSave = !!a?.valid && !analysis.isPlaceholderData && !drawing && durationOk(setup.training) && !save.isPending;
  const saveNote = canSave || save.isPending ? null : !a?.valid || analysis.isPlaceholderData ? t.workspace.saveNeeds : null;
  const doSave = () => {
    if (!canSave || !request) return;
    pending.current = current;
    save.mutate({ ...request, name: setup.name.trim(), demand: setup.demand, training: { ...setup.training, min_green: minGreen } });
  };
  // to SUMA: the tab that opened this one, else the address it gave
  function goBack() {
    if (window.opener && !window.opener.closed) {
      window.opener.focus();
      window.close();
    }
    if (back) setTimeout(() => !window.closed && window.location.assign(back.href), 150);
  }

  const network = info.data;
  const networkName = network?.package ? network.name : t.workspace.lust;
  const savedLabel = !saved ? t.workspace.notSaved : dirty ? t.workspace.unsaved : t.workspace.savedAt(fmt.dateTime(saved.config.updated_at));
  const initialView = network ? { bounds: network.bbox, fitBoundsOptions: { padding: 24 } } : undefined;
  const failed = info.isError || edges.isError;
  const loadError = info.error ?? edges.error;

  const map = failed ? (
    <div className="atc-ws-center">
      <ErrorState
        title={isApiError(loadError) && loadError.status === 404 ? t.workspace.packageMissing : t.perimeter.networkFailed}
        error={loadError}
        onRetry={() => void (info.refetch(), edges.refetch())}
        headingLevel={2}
      />
    </div>
  ) : info.isLoading || edges.isLoading || !initialView ? (
    <div className="atc-ws-center">
      <Loader variant="pattern" label={t.common.loading} showLabel />
    </div>
  ) : (
    <RhoeMap
      ref={mapRef}
      label={t.perimeter.mapLabel}
      workerUrl={workerUrl}
      tiles={tiles}
      initialViewState={initialView}
      onBoundsChange={setBbox}
      height="100%"
      className="atc-ws-map"
      selectedId={selected}
      onSelect={(id) => !drawing && selectLight(lightIdOf(id))}
    >
      <LineLayer id="roads-b" data={edgesB} color={palette.textMuted} width={1.2} casing={false} selectable={false} visible={visible("roads")} />
      <LineLayer id="roads-a" data={edgesA} color={regionLine} width={2.5} casing={false} selectable={false} visible={visible("region")} />
      <DrawLayer drawing={drawing} draft={draft} onAddPoint={addPoint} onFinish={finish} polygon={polygon} />
      <PointLayer id="gate-candidates" data={gateFc} shape={gateShape} color={gateColor} size={9} selectable={false} visible={visible("gates")} />
      <PointLayer id="other-lights" data={otherLights} shape="circle" color={palette.textMuted} size={8} selectable={false} visible={visible("otherLights")} />
      <PointLayer id="lights" data={lightFc} status={status$} size={20} selectable={!drawing} visible={visible("lights")} />
    </RhoeMap>
  );

  const layersPanel = (
    <div className="atc-dock atc-dock-body">
      <LayerToggle
        label={t.perimeter.layers}
        layers={[
          { id: "region", label: t.perimeter.layerRegion, swatch: { kind: "line", color: regionLine } },
          { id: "roads", label: t.perimeter.layerRoads, swatch: { kind: "line", color: palette.textMuted } },
          { id: "lights", label: t.perimeter.layerLights, description: t.perimeter.lightsCount(perimeterLights.length) },
          { id: "gates", label: t.gates.layer, description: t.gates.layerCount(candidates.length), swatch: { kind: "point", color: palette.series[1] } },
          { id: "otherLights", label: t.perimeter.layerOtherLights, swatch: { kind: "point", color: palette.textMuted } },
        ]}
        value={layers}
        onChange={(v) => setLayers(LAYERS.filter((id) => v.includes(id)))}
      />
      <MapLegend
        title={t.perimeter.legend}
        statuses={visible("lights") ? LIGHT_STATUSES : []}
        items={[
          ...(visible("region") ? [{ label: t.perimeter.legendA, kind: "line" as const, color: regionLine }] : []),
          ...(visible("roads") ? [{ label: t.perimeter.legendB, kind: "line" as const, color: palette.textMuted }] : []),
          ...(visible("gates") && candidates.length
            ? [
                { label: t.gates.legendCandidate, kind: "point" as const, color: palette.series[1] },
                { label: t.gates.legendChosen, kind: "point" as const, shape: "square" as const, color: palette.focus },
                { label: t.gates.legendUnsuitable, kind: "point" as const, shape: "ring" as const, color: palette.textMuted },
              ]
            : []),
        ]}
      />
      <p className="app-muted">
        {t.perimeter.footnote(networkName)}
        {tiles === null && ` ${t.perimeter.tilesOff}`}
      </p>
    </div>
  );

  return (
    <MapWorkspace
      className="atc-ws"
      // the top bar as SUMA's #/data (DataPrepPage): the brand and its toggles, the place search in the middle, the
      // package, the language and the theme at the end; the h1 stays for screen readers only, as there
      title={<span className="app-sr-only">{t.workspace.title}</span>}
      brand={
        <>
          <a href={back?.href ?? "/"} className="atc-brand" aria-label={`${config.productName}: ${t.workspace.title}`}>
            <img src={theme === "dark" ? logoWhite : logo} alt="" className="atc-logo" height={22} />
            <img src={symbol} alt="" className="atc-logo-mark" height={24} width={24} />
            <span className="atc-product">{config.productName}</span>
          </a>
          {back && (
            <Button size="sm" variant="ghost" iconStart={<Icon icon={ArrowLeft} size="sm" />} onPress={goBack}>
              {t.workspace.backToSuma}
            </Button>
          )}
        </>
      }
      headerCenter={<PlaceSearch className="atc-ws-search" size="sm" description="" mapRef={mapRef} />}
      headerEnd={
        <>
          {config.environment && <Badge tone="warning">{config.environment}</Badge>}
          <span className="atc-ws-saved" role="status">
            {savedLabel}
          </span>
          <Button size="sm" variant="primary" iconStart={<Icon icon={Save} size="sm" />} isPending={save.isPending} isDisabled={!canSave} onPress={doSave}>
            {t.workspace.save}
          </Button>
          <span className="atc-ws-package">
            <span className="atc-ws-package-label" aria-hidden="true">
              {t.workspace.package}
            </span>
            <Select
              className="atc-ws-package-select"
              label={t.workspace.package}
              size="sm"
              selectedKey={pkg ?? "lust"}
              onSelectionChange={(k) => k !== null && String(k) !== (pkg ?? "lust") && onPackage(String(k))}
              options={[
                ...packages.map((p) => ({ id: p.id, label: p.id, description: `${p.title} · ${p.stages.join(", ")}` })),
                ...(pkg && !packages.some((p) => p.id === pkg) ? [{ id: pkg, label: pkg }] : []),
                { id: "lust", label: t.workspace.lustOption },
              ]}
            />
          </span>
          <Button
            size="sm"
            variant="ghost"
            lang={locale === "en" ? "el" : "en"}
            aria-label={locale === "en" ? "Ελληνικά" : "English"}
            onPress={() => setLocale(locale === "en" ? "el" : "en")}
          >
            {locale === "en" ? "ΕΛ" : "EN"}
          </Button>
          <ThemeSwitch collapse="always" />
        </>
      }
      panels={[
        {
          id: "setup",
          label: t.workspace.setup,
          icon: Settings2,
          side: "start",
          content: network ? (
            <div className="atc-dock-body">
              <SetupPanel
                value={setup}
                onChange={setSetup}
                network={network}
                analysis={a}
                minGreen={minGreen}
                onSave={doSave}
                saving={save.isPending}
                canSave={canSave}
                saveNote={saveNote}
              />
            </div>
          ) : (
            <Loader variant="pattern" label={t.common.loading} />
          ),
        },
        { id: "layers", label: t.workspace.layers, icon: Layers, side: "start", content: layersPanel },
        {
          id: "details",
          label: t.workspace.details,
          icon: Info,
          side: "end",
          content: (
            <div className="atc-dock-body">
              <DetailsPanel
                regionLabel={regionLabel}
                drawing={drawing}
                draftLength={draft.length}
                onDraw={startDrawing}
                onFinish={finish}
                onUndo={undoPoint}
                onStopDrawing={() => setDrawing(false)}
                onUseView={bbox ? () => newRegion({ polygon: bboxPolygon(bbox) }) : null}
                onReference={network?.reference_region ? () => newRegion({ preset: "reference" }) : null}
                analysis={a}
                analysisError={analysis.isError ? analysis.error : null}
                onRetry={() => void analysis.refetch()}
                minGreen={minGreen}
                onMinGreen={setMinGreen}
                pkg={pkg}
                polygon={polygon}
                onSuggestion={(shape) => newRegion({ polygon: shape })}
                gates={gates}
                onGates={setGates}
              />
            </div>
          ),
        },
        {
          id: "lights",
          label: t.workspace.lights,
          icon: TrafficCone,
          side: "end",
          badge: included || undefined,
          content: (
            <div className="atc-dock-body">
              <LightsPanel lights={perimeterLights} selected={selectedLight} onSelect={selectLight} overrides={overrides} onOverride={setOverride} />
            </div>
          ),
        },
      ]}
      open={open}
      onOpenChange={setOpen}
      map={map}
      overlay={
        drawing ? (
          <div className="atc-ws-overlay" role="status">
            {t.perimeter.drawingStatus(draft.length)}
          </div>
        ) : undefined
      }
      statusBar={
        <span role="status">
          {drawing
            ? t.perimeter.drawingStatus(draft.length)
            : a
              ? t.perimeter.mapStatus(a.region_edge_count, included)
              : region
                ? t.common.loading
                : t.perimeter.noRegion}
          {analysis.isFetching && !drawing ? ` · ${t.perimeter.updating}` : ""}
        </span>
      }
    />
  );
}

export default PerimeterPage;
