import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { RouterProvider } from "react-router";

import { SplashScreen } from "../components/SplashScreen";
import { EngineProvider } from "../lib/engine/EngineProvider";
import { createQueryClient } from "../lib/engine/queryClient";
import { router } from "./router";

const queryClient = createQueryClient();

export function App() {
  const [showSplash, setShowSplash] = useState(true);
  const [splashLive, setSplashLive] = useState(true);

  return (
    <QueryClientProvider client={queryClient}>
      <EngineProvider>
        {showSplash && (
          <SplashScreen
            onLeave={() => {
              setSplashLive(false);
            }}
            onComplete={() => {
              setShowSplash(false);
            }}
          />
        )}
        {/* Pendant le splash, le clavier et les lecteurs restent hors de l'app. */}
        <div inert={splashLive} style={{ height: "100%" }}>
          <RouterProvider router={router} />
        </div>
      </EngineProvider>
    </QueryClientProvider>
  );
}
