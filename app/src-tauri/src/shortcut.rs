//! Raccourci clavier global « Parler à Jarvis », par le portail GlobalShortcuts.
//!
//! Sous Wayland, une application ne peut pas écouter le clavier des autres fenêtres :
//! elle demande un raccourci au portail du bureau. GNOME affiche une fenêtre de
//! confirmation au premier lancement, où l'utilisateur peut aussi changer la touche.
//!
//! Le portail reconnaît l'app à son lanceur `io.github.octavebahoun.ojarvis.desktop`. Le
//! `.deb` l'installe ; l'AppImage non (« App info not found »). Lancée depuis une AppImage
//! sans lanceur, l'app le dit (état « lanceur_absent ») et propose de l'installer dans
//! `~/.local/share/applications` ; avec ton accord, elle l'écrit puis réessaie (#25).
//! Le lanceur du `.deb` suffit au portail, même pour l'AppImage : le nôtre, qui le
//! masquerait dans le menu, est alors retiré.

use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, Ordering};

use ashpd::desktop::global_shortcuts::{GlobalShortcuts, NewShortcut};
use futures_util::StreamExt;
use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager};

pub const APP_ID: &str = "io.github.octavebahoun.ojarvis";
const SHORTCUT_ID: &str = "parler";
const PREFERRED_TRIGGER: &str = "CTRL+ALT+J";

/// Ce que l'interface affiche dans Réglages : la touche retenue, ou pourquoi il n'y en a pas.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ShortcutStatus {
    pub state: &'static str,
    pub trigger: Option<String>,
    pub error: Option<String>,
}

#[derive(Default)]
pub struct ShortcutState(pub Mutex<ShortcutStatus>);

/// Marque des lanceurs écrits par l'app pour une AppImage (on peut les mettre à jour).
const APPIMAGE_MARK: &str = "X-OJarvis-AppImage=true";
const ICON_NAME: &str = "o-jarvis";
const ICON_PNG: &[u8] = include_bytes!("../icons/128x128.png");

/// Dossier des données de l'utilisateur : `$XDG_DATA_HOME` (absolu), sinon `~/.local/share`.
fn data_home(xdg_data_home: Option<&str>, home: Option<&str>) -> Option<PathBuf> {
    xdg_data_home
        .filter(|d| Path::new(d).is_absolute())
        .map(PathBuf::from)
        .or_else(|| home.map(|h| Path::new(h).join(".local/share")))
}

fn launcher_path(data: &Path) -> PathBuf {
    data.join("applications").join(format!("{APP_ID}.desktop"))
}

/// Dossiers système des lanceurs : `$XDG_DATA_DIRS` (chemins absolus), sinon
/// `/usr/local/share` et `/usr/share` (spécification freedesktop).
fn data_dirs(xdg_data_dirs: Option<&str>) -> Vec<PathBuf> {
    let dirs: Vec<PathBuf> = xdg_data_dirs
        .unwrap_or_default()
        .split(':')
        .filter(|d| Path::new(d).is_absolute())
        .map(PathBuf::from)
        .collect();
    if dirs.is_empty() {
        vec![
            PathBuf::from("/usr/local/share"),
            PathBuf::from("/usr/share"),
        ]
    } else {
        dirs
    }
}

/// Une valeur de type chaîne d'un fichier `.desktop` : barre oblique inverse et caractères
/// de contrôle échappés (une nouvelle ligne ne doit pas ouvrir une autre clé).
fn desktop_string(value: &str) -> String {
    let mut escaped = String::new();
    for c in value.chars() {
        match c {
            '\\' => escaped.push_str("\\\\"),
            '\n' => escaped.push_str("\\n"),
            '\t' => escaped.push_str("\\t"),
            '\r' => escaped.push_str("\\r"),
            _ => escaped.push(c),
        }
    }
    escaped
}

