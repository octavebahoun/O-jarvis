import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { getCurrentWindow } from "@tauri-apps/api/window";
import { disable, enable, isEnabled } from "@tauri-apps/plugin-autostart";
import {
  isPermissionGranted,
  requestPermission,
  sendNotification,
} from "@tauri-apps/plugin-notification";
import { create } from "zustand";

import { runtime } from "./engine/connection";
import { uiLog } from "./log";

export interface ShortcutStatus {
  state: "inconnu" | "demande" | "pret" | "indisponible" | "lanceur_absent";
  trigger: string | null;
  error: string | null;
}

/** État du raccourci global, tenu par la coque (portail GlobalShortcuts). */
export const useShortcutStore = create<{ status: ShortcutStatus }>(() => ({
  status: { state: "inconnu", trigger: null, error: null },
}));

/**
 * Écoute le raccourci global de la coque. `onTalk` est appelé à chaque appui.
 * Hors de l'app de bureau (navigateur, tests), rien n'est branché.
 */
export async function watchShortcut(onTalk: () => void): Promise<UnlistenFn> {
  if (runtime !== "tauri") return () => undefined;
  const stops = await Promise.all([
    listen("shortcut://parler", () => {
      onTalk();
    }),
    listen<ShortcutStatus>("shortcut://etat", (event) => {
      useShortcutStore.setState({ status: event.payload });
    }),
  ]);
  try {
    const status = await invoke<ShortcutStatus>("shortcut_status");
    useShortcutStore.setState({ status });
  } catch (error) {
    uiLog("warn", `état du raccourci illisible : ${String(error)}`);
  }
  return () => {
    for (const stop of stops) stop();
  };
}

/**
 * AppImage sans lanceur (#25) : avec ton accord, la coque l'installe dans
 * ~/.local/share/applications puis réessaie d'enregistrer le raccourci. L'état suivant
 * (« demande », puis « pret » ou « indisponible ») arrive par ses événements, dans
 * l'ordre : il n'est jamais forcé ici, où il pourrait en écraser un plus récent.
 */
export async function installShortcutLauncher(): Promise<void> {
  if (runtime !== "tauri") return;
  await invoke("shortcut_install_launcher");
}

let permission: boolean | null = null;

/** Notification du bureau, seulement si la fenêtre n'est pas déjà sous les yeux. */
export async function notifyDesktop(title: string, body: string): Promise<void> {
  if (runtime !== "tauri" || (document.hasFocus() && !document.hidden)) return;
  try {
    permission ??= (await isPermissionGranted()) || (await requestPermission()) === "granted";
    if (permission) sendNotification({ title, body });
  } catch (error) {
    uiLog("warn", `notification impossible : ${String(error)}`);
  }
}

/** Démarrage à l'ouverture de session : seulement dans l'app installée (sinon `null`). */
export async function autostartEnabled(): Promise<boolean | null> {
  if (runtime !== "tauri") return null;
  try {
    return await isEnabled();
  } catch (error) {
    uiLog("warn", `démarrage automatique illisible : ${String(error)}`);
    return null;
  }
}

export async function setAutostart(on: boolean): Promise<void> {
  if (runtime !== "tauri") return;
  await (on ? enable() : disable());
}

/** Jarvis se met de côté (#48) : sa fenêtre est réduite pour que l'application où il va
 * cliquer repasse devant. Le moteur attend de revoir l'élément avant de cliquer. */
export async function stepAside(): Promise<void> {
  if (runtime !== "tauri") return;
  try {
    await getCurrentWindow().minimize();
  } catch (error) {
    uiLog("warn", `réduction de la fenêtre impossible : ${String(error)}`);
  }
}
