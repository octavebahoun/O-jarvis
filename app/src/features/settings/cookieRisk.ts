import type { BrowserSite } from "../../lib/engine/types";

/** Plus de domaines que cela d'un coup : seconde confirmation (`BULK` du moteur). */
export const BULK = 10;

/**
 * Pourquoi ce lot demande une seconde confirmation, ou null. Les règles du moteur
 * (`import_level`), qui les vérifie de son côté : « Tout sélectionner » laisse les sensibles
 * décochés, mais prendre tous les domaines ordinaires reste un import en masse.
 */
export function doubleConfirmReason(all: BrowserSite[], picked: BrowserSite[]): string | null {
  if (picked.some((s) => s.sensitive)) return "la sélection contient des domaines sensibles";
  if (picked.length > BULK) return `plus de ${BULK} domaines d'un coup`;
  const chosen = new Set(picked.map((s) => s.domain));
  const ordinary = all.filter((s) => !s.sensitive);
  if (ordinary.length > 1 && ordinary.every((s) => chosen.has(s.domain))) {
    return "ce sont tous les domaines ordinaires de ce profil";
  }
  return null;
}
