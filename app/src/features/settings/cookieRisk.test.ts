import { describe, expect, it } from "vitest";

import type { BrowserSite } from "../../lib/engine/types";
import { BULK, doubleConfirmReason } from "./cookieRisk";

const site = (domain: string, sensitive = false): BrowserSite => ({ domain, count: 1, sensitive });

describe("seconde confirmation d'un import groupé", () => {
  const bank = site("mabanque.bj", true);
  const ordinary = [site("notion.so"), site("wikipedia.org")];
  const all = [bank, ...ordinary];

  it("quelques domaines ordinaires : une seule validation", () => {
    expect(doubleConfirmReason(all, [site("notion.so")])).toBeNull();
  });

  it("un domaine sensible, tous les ordinaires ou trop de domaines : une seconde", () => {
    expect(doubleConfirmReason(all, [bank])).toMatch(/sensibles/);
    expect(doubleConfirmReason(all, ordinary)).toMatch(/tous les domaines ordinaires/);
    const many = Array.from({ length: BULK + 1 }, (_, i) => site(`site${i}.fr`));
    expect(doubleConfirmReason([...many, site("autre.fr")], many)).toMatch(/plus de 10/);
  });
});
