import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import type { DataSource, MeData } from "./api/source";
import type { Scenario } from "./scenarios";

interface Ctx {
  source: DataSource;
  scenario?: Scenario;
  data: MeData | null;
  error: unknown;
  /** The clock every decision reads. A scenario fixes it; live reads the wall. */
  now: Date;
  reload: () => Promise<void>;
}

const DataContext = createContext<Ctx | null>(null);

export function DataProvider({ source, scenario, children }: { source: DataSource; scenario?: Scenario; children: ReactNode }) {
  const [data, setData] = useState<MeData | null>(null);
  const [error, setError] = useState<unknown>(null);

  const reload = useCallback(async () => {
    try {
      setData(await source.load());
      setError(null);
    } catch (e) {
      setError(e);
    }
  }, [source]);

  useEffect(() => {
    setData(null);
    void reload();
  }, [reload]);

  const now = useMemo(() => (scenario ? new Date(scenario.now) : new Date()), [scenario, data]);

  return <DataContext.Provider value={{ source, scenario, data, error, now, reload }}>{children}</DataContext.Provider>;
}

export function useMe(): Ctx {
  const ctx = useContext(DataContext);
  if (!ctx) throw new Error("useMe outside DataProvider");
  return ctx;
}

/** For screens that need the data loaded: callers render only once it is. */
export function useMeData(): Ctx & { data: MeData } {
  const ctx = useMe();
  if (!ctx.data) throw new Error("useMeData before load");
  return ctx as Ctx & { data: MeData };
}
