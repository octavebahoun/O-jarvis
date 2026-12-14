import { useId, useState } from "react";

import { Button } from "../../components/Button";
import { installShortcutLauncher, useShortcutStore } from "../../lib/desktop";
import { describeError } from "../../lib/engine/client";
import {
  useCartesiaVoices,
  useEdgeVoices,
  usePreferences,
  useUpdatePreferences,
  useVoiceDevices,
  useVoiceStatus,
} from "../../lib/engine/queries";
import type { Preferences, VoiceStatus } from "../../lib/engine/types";
import { Choice, PreferenceSwitch } from "./PreferenceControls";
import styles from "./SettingsScreen.module.css";
import voiceStyles from "./VoiceSection.module.css";

const STATE_LABEL: Record<VoiceStatus["state"], string> = {
  off: "Coupée",
  starting: "Préparation…",
  idle: "À l'écoute de « Hey Jarvis »",
  listening: "J'écoute",
  thinking: "Je réfléchis",
  speaking: "Je parle",
  error: "Indisponible",
};

const MODEL_LABEL: Record<string, string> = {
  reveil: "Mot de réveil",
  transcription: "Transcription (Whisper)",
};

function statusTone(status: VoiceStatus): "ok" | "down" | "idle" {
  if (status.error || status.state === "error") return "down";
  if (status.state === "off" || status.state === "starting") return "idle";
  return "ok";
}

function VoiceState() {
  const status = useVoiceStatus();
  const preferences = usePreferences();
  if (!status.data?.state) return null;
  const data = status.data;
  const voice = preferences.data?.voice_engine === "cartesia" ? "Cartesia" : "Edge";
  const transcription = preferences.data?.voice_stt === "cartesia" ? "Cartesia" : "Groq";
  const models = Object.entries(data.models)
    .map(([key, value]) => `${MODEL_LABEL[key] ?? key} : ${value}`)
    .join(" · ");
  return (
    <div className={voiceStyles.voiceStatus} data-tone={statusTone(data)} role="status">
      <span className={voiceStyles.voiceDot} aria-hidden="true" />
      <div className={voiceStyles.voiceStatusText}>
        <p className={voiceStyles.voiceStatusTitle}>{STATE_LABEL[data.state]}</p>
        {data.error && <p className={styles.radioHint}>{data.error}</p>}
        {models && <p className={styles.radioHint}>{models}</p>}
        <p className={styles.radioHint}>
          {data.echo_cancel
            ? "Annulation d'écho active : tu peux couper Jarvis en parlant."
            : "Sans annulation d'écho : redis « Hey Jarvis » pour couper Jarvis."}
          {data.last_latency_ms !== null &&
            ` Dernière réponse parlée en ${(data.last_latency_ms / 1000).toFixed(1).replace(".", ",")} s.`}
        </p>
        {data.tts_fallback && (
          <p className={styles.radioHint}>Voix de secours utilisée : {voice} ne répondait pas.</p>
        )}
        {data.stt_fallback && (
          <p className={styles.radioHint}>
            Transcription sur ton PC utilisée : {transcription} ne répondait pas.
          </p>
        )}
        <ShortcutLine />
      </div>
    </div>
  );
}

function ShortcutLine() {
  const status = useShortcutStore((s) => s.status);
  const [installing, setInstalling] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  if (status.state === "lanceur_absent")
    return (
      <div className={styles.radioHint}>
        <p>
          Raccourci global : l&apos;AppImage n&apos;a pas encore de lanceur dans le menu des
          applications, et Ubuntu en a besoin pour Ctrl+Alt+J. Avec ton accord, Jarvis
          l&apos;installe dans ~/.local/share/applications puis réessaie.
        </p>
        <Button
          size="sm"
          busy={installing}
          onClick={() => {
            setInstalling(true);
            setFailure(null);
            installShortcutLauncher()
              .catch((error: unknown) => {
                setFailure(String(error));
              })
              .finally(() => {
                setInstalling(false);
              });
          }}
        >
          Installer le lanceur
        </Button>
        {failure && (
          <p className={styles.ko} role="alert">
            {failure}
          </p>
        )}
      </div>
    );
  const text =
    status.state === "pret"
      ? `Raccourci global : ${status.trigger ?? "à choisir dans les réglages d'Ubuntu"}.`
      : status.state === "demande"
        ? "Raccourci global : en attente de ta confirmation (fenêtre d'Ubuntu)."
        : status.state === "indisponible"
          ? "Raccourci global indisponible ; le bouton micro de l'accueil fonctionne."
          : null;
  return text ? <p className={styles.radioHint}>{text}</p> : null;
}