/// Chemin de l'exécutable pour la ligne Exec (spécification freedesktop) : entre
/// guillemets, guillemet, accent grave, dollar et barre oblique inverse précédés d'une
/// barre, pourcent doublé ; puis échappé comme toute chaîne du fichier.
fn exec_quote(path: &str) -> String {
    let mut quoted = String::from("\"");
    for c in path.chars() {
        match c {
            '"' | '`' | '$' | '\\' => {
                quoted.push('\\');
                quoted.push(c);
            }
            '%' => quoted.push_str("%%"),
            _ => quoted.push(c),
        }
    }
    quoted.push('"');
    desktop_string(&quoted)
}

/// Le lanceur d'une AppImage : celui du `.deb`, avec `Exec` vers l'AppImage. `TryExec` :
/// l'AppImage supprimée, le menu ignore ce lanceur au lieu d'en montrer un cassé.
fn appimage_entry(appimage: &str) -> String {
    let exec = format!("Exec={}", exec_quote(appimage));
    let try_exec = format!("TryExec={}", desktop_string(appimage));
    let icon = format!("Icon={ICON_NAME}");
    let lines: [&str; 12] = [
        "[Desktop Entry]",
        "Type=Application",
        "Name=O-jarvis",
        "Comment=Assistant personnel : on lui parle, il se souvient, il agit sous ton contrôle",
        &exec,
        &try_exec,
        &icon,
        "Terminal=false",
        "Categories=Utility;",
        "StartupWMClass=o-jarvis",
        APPIMAGE_MARK,
        "",
    ];
    lines.join("\n")
}

/// Que faire du lanceur pour cette AppImage : rien, le proposer, ou le mettre à jour
/// (l'AppImage a été déplacée ; seulement un lanceur que l'app a écrit elle-même).
#[derive(Debug, PartialEq, Eq)]
enum Launcher {
    Present,
    Missing,
    Moved,
}

fn launcher_state(existing: Option<&str>, appimage: &str) -> Launcher {
    match existing {
        None => Launcher::Missing,
        Some(text) if text.contains(APPIMAGE_MARK) && text != appimage_entry(appimage) => {
            Launcher::Moved
        }
        Some(_) => Launcher::Present,
    }
}

/// Ce que le démarrage fait du lanceur avant d'écouter le portail.
#[derive(Debug, PartialEq, Eq)]
enum Plan {
    /// Le portail trouvera l'app : écouter.
    Listen,
    /// AppImage sans lanceur nulle part : proposer de l'installer (Réglages), sans écouter.
    Offer,
    /// Notre lanceur vise une AppImage déplacée : le réécrire, puis écouter.
    Update,
    /// Le `.deb` a son lanceur : retirer le nôtre, qui le masquerait, puis écouter.
    RemoveOurs,
}

/// `own` : le lanceur du dossier personnel ; `system` : un lanceur dans un dossier système
/// (le `.deb`) ; `appimage` : le chemin de l'AppImage en cours.
fn plan(own: Option<&str>, system: bool, appimage: Option<&str>) -> Plan {
    let ours = own.is_some_and(|text| text.contains(APPIMAGE_MARK));
    if system {
        return if ours { Plan::RemoveOurs } else { Plan::Listen };
    }
    match appimage.map(|path| launcher_state(own, path)) {
        Some(Launcher::Missing) => Plan::Offer,
        Some(Launcher::Moved) => Plan::Update,
        Some(Launcher::Present) | None => Plan::Listen,
    }
}

/// Lancée depuis une AppImage (variable posée par son lanceur) : son chemin.
fn current_appimage() -> Option<String> {
    std::env::var("APPIMAGE")
        .ok()
        .filter(|p| !p.is_empty() && Path::new(p).is_absolute())
}

fn current_data_home() -> Option<PathBuf> {
    let xdg = std::env::var("XDG_DATA_HOME").ok();
    let home = std::env::var("HOME").ok();
    data_home(xdg.as_deref(), home.as_deref())
}

