// Query keys, fetchers and hooks: one place per resource, so pages stay small.
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { createKeys } from "@rhoe/data";
import { api } from "./client";
import type {
  Analysis,
  Comparison,
  ComparisonCreate,
  AnalyzeRequest,
  ConfigCreate,
  DemandProfile,
  EdgeCollection,
  JobCreate,
  LightCollection,
  ListPage,
  NetworkInfo,
  PackageListItem,
  SavedConfig,
  Suggestions,
  TrainingJob,
} from "./types";

export const networkKeys = createKeys("network");
export const perimeterKeys = createKeys("perimeter");
export const configKeys = createKeys("configs");
export const jobKeys = createKeys("training-jobs");
export const comparisonKeys = createKeys("comparisons");

const ACTIVE = new Set(["queued", "running"]);

/** `?package=` for a Data module package; nothing for LuST. */
const onPackage = (pkg: string | null) => (pkg ? { package: pkg } : {});

export const networkApi = {
  info: (pkg: string | null, signal?: AbortSignal) => api.get<NetworkInfo>("/network", { query: onPackage(pkg), signal }),
  // big and unchanging: the API sends an ETag, so revisits revalidate instead of downloading again
  edges: (pkg: string | null, signal?: AbortSignal) => api.get<EdgeCollection>("/network/edges", { query: onPackage(pkg), signal, normalizeIds: false }),
  lights: (pkg: string | null, signal?: AbortSignal) =>
    api.get<LightCollection>("/network/traffic-lights", { query: onPackage(pkg), signal, normalizeIds: false }),
  demandProfiles: (signal?: AbortSignal) => api.get<ListPage<DemandProfile>>("/demand-profiles", { signal }),
  reference: (signal?: AbortSignal) => api.get<{ region_a_edges: string[] }>("/presets/reference", { signal }),
  packages: (signal?: AbortSignal) => api.get<ListPage<PackageListItem>>("/packages", { signal }),
};

export const configsApi = {
  /** A package's: the configurations saved for its network. */
  list: (pkg: string | null, signal?: AbortSignal) => api.get<ListPage<SavedConfig>>("/configs", { query: onPackage(pkg), signal }),
  create: (body: ConfigCreate) => api.post<SavedConfig>("/configs", { body }),
  update: ({ id, body }: { id: string; body: ConfigCreate }) => api.put<SavedConfig>(`/configs/${id}`, { body }),
};

export const perimeterApi = {
  analyze: (body: AnalyzeRequest, signal?: AbortSignal) => api.post<Analysis>("/perimeter/analyze", { body, signal }),
  suggest: (body: { package?: string; min_green: number }) => api.post<Suggestions>("/perimeter/suggest", { body }),
};

export const jobsApi = {
  list: (signal?: AbortSignal) => api.get<ListPage<TrainingJob>>("/training-jobs", { query: { page_size: 100 }, signal }),
  get: (id: string, signal?: AbortSignal) => api.get<TrainingJob>(`/training-jobs/${id}`, { signal }),
  log: (id: string, signal?: AbortSignal) => api.get<{ lines: string[] }>(`/training-jobs/${id}/log`, { query: { lines: 400 }, signal }),
  create: (body: JobCreate) => api.post<TrainingJob>("/training-jobs", { body }),
  cancel: (id: string) => api.post<TrainingJob>(`/training-jobs/${id}/cancel`),
};

export const comparisonsApi = {
  list: (trainingJob?: string, signal?: AbortSignal) =>
    api.get<ListPage<Comparison>>("/comparisons", { query: { page_size: 100, ...(trainingJob ? { training_job: trainingJob } : {}) }, signal }),
  get: (id: string, signal?: AbortSignal) => api.get<Comparison>(`/comparisons/${id}`, { signal }),
  log: (id: string, signal?: AbortSignal) => api.get<{ lines: string[] }>(`/comparisons/${id}/log`, { query: { lines: 400 }, signal }),
  create: ({ jobId, body }: { jobId: string; body: ComparisonCreate }) => api.post<Comparison>(`/training-jobs/${jobId}/comparisons`, { body }),
  cancel: (id: string) => api.post<Comparison>(`/comparisons/${id}/cancel`),
};

