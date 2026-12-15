import { QueryClient, type DefaultOptions } from "@tanstack/react-query";

import { EngineUnreachableError } from "./client";

/**
 * Le client React Query de l'app, partagé avec les tests.
 *
 * `networkMode: "always"` : le moteur tourne sur cette machine (127.0.0.1). Par défaut, React
 * Query met lectures et modifications en pause dès que le système se dit hors ligne : sans
 * Wi-Fi, Réglages restait en chargement alors que le moteur répondait.
 */
export function createQueryClient(overrides: DefaultOptions = {}): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 5_000,
        refetchOnWindowFocus: false,
        retry: (failures, error) => error instanceof EngineUnreachableError && failures < 3,
        networkMode: "always",
        ...overrides.queries,
      },
      mutations: { networkMode: "always", ...overrides.mutations },
    },
  });
}