/// Écrit le lanceur (et son icône) pour l'AppImage en cours, puis met à jour la base des
/// lanceurs si `update-desktop-database` existe.
fn write_launcher(appimage: &str) -> std::io::Result<PathBuf> {
    let Some(data) = current_data_home() else {
        return Err(std::io::Error::other("dossier personnel introuvable"));
    };
    let path = launcher_path(&data);
    let folder = data.join("applications");
    std::fs::create_dir_all(&folder)?;
    let icons = data.join("icons/hicolor/128x128/apps");
    std::fs::create_dir_all(&icons)?;
    std::fs::write(icons.join(format!("{ICON_NAME}.png")), ICON_PNG)?;
    std::fs::write(&path, appimage_entry(appimage))?;
    let _ = std::process::Command::new("update-desktop-database")
        .arg(&folder)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status();
    Ok(path)
}

fn set_status(app: &AppHandle, status: ShortcutStatus) {
    if let Some(state) = app.try_state::<ShortcutState>()
        && let Ok(mut current) = state.0.lock()
    {
        *current = status.clone();
    }
    let _ = app.emit("shortcut://etat", status);
}

/// Lance l'écoute en tâche de fond ; un échec n'empêche jamais l'app de démarrer.
pub fn spawn(app: AppHandle) {
    let data = current_data_home();
    let own_path = data.as_deref().map(launcher_path);
    let own = own_path
        .as_ref()
        .and_then(|p| std::fs::read_to_string(p).ok());
    let xdg_data_dirs = std::env::var("XDG_DATA_DIRS").ok();
    let system = data_dirs(xdg_data_dirs.as_deref())
        .iter()
        .filter(|dir| Some(dir.as_path()) != data.as_deref())
        .any(|dir| launcher_path(dir).is_file());
    let appimage = current_appimage();
    match plan(own.as_deref(), system, appimage.as_deref()) {
        Plan::Offer => {
            // Sans lanceur, le portail refuserait (« App info not found ») : on te demande.
            log::info!("AppImage sans lanceur : installation proposée dans Réglages");
            set_status(
                &app,
                ShortcutStatus {
                    state: "lanceur_absent",
                    trigger: None,
                    error: None,
                },
            );
            return;
        }
        Plan::Update => {
            // Lanceur déjà accepté, pour une AppImage déplacée depuis : chemin mis à jour.
            if let Some(appimage) = &appimage
                && let Err(error) = write_launcher(appimage)
            {
                log::warn!("mise à jour du lanceur impossible : {error}");
            }
        }
        Plan::RemoveOurs => {
            if let Some(path) = &own_path {
                match std::fs::remove_file(path) {
                    Ok(()) => log::info!("lanceur de l'AppImage retiré : le .deb a le sien"),
                    Err(error) => log::warn!("lanceur de l'AppImage non retiré : {error}"),
                }
            }
        }
        Plan::Listen => {}
    }
    listen_in_background(app);
}

/// Avec ton accord (bouton de Réglages) : installe le lanceur de l'AppImage, puis réessaie
/// d'enregistrer le raccourci.
#[tauri::command]
pub fn shortcut_install_launcher(app: AppHandle) -> Result<(), String> {
    let appimage = current_appimage().ok_or("O-jarvis ne tourne pas depuis une AppImage.")?;
    let path = write_launcher(&appimage).map_err(|e| format!("lanceur non écrit : {e}"))?;
    log::info!("lanceur installé : {}", path.display());
    listen_in_background(app);
    Ok(())
}

/// Une seule écoute du portail à la fois (le bouton d'installation cliqué deux fois ne
/// double pas la session).
static LISTENING: AtomicBool = AtomicBool::new(false);

/// Vrai pour le premier appelant ; faux tant que l'écoute en cours n'est pas finie.
fn claim(flag: &AtomicBool) -> bool {
    flag.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
        .is_ok()
}

