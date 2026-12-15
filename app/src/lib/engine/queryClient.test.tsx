import { onlineManager } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { SettingsScreen } from "../../features/settings/SettingsScreen";
import { fakeEngine, renderScreen } from "../../test/render";

describe("Sans Internet, le moteur local répond toujours", () => {
  afterEach(() => {
    onlineManager.setOnline(true);
  });

  it("Réglages se charge et enregistre un choix, Wi-Fi coupé", async () => {
    // Ce que fait la fenêtre quand le Wi-Fi est coupé : elle se dit hors ligne.
    onlineManager.setOnline(false);
    const user = userEvent.setup();
    const { client, calls } = fakeEngine((method, path, body) => {
      if (path === "/v1/settings" && method === "PATCH") return [200, body];
      if (path === "/v1/settings") return [200, { reduced_motion: "system" }];
      return [200, []];
    });
    renderScreen(<SettingsScreen />, { client, path: "/?section=apparence" });
    await user.click(await screen.findByRole("radio", { name: /Réduites/ }));
    await waitFor(() => {
      expect(calls).toContainEqual({
        method: "PATCH",
        path: "/v1/settings",
        body: { reduced_motion: "reduce" },
      });
    });
    expect(screen.queryByText(/Lecture du trousseau/)).not.toBeInTheDocument();
  });
});
