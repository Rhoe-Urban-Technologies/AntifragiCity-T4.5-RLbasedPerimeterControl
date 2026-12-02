// Gates on the perimeter page against a stubbed API: the candidates in Details, choosing them (sent to analyze and
// saved with the configuration), and gates kept or dropped as Region A changes.
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { busiestGates } from "../routes/perimeter/GatesPanel";
import type { GateCandidate } from "../api/types";
import { renderAt } from "./render";

const polygon = {
  type: "Polygon",
  coordinates: [
    [
      [22.93, 40.62],
      [22.96, 40.62],
      [22.96, 40.64],
      [22.93, 40.64],
      [22.93, 40.62],
    ],
  ],
};

const candidate = (i: number, demand: number | null, suitable = true): GateCandidate => ({
  junction: `j${i}`,
  location: [22.93 + i / 1000, 40.62],
  inbound_crossings: 2,
  inbound_demand: demand,
  roads: [`road${i}`],
  suitable,
  reason: suitable ? null : "right-before-left junction",
});
// most demand first, as the API sends them; j7 is not suitable
const CANDIDATES = [candidate(1, 900), candidate(2, 800), candidate(7, 700, false), candidate(3, 600), candidate(4, 500), candidate(5, 400), candidate(6, 300)];

const light = (id: string, gate = false) => ({
  id,
  location: [22.94, 40.63],
  crossings_in: 2,
  crossings_out: gate ? 0 : 2,
  included: true,
  status: "ok",
  messages: [],
  phases: [],
  green_budget: 40,
  bounds: [5, 82],
  ...(gate ? { gate: true } : {}),
});

const savedConfig = {
  _id: "c0ffee000001",
  name: "Centre",
  package_id: "pkg1",
  network: { id: "pkg1", name: "Thessaloniki", sha256: "abc" },
  region: { polygon },
  overrides: {},
  min_green: 5,
  gates: ["j2"],
  demand: "package",
  training: {
    episodes: 50,
    generators: 4,
    min_green: 5,
    noise: 3,
    seed: 1,
    sumo_seed: 42,
    exploration_seed: 7,
    begin: 0,
    duration: 3600,
    train_sample_size: 1,
    critic_epochs: 1,
    critic_batch_size: 1,
    critic_validation_fraction: 0.2,
    critic_patience: 1,
    actor_steps: 1,
    target_update_period: 1,
  },
  perimeter: { version: 1, network: "pkg1", region_a_edges: ["e1"], signals: [] },
  summary: { signals: 1, region_edge_count: 10, region_length_km: 2, action_bounds: [5, 82], crossings: { controlled: 2, other_lights: 0, unsignalised: 12 } },
  created_at: "2026-11-26T10:00:00+00:00",
  updated_at: "2026-11-26T10:00:00+00:00",
};

function stubApi({ candidates = CANDIDATES } = {}) {
  const analyzed: Array<Record<string, unknown>> = [];
  const saved: Array<Record<string, unknown>> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = input instanceof Request ? input : null;
      const url = String(request ? request.url : input);
      const method = request?.method ?? init?.method ?? "GET";
      const body = async () => JSON.parse(request ? await request.text() : String(init?.body ?? "{}")) as Record<string, unknown>;
      if (url.includes("/perimeter/analyze")) {
        const b = await body();
        analyzed.push(b);
        const chosen = ((b.gates as string[] | undefined) ?? []).filter((g) => candidates.some((c) => c.junction === g && c.suitable));
        return Response.json({
          region_a_edges: ["e1"],
          region_edge_count: 10,
          region_length_km: 2,
          lights: [light("tl1"), ...chosen.map((g) => light(g, true))],
          crossings: { controlled: 2 + 2 * chosen.length, other_lights: 0, unsignalised: 12 - 2 * chosen.length },
          action_bounds: [5, 82],
          min_green: 5,
          valid: true,
          errors: [],
          perimeter: { version: 1, network: "pkg1", region_a_edges: ["e1"], signals: [], gates: chosen },
          gate_candidates: candidates,
          gates: chosen,
        });
      }
      if (url.includes("/configs") && method !== "GET") {
        const b = await body();
        saved.push(b);
        return Response.json({ ...savedConfig, ...b, updated_at: "2026-11-26T11:00:00+00:00" });
      }
      if (url.includes("/configs")) return Response.json({ items: [savedConfig], total: 1 });
      if (url.includes("/packages"))
        return Response.json({
          items: [{ _id: "pkg1", title: "Thessaloniki", city: "Thessaloniki", stages: ["network", "demand"], built_at: null, parent: null, has_demand: true }],
          total: 1,
        });
      if (url.includes("/network/edges") || url.includes("/network/traffic-lights")) return Response.json({ type: "FeatureCollection", features: [] });
      if (url.includes("/network"))
        return Response.json({
          id: "pkg1",
          name: "Thessaloniki",
          bbox: [22.9, 40.6, 23.0, 40.7],
          edges: 100,
          traffic_lights: 5,
          cycle_seconds: 90,
          reference_region: false,
          package: { id: "pkg1", title: "Thessaloniki", city: "Thessaloniki", stages: ["network", "demand"], network_sha256: "abc" },
          demand: null,
        });
      return new Response("{}", { status: 404, headers: { "content-type": "application/json" } });
    }),
  );
  return { analyzed, saved };
}