fn listen_in_background(app: AppHandle) {
    if !claim(&LISTENING) {
        log::info!("raccourci global : une écoute est déjà en cours");
        return;
    }
    // Posé avant de rendre la main : l'interface ne le force jamais elle-même, et un
    // « indisponible » arrivé ensuite n'est pas écrasé.
    set_status(
        &app,
        ShortcutStatus {
            state: "demande",
            ..ShortcutStatus::default()
        },
    );
    tauri::async_runtime::spawn(async move {
        if let Err(error) = listen(&app).await {
            log::warn!("raccourci global indisponible : {error}");
            set_status(
                &app,
                ShortcutStatus {
                    state: "indisponible",
                    trigger: None,
                    error: Some(error.to_string()),
                },
            );
        }
        LISTENING.store(false, Ordering::SeqCst);
    });
}

async fn listen(app: &AppHandle) -> ashpd::Result<()> {
    // Hors Flatpak, le portail doit savoir quelle application parle (fichier .desktop).
    if let Ok(app_id) = ashpd::AppID::try_from(APP_ID)
        && let Err(error) = ashpd::register_host_app(app_id).await
    {
        log::info!("enregistrement auprès du portail refusé : {error}");
    }
    let portal = GlobalShortcuts::new().await?;
    let session = portal.create_session(Default::default()).await?;
    let shortcut =
        NewShortcut::new(SHORTCUT_ID, "Parler à Jarvis").preferred_trigger(PREFERRED_TRIGGER);
    let bound = portal
        .bind_shortcuts(&session, &[shortcut], None, Default::default())
        .await?
        .response()?;
    let trigger = bound
        .shortcuts()
        .iter()
        .find(|s| s.id() == SHORTCUT_ID)
        .map(|s| s.trigger_description().to_owned())
        .filter(|t| !t.is_empty());
    log::info!(
        "raccourci global prêt : {}",
        trigger.as_deref().unwrap_or("(à choisir)")
    );
    set_status(
        app,
        ShortcutStatus {
            state: "pret",
            trigger,
            error: None,
        },
    );
    let mut activations = portal.receive_activated().await?;
    while let Some(event) = activations.next().await {
        if event.shortcut_id() == SHORTCUT_ID {
            let _ = app.emit("shortcut://parler", ());
        }
    }
    // La session doit vivre aussi longtemps que l'écoute, sinon le raccourci disparaît.
    drop(session);
    Ok(())
}