function DeviceSelect({
  name,
  label,
  options,
}: {
  name: "voice_input_device" | "voice_output_device" | "voice_name" | "voice_edge";
  label: string;
  options: { value: string; label: string }[];
}) {
  const preferences = usePreferences();
  const update = useUpdatePreferences();
  const id = useId();
  const value = preferences.data?.[name] ?? "";
  const known = options.some((o) => o.value === value);
  return (
    <div className={styles.routingRow}>
      <label htmlFor={id} className={styles.routingLabel}>
        <span>{label}</span>
      </label>
      <select
        id={id}
        className={`${styles.input} ${styles.select}`}
        value={value}
        disabled={!preferences.data || update.isPending}
        onChange={(event) => {
          const next = event.target.value;
          const change: Partial<Preferences> =
            name === "voice_name" || name === "voice_edge"
              ? { [name]: next }
              : { [name]: next || null };
          update.mutate(change);
        }}
      >
        {name !== "voice_name" && name !== "voice_edge" && (
          <option value="">Par défaut du système</option>
        )}
        {!known && value && <option value={value}>{value}</option>}
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </div>
  );
}

function voiceOptions(voices: { id: string; name: string; description: string }[]) {
  return voices.map((v) => ({
    value: v.id,
    label: v.description ? `${v.name} — ${v.description}` : v.name,
  }));
}

export function VoiceSection() {
  const preferences = usePreferences();
  const enabled = preferences.data?.voice_enabled ?? false;
  const cartesia = preferences.data?.voice_engine === "cartesia";
  const devices = useVoiceDevices(enabled);
  const cartesiaVoices = useCartesiaVoices(enabled && cartesia);
  const edgeVoices = useEdgeVoices(enabled && !cartesia);
  const voices = cartesia ? cartesiaVoices : edgeVoices;
  return (
    <>
      <VoiceState />
      <PreferenceSwitch
        name="voice_enabled"
        label="Parler à Jarvis"
        hint="« Hey Jarvis » est reconnu sur ta machine : aucun son n'en sort avant."
      />
      {enabled && (
        <>
          <Choice
            name="wake_sensitivity"
            label="Sensibilité du mot de réveil"
            options={[
              { value: "basse", label: "Basse", hint: "Moins de faux réveils." },
              {
                value: "normale",
                label: "Normale",
                hint: "Un doute est vérifié par transcription locale.",
              },
              { value: "haute", label: "Haute", hint: "Pour une voix lointaine ou un accent." },
            ]}
          />
          <Choice
            name="voice_stt"
            label="Transcription"
            options={[
              {
                value: "local",
                label: "Sur ton PC (Whisper)",
                hint: "Gratuite, sans clé ni limite, même hors ligne. Environ une seconde par phrase.",
              },
              {
                value: "groq",
                label: "Groq (en ligne)",
                hint: "Whisper large-v3, plus rapide et plus juste, avec ta clé Groq. L'offre gratuite coupe au-delà de 20 phrases par minute : ton PC prend alors le relais.",
              },
              {
                value: "cartesia",
                label: "Cartesia (en ligne)",
                hint: "En direct, mais il devine la langue seul et peut entendre de l'anglais.",
              },
            ]}
          />
          <Choice
            name="voice_engine"
            label="Voix de Jarvis"
            options={[
              {
                value: "edge",
                label: "Edge (en ligne)",
                hint: "Gratuite, sans clé, dix voix françaises, rien ne calcule sur ton PC. Le texte des réponses part chez Microsoft.",
              },
              {
                value: "cartesia",
                label: "Cartesia (en ligne)",
                hint: "Avec ta clé Cartesia. Edge prend le relais s'il ne répond pas.",
              },
            ]}
          />
          <p className={styles.radioHint}>
            Sans Internet, Jarvis parle avec espeak-ng, la voix du système : robotique, mais
            toujours là.
          </p>
          {voices.data && voices.data.length > 0 && (
            <DeviceSelect
              name={cartesia ? "voice_name" : "voice_edge"}
              label="Timbre"
              options={voiceOptions(voices.data)}
            />
          )}
          {devices.data && (
            <>
              <DeviceSelect
                name="voice_input_device"
                label="Micro"
                options={devices.data.inputs.map((d) => ({ value: d.name, label: d.label }))}
              />
              <DeviceSelect
                name="voice_output_device"
                label="Haut-parleur"
                options={devices.data.outputs.map((d) => ({ value: d.name, label: d.label }))}
              />
            </>
          )}
          {devices.isError && (
            <p className={styles.ko} role="alert">
              {describeError(devices.error)}
            </p>
          )}
          <PreferenceSwitch
            name="voice_follow_up"
            label="Continuer sans redire « Hey Jarvis »"
            hint="Après une réponse, Jarvis écoute encore six secondes."
          />
          <PreferenceSwitch
            name="voice_barge_in"
            label="Couper Jarvis en parlant"
            hint="Avec l'annulation d'écho ou un casque."
          />
          <PreferenceSwitch
            name="voice_headset"
            label="J'utilise un casque"
            hint="Jarvis ne peut pas s'entendre : la coupure à la voix reste possible."
          />
        </>
      )}
    </>
  );
}