afterEach(() => vi.unstubAllGlobals());

const gatesSection = async () => within(await screen.findByRole("region", { name: "Gates" }, { timeout: 8000 }));

test("lists the gate candidates, adds the busiest suitable ones and saves them", async () => {
  const { analyzed, saved } = stubApi();
  const user = userEvent.setup();
  renderAt("/?package=pkg1");
  const gates = await gatesSection();
  // the saved configuration's gate is loaded and sent to analyze
  expect(await gates.findByRole("checkbox", { name: "Entry road2" })).toBeChecked();
  expect(analyzed.some((b) => JSON.stringify(b.gates) === JSON.stringify(["j2"]))).toBe(true);
  expect(gates.getByText("1 gate chosen")).toBeInTheDocument();
  expect(gates.getByText("2 movements into Region A · 900 vehicles of the demand")).toBeInTheDocument();
  // an unsuitable entry can't be chosen and says why
  expect(gates.getByRole("checkbox", { name: "Entry road7" })).toBeDisabled();
  expect(gates.getByText("Not suitable: right-before-left junction")).toBeInTheDocument();
  expect(gates.getByText(/the baseline and the disruption also run with the gates, idle/)).toBeInTheDocument();

  await user.click(gates.getByRole("button", { name: "Add gates at the busiest entries" }));
  expect(gates.getByText("5 gates chosen")).toBeInTheDocument();
  await vi.waitFor(() => expect(analyzed.at(-1)?.gates).toEqual(["j2", "j1", "j3", "j4", "j5"]));
  expect(gates.getByRole("checkbox", { name: "Entry road6" })).not.toBeChecked();

  // a gate is a light of the perimeter, badged in the Lights panel
  await user.click(screen.getByRole("button", { name: /^Lights/ }));
  const list = await screen.findByRole("list", { name: "Boundary traffic lights" });
  await vi.waitFor(() => expect(within(list).getAllByText("Gate")).toHaveLength(5));

  // the top bar's Save (Setup has one too)
  await user.click(screen.getAllByRole("button", { name: "Save" })[0]);
  await vi.waitFor(() => expect(saved).toHaveLength(1));
  expect(saved[0].gates).toEqual(["j2", "j1", "j3", "j4", "j5"]);
});

test("clears the gates and drops gates that are no longer candidates", async () => {
  // the saved gate j2 is not on this boundary: it is dropped, and analyze is asked again without it
  const { analyzed } = stubApi({ candidates: CANDIDATES.filter((c) => c.junction !== "j2") });
  const user = userEvent.setup();
  renderAt("/?package=pkg1");
  const gates = await gatesSection();
  await vi.waitFor(() => expect(gates.getByText("No gates chosen")).toBeInTheDocument());
  await vi.waitFor(() => expect(analyzed.at(-1)?.gates).toBeUndefined());
  await user.click(gates.getByRole("checkbox", { name: "Entry road3" }));
  expect(gates.getByText("1 gate chosen")).toBeInTheDocument();
  await user.click(gates.getByRole("button", { name: "Clear gates" }));
  expect(gates.getByText("No gates chosen")).toBeInTheDocument();
});

test("says so when every entry has a traffic light, in Greek too", async () => {
  stubApi({ candidates: [] });
  renderAt("/?package=pkg1", "el");
  const gates = within(await screen.findByRole("region", { name: "Πύλες" }, { timeout: 8000 }));
  expect(await gates.findByText(/Δεν υπάρχουν είσοδοι χωρίς σηματοδότη/)).toBeInTheDocument();
});

test("orders the busiest gates by demand, else by movements", () => {
  expect(busiestGates(CANDIDATES)).toEqual(["j1", "j2", "j3", "j4", "j5"]);
  const noDemand = [candidate(1, null), { ...candidate(2, null), inbound_crossings: 5 }, candidate(3, null, false)];
  expect(busiestGates(noDemand)).toEqual(["j2", "j1"]);
});