#[tauri::command]
pub fn shortcut_status(state: tauri::State<'_, ShortcutState>) -> ShortcutStatus {
    state.0.lock().map(|s| s.clone()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_launcher_goes_to_the_user_data_folder() {
        let data = data_home(None, Some("/home/ana")).unwrap();
        assert_eq!(
            launcher_path(&data),
            PathBuf::from(
                "/home/ana/.local/share/applications/io.github.octavebahoun.ojarvis.desktop"
            )
        );
        assert_eq!(
            data_home(Some("/srv/donnees"), Some("/home/ana")).unwrap(),
            PathBuf::from("/srv/donnees")
        );
        // Un XDG_DATA_HOME relatif est ignoré (spécification freedesktop).
        assert_eq!(
            data_home(Some("relatif"), Some("/home/ana")).unwrap(),
            PathBuf::from("/home/ana/.local/share")
        );
        assert!(data_home(None, None).is_none());
    }

    #[test]
    fn the_appimage_path_is_quoted_for_the_exec_line() {
        assert_eq!(
            exec_quote("/home/ana/Applications/O-jarvis.AppImage"),
            r#""/home/ana/Applications/O-jarvis.AppImage""#
        );
        assert_eq!(exec_quote("/a b/100%.AppImage"), r#""/a b/100%%.AppImage""#);
        assert_eq!(exec_quote(r#"/x/"$y"#), r#""/x/\\"\\$y""#);
        // Une barre dans le chemin : doublée pour Exec, puis encore pour la chaîne.
        assert_eq!(exec_quote(r"/a\b"), r#""/a\\\\b""#);
        // Une nouvelle ligne n'ouvre pas une autre clé.
        assert_eq!(exec_quote("/a\nExec=x"), r#""/a\nExec=x""#);
    }

    #[test]
    fn system_launchers_are_looked_up_in_the_xdg_data_dirs() {
        let default = vec![
            PathBuf::from("/usr/local/share"),
            PathBuf::from("/usr/share"),
        ];
        assert_eq!(data_dirs(None), default);
        assert_eq!(data_dirs(Some("")), default);
        assert_eq!(
            data_dirs(Some("relatif:/opt/share")),
            vec![PathBuf::from("/opt/share")]
        );
    }

    #[test]
    fn the_deb_launcher_is_enough_and_ours_steps_aside() {
        let here = "/home/ana/O-jarvis.AppImage";
        let ours = appimage_entry(here);
        let hand = "[Desktop Entry]\nExec=o-jarvis\n";
        // Le .deb installé : l'AppImage écoute tout de suite, sans rien proposer.
        assert_eq!(plan(None, true, Some(here)), Plan::Listen);
        // Notre lanceur masquerait celui du .deb : retiré, qu'on lance l'un ou l'autre.
        assert_eq!(plan(Some(&ours), true, Some(here)), Plan::RemoveOurs);
        assert_eq!(plan(Some(&ours), true, None), Plan::RemoveOurs);
        // Un lanceur écrit à la main n'est jamais touché.
        assert_eq!(plan(Some(hand), true, None), Plan::Listen);
        // Sans .deb : proposer, mettre à jour ou écouter.
        assert_eq!(plan(None, false, Some(here)), Plan::Offer);
        let old = appimage_entry("/home/ana/Téléchargements/O-jarvis.AppImage");
        assert_eq!(plan(Some(&old), false, Some(here)), Plan::Update);
        assert_eq!(plan(Some(&ours), false, Some(here)), Plan::Listen);
        assert_eq!(plan(None, false, None), Plan::Listen);
    }

    #[test]
    fn only_one_listener_at_a_time() {
        let flag = AtomicBool::new(false);
        assert!(claim(&flag));
        assert!(!claim(&flag));
        flag.store(false, Ordering::SeqCst);
        assert!(claim(&flag));
    }

    #[test]
    fn the_entry_matches_the_deb_launcher() {
        let entry = appimage_entry("/opt/O-jarvis.AppImage");
        assert!(entry.starts_with("[Desktop Entry]\nType=Application\nName=O-jarvis\n"));
        assert!(entry.contains("\nExec=\"/opt/O-jarvis.AppImage\"\n"));
        assert!(entry.contains("\nTryExec=/opt/O-jarvis.AppImage\n"));
        assert!(entry.contains("\nIcon=o-jarvis\n"));
        assert!(entry.contains("\nStartupWMClass=o-jarvis\n"));
        assert!(entry.ends_with("X-OJarvis-AppImage=true\n"));
    }

    #[test]
    fn only_our_own_launcher_is_updated_when_the_appimage_moves() {
        let here = "/home/ana/O-jarvis.AppImage";
        assert_eq!(launcher_state(None, here), Launcher::Missing);
        assert_eq!(
            launcher_state(Some(&appimage_entry(here)), here),
            Launcher::Present
        );
        let old = appimage_entry("/home/ana/Téléchargements/O-jarvis.AppImage");
        assert_eq!(launcher_state(Some(&old), here), Launcher::Moved);
        // Le lanceur du .deb (ou un lanceur écrit à la main) n'est jamais touché.
        let deb = "[Desktop Entry]\nExec=o-jarvis\n";
        assert_eq!(launcher_state(Some(deb), here), Launcher::Present);
    }
}
