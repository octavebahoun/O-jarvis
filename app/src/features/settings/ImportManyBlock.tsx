import { useId, useMemo, useState } from "react";

import { Button } from "../../components/Button";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { describeError } from "../../lib/engine/client";
import { useBrowserDomains, useImportManyCookies } from "../../lib/engine/queries";
import type { BrowserState } from "../../lib/engine/types";
import { doubleConfirmReason } from "./cookieRisk";
import styles from "./SettingsScreen.module.css";

/* Importer les cookies de plusieurs domaines d'un profil en une validation (#35). */

function plural(n: number, word: string): string {
  return `${n} ${word}${n > 1 ? "s" : ""}`;
}

export function ImportManyBlock({ state, disabled }: { state: BrowserState; disabled: boolean }) {
  const [source, setSource] = useState(state.sources[0]?.id ?? "");
  const [listed, setListed] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [chosen, setChosen] = useState<Set<string>>(new Set());
  const [understood, setUnderstood] = useState(false);
  const sites = useBrowserDomains(listed);
  const importMany = useImportManyCookies();
  const ids = { source: useId(), filter: useId(), understood: useId() };
  const all = useMemo(() => sites.data ?? [], [sites.data]);
  const visible = all.filter((s) => s.domain.includes(filter.trim().toLowerCase()));
  const picked = all.filter((s) => chosen.has(s.domain));
  // Lot risqué : niveau 3, double confirmation (case ci-dessous + fenêtre), vérifiée par le moteur.
  const reason = doubleConfirmReason(all, picked);
  const sensitive = picked.filter((s) => s.sensitive);
  const toggle = (domain: string, on: boolean) => {
    setChosen((current) => {
      const next = new Set(current);
      if (on) next.add(domain);
      else next.delete(domain);
      return next;
    });
    setUnderstood(false);
  };
  const selectAll = () => {
    // Les domaines affichés (le filtre compte) ; les sensibles restent décochés : on les coche
    // un par un, en connaissance.
    const shown = visible.filter((s) => !s.sensitive).map((s) => s.domain);
    setChosen((current) => new Set([...current, ...shown]));
    setUnderstood(false);
  };
  if (state.sources.length === 0) return null;
  return (
    <div className={styles.secret}>
      <div className={styles.secretText}>
        <p className={styles.secretLabel}>Importer plusieurs domaines</p>
        <p className={styles.secretHelp}>
          La liste des domaines de ton profil est lue sans aucune valeur de cookie. Tu coches les
          domaines voulus, puis tu valides une seule fois : chaque domaine est nommé dans la
          confirmation et noté au journal.
        </p>
      </div>
      <div className={styles.blockForm}>
        <label htmlFor={ids.source} className="visually-hidden">
          Profil à lister
        </label>
        <select
          id={ids.source}
          className={`${styles.input} ${styles.select}`}
          value={source}
          disabled={disabled}
          onChange={(e) => {
            setSource(e.target.value);
            setListed(null);
            setChosen(new Set());
          }}
        >
          {state.sources.map((s) => (
            <option key={s.id} value={s.id}>
              {s.label}
            </option>
          ))}
        </select>
        <Button
          size="sm"
          disabled={disabled || !source}
          busy={sites.isFetching}
          onClick={() => {
            setListed(source);
            setChosen(new Set());
            setUnderstood(false);
          }}
        >
          Lister les domaines
        </Button>
      </div>
      {sites.isError && (
        <p className={styles.ko} role="alert">
          {describeError(sites.error)}
        </p>
      )}
      {listed && sites.data && (
        <>
          {all.length === 0 ? (
            <p className={styles.note}>Aucun cookie dans ce profil.</p>
          ) : (
            <>
              <div className={styles.blockForm}>
                <label htmlFor={ids.filter} className="visually-hidden">
                  Filtrer les domaines
                </label>
                <input
                  id={ids.filter}
                  className={styles.input}
                  type="search"
                  spellCheck={false}
                  placeholder="Filtrer (ex. notion)"
                  value={filter}
                  onChange={(e) => {
                    setFilter(e.target.value);
                  }}
                />
                <Button size="sm" variant="ghost" disabled={disabled} onClick={selectAll}>
                  Tout sélectionner
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={disabled || chosen.size === 0}
                  onClick={() => {
                    setChosen(new Set());
                    setUnderstood(false);
                  }}
                >
                  Tout décocher
                </Button>
              </div>
              <ul className={styles.siteList} aria-label="Domaines du profil">
                {visible.map((site) => (
                  <li key={site.domain}>
                    <label className={styles.consent}>
                      <input
                        type="checkbox"
                        checked={chosen.has(site.domain)}
                        disabled={disabled}
                        onChange={(e) => {
                          toggle(site.domain, e.target.checked);
                        }}
                      />
                      <span>
                        {site.domain}{" "}
                        <span className={styles.siteMeta}>· {plural(site.count, "cookie")}</span>
                        {site.sensitive && <span className={styles.toolTag}>sensible</span>}
                      </span>
                    </label>
                  </li>
                ))}
              </ul>
              {chosen.size > 1 && (
                <p className={styles.note} role="status">
                  {plural(chosen.size, "domaine")} choisi{chosen.size > 1 ? "s" : ""} : Jarvis
                  pourra utiliser ta session sur chacun (chaque visite te sera soumise).
                  {sensitive.length > 0 &&
                    ` Dont ${plural(sensitive.length, "domaine")} sensible${sensitive.length > 1 ? "s" : ""} (banque, messagerie ou compte administrateur).`}
                </p>
              )}
              {reason && (
                <label htmlFor={ids.understood} className={styles.consent}>
                  <input
                    id={ids.understood}
                    type="checkbox"
                    checked={understood}
                    disabled={disabled}
                    onChange={(e) => {
                      setUnderstood(e.target.checked);
                    }}
                  />
                  Je comprends : {reason}.
                </label>
              )}
              <ConfirmDialog
                trigger={
                  <Button
                    size="sm"
                    variant="primary"
                    busy={importMany.isPending}
                    disabled={disabled || picked.length === 0 || (reason !== null && !understood)}
                  >
                    Importer la sélection…
                  </Button>
                }
                title={`Importer ${plural(picked.length, "domaine")} ?`}
                description={
                  reason
                    ? `Seconde confirmation : ${reason}. Jarvis pourra utiliser ta session sur chacun.`
                    : "Jarvis pourra utiliser ta session sur chacun de ces domaines ; chaque visite te sera soumise."
                }
                confirmLabel="Importer"
                onConfirm={() => {
                  importMany.mutate(
                    {
                      source: listed,
                      domains: picked.map((s) => s.domain),
                      double_confirm: reason !== null,
                    },
                    {
                      onSuccess: () => {
                        setChosen(new Set());
                        setUnderstood(false);
                      },
                    },
                  );
                }}
              >
                <ul aria-label="Domaines à importer">
                  {picked.map((s) => (
                    <li key={s.domain}>
                      {s.domain}
                      {s.sensitive ? " — sensible" : ""}
                    </li>
                  ))}
                </ul>
              </ConfirmDialog>
            </>
          )}
        </>
      )}
      {importMany.isError && (
        <p className={styles.ko} role="alert">
          {describeError(importMany.error)}
        </p>
      )}
      {importMany.isSuccess && (
        <div role="status">
          <p className={styles.ok}>
            {plural(importMany.data.imported.length, "domaine")} importé
            {importMany.data.imported.length > 1 ? "s" : ""}.
          </p>
          {Object.entries(importMany.data.failed).map(([domain, why]) => (
            <p key={domain} className={styles.ko}>
              {domain} : {why}
            </p>
          ))}
        </div>
      )}
    </div>
  );
}
