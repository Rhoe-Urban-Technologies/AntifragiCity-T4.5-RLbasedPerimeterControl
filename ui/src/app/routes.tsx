// Every route. Pages live in src/routes; the shell in src/app.
// The perimeter page (MapLibre) and the job page (charts) are lazy routes: their heavy dependencies load with them.
// The perimeter page is a full-window map workspace of its own, like SUMA's #/data. Training jobs and comparisons will
// move to SUMA's Run panel: their pages stay reachable by address only (no links) until then.
import type { ComponentType } from "react";
import type { RouteObject } from "react-router";
import { Loader } from "@rhoe/ui";
import { useLocale } from "../i18n";
import { Root, RouteError } from "./Root";
import { Shell } from "./Shell";
import { JobsList } from "../routes/jobs/JobsList";
import { ComparisonsList } from "../routes/comparisons/ComparisonsList";
import { NotFoundPage } from "../routes/errors/ErrorRoutes";

/** A lazy route: the page's chunk, loaded on the first visit. */
const page = (load: () => Promise<ComponentType>) => async () => ({ Component: await load() });

function AppLoading() {
  const { t } = useLocale();
  return (
    <div className="app-loading">
      <Loader variant="pattern" size="lg" label={t.common.loading} />
    </div>
  );
}

export const routes: RouteObject[] = [
  {
    element: <Root />,
    errorElement: <RouteError />,
    children: [
      { index: true, hydrateFallbackElement: <AppLoading />, lazy: page(async () => (await import("../routes/perimeter/PerimeterPage")).PerimeterPage) },
      {
        element: <Shell />,
        hydrateFallbackElement: <AppLoading />,
        children: [
          { path: "jobs", element: <JobsList /> },
          { path: "jobs/:id", lazy: page(async () => (await import("../routes/jobs/JobDetail")).JobDetail) },
          { path: "comparisons", element: <ComparisonsList /> },
          { path: "comparisons/:id", lazy: page(async () => (await import("../routes/comparisons/ComparisonDetail")).ComparisonDetail) },
          { path: "*", element: <NotFoundPage /> },
        ],
      },
    ],
  },
];