const forever = { staleTime: Infinity, gcTime: Infinity } as const;

// a package's network can take a while the first time: the API downloads and parses it once
// `enabled`: false while the page still decides which network to show (the newest SUMA package, by default)
export const useNetworkInfo = (pkg: string | null, enabled = true) =>
  useQuery({ queryKey: [...networkKeys.detail("info"), pkg], queryFn: ({ signal }) => networkApi.info(pkg, signal), enabled, ...forever });
export const useNetworkEdges = (pkg: string | null, enabled = true) =>
  useQuery({ queryKey: [...networkKeys.detail("edges"), pkg], queryFn: ({ signal }) => networkApi.edges(pkg, signal), enabled, ...forever });
export const useNetworkLights = (pkg: string | null, enabled = true) =>
  useQuery({ queryKey: [...networkKeys.detail("lights"), pkg], queryFn: ({ signal }) => networkApi.lights(pkg, signal), enabled, ...forever });
/** The SUMA Data module's packages (newest first); refreshed when the page gets the focus back. */
export const usePackages = () => useQuery({ queryKey: networkKeys.detail("packages"), queryFn: ({ signal }) => networkApi.packages(signal), staleTime: 30_000 });
export const useDemandProfiles = (enabled = true) =>
  useQuery({ queryKey: networkKeys.detail("demand"), queryFn: ({ signal }) => networkApi.demandProfiles(signal), enabled, ...forever });
export const useConfigs = (pkg: string | null) => useQuery({ queryKey: configKeys.list({ pkg }), queryFn: ({ signal }) => configsApi.list(pkg, signal) });

/** The perimeter for a region and the user's light choices. Keeps showing the last result while the next loads. */
export function useAnalysis(request: AnalyzeRequest | null) {
  return useQuery({
    queryKey: perimeterKeys.detail(JSON.stringify(request)),
    queryFn: ({ signal }) => perimeterApi.analyze(request!, signal),
    enabled: request !== null,
    placeholderData: keepPreviousData,
    staleTime: Infinity,
  });
}

/** Polls every 5 s while any job is queued or running. */
export const useJobs = () =>
  useQuery({
    queryKey: jobKeys.lists(),
    queryFn: ({ signal }) => jobsApi.list(signal),
    refetchInterval: (q) => (q.state.data?.items.some((j) => ACTIVE.has(j.status)) ? 5000 : false),
  });

export const useJob = (id: string) =>
  useQuery({
    queryKey: jobKeys.detail(id),
    queryFn: ({ signal }) => jobsApi.get(id, signal),
    refetchInterval: (q) => (q.state.data && ACTIVE.has(q.state.data.status) ? 3000 : false),
  });

export const useJobLog = (id: string, active: boolean) =>
  useQuery({ queryKey: [...jobKeys.detail(id), "log"], queryFn: ({ signal }) => jobsApi.log(id, signal), refetchInterval: active ? 3000 : false });

/** All comparisons, or a training job's. Polls every 5 s while any is queued or running. */
export const useComparisons = (trainingJob?: string) =>
  useQuery({
    queryKey: comparisonKeys.list({ trainingJob: trainingJob ?? null }),
    queryFn: ({ signal }) => comparisonsApi.list(trainingJob, signal),
    refetchInterval: (q) => (q.state.data?.items.some((c) => ACTIVE.has(c.status)) ? 5000 : false),
  });

export const useComparison = (id: string) =>
  useQuery({
    queryKey: comparisonKeys.detail(id),
    queryFn: ({ signal }) => comparisonsApi.get(id, signal),
    refetchInterval: (q) => (q.state.data && ACTIVE.has(q.state.data.status) ? 3000 : false),
  });

export const useComparisonLog = (id: string, active: boolean) =>
  useQuery({ queryKey: [...comparisonKeys.detail(id), "log"], queryFn: ({ signal }) => comparisonsApi.log(id, signal), refetchInterval: active ? 3000 : false });
