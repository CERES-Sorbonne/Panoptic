use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use tauri::{AppHandle, Emitter, Manager, Url, Webview};

const BACKEND_PORT: u16 = 8000;
const BACKEND_START_TIMEOUT: Duration = Duration::from_secs(120);

struct BackendProcess(Mutex<Option<Child>>);

/// URL of the embedded launcher, saved when the window switches to the backend's UI
struct LauncherUrl(Mutex<Option<Url>>);

/// Zoom of the whole interface, saved in the launcher config
struct Zoom(Mutex<f64>);

const ZOOM_STEP: f64 = 0.1;
const ZOOM_MIN: f64 = 0.5;
const ZOOM_MAX: f64 = 2.0;

#[derive(Clone, serde::Serialize)]
struct LogLine {
    line: String,
    stream: &'static str,
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct SetupStatus {
    backend_running: bool,
    uv_installed: bool,
    venv_exists: bool,
    panoptic_installed: bool,
    installed_version: Option<String>,
    os: &'static str,
    log_path: Option<String>,
    install_dir: Option<String>,
    /// main Panoptic database the backend opens (the chosen one or the default)
    db_path: Option<String>,
    db_is_default: bool,
    /// running backend not spawned by the app (e.g. dev backend): its database cannot be switched
    backend_external: bool,
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct UpdateInfo {
    update_available: bool,
    installed_version: Option<String>,
    latest_version: Option<String>,
    latest_is_dev: bool,
}

#[derive(serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct PackageVersions {
    installed: Option<String>,
    /// newest first, pre-releases included
    available: Vec<String>,
}

#[derive(serde::Deserialize)]
struct OutdatedEntry {
    name: String,
    version: String,
    latest_version: String,
}

fn home_dir() -> Result<PathBuf, String> {
    dirs::home_dir().ok_or_else(|| "could not resolve home directory".to_string())
}

fn launcher_config_dir() -> Result<PathBuf, String> {
    let dir = dirs::config_dir().ok_or_else(|| "could not resolve config directory".to_string())?;
    Ok(dir.join("panoptic"))
}

/// File persisting the user's chosen install directory (e.g. ~/.config/panoptic/install_dir)
fn install_dir_config_path() -> Result<PathBuf, String> {
    Ok(launcher_config_dir()?.join("install_dir"))
}

/// Flag file: when present, development pre-releases are not offered as updates
fn skip_dev_updates_path() -> Result<PathBuf, String> {
    Ok(launcher_config_dir()?.join("skip_dev_updates"))
}

/// File persisting the main database chosen by the user (absent = backend default)
fn db_path_config_path() -> Result<PathBuf, String> {
    Ok(launcher_config_dir()?.join("db_path"))
}

/// Same default as the backend (panoptic.main.get_db_path)
fn default_db_path() -> Result<PathBuf, String> {
    Ok(home_dir()?.join(".panoptic").join("panoptic.db"))
}

fn zoom_config_path() -> Result<PathBuf, String> {
    Ok(launcher_config_dir()?.join("zoom"))
}

fn saved_zoom() -> f64 {
    zoom_config_path()
        .ok()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| s.trim().parse::<f64>().ok())
        .filter(|z| z.is_finite())
        .map_or(1.0, |z| z.clamp(ZOOM_MIN, ZOOM_MAX))
}

fn chosen_db_path() -> Option<PathBuf> {
    let content = std::fs::read_to_string(db_path_config_path().ok()?).ok()?;
    let path = content.trim();
    (!path.is_empty()).then(|| PathBuf::from(path))
}

fn dev_updates_skipped() -> bool {
    skip_dev_updates_path().map(|p| p.exists()).unwrap_or(false)
}

fn panoptic_dir() -> Result<PathBuf, String> {
    if let Ok(config) = install_dir_config_path() {
        if let Ok(content) = std::fs::read_to_string(&config) {
            let path = content.trim();
            if !path.is_empty() {
                return Ok(PathBuf::from(path));
            }
        }
    }
    Ok(home_dir()?.join("panoptic"))
}

fn venv_dir() -> Result<PathBuf, String> {
    Ok(panoptic_dir()?.join(".venv"))
}

fn local_bin() -> Result<PathBuf, String> {
    Ok(home_dir()?.join(".local").join("bin"))
}

/// Absolute path to uv if it exists in ~/.local/bin, otherwise rely on PATH.
fn uv_bin() -> PathBuf {
    let name = if cfg!(windows) { "uv.exe" } else { "uv" };
    if let Ok(bin) = local_bin() {
        let path = bin.join(name);
        if path.exists() {
            return path;
        }
    }
    PathBuf::from(name)
}

fn backend_log_path() -> Result<PathBuf, String> {
    Ok(panoptic_dir()?.join("panoptic.log"))
}

/// Fresh log file for this session; the previous one is kept as panoptic.log.old
fn create_backend_log_file() -> Result<std::fs::File, String> {
    let path = backend_log_path()?;
    if path.exists() {
        let _ = std::fs::rename(&path, path.with_extension("log.old"));
    }
    std::fs::File::create(&path).map_err(|e| format!("failed to create {}: {e}", path.display()))
}

fn panoptic_bin() -> Result<PathBuf, String> {
    let venv = venv_dir()?;
    let path = if cfg!(windows) {
        venv.join("Scripts").join("panoptic.exe")
    } else {
        venv.join("bin").join("panoptic")
    };
    Ok(path)
}

fn new_command(program: impl AsRef<std::ffi::OsStr>) -> Command {
    #[allow(unused_mut)]
    let mut cmd = Command::new(program);
    // the venv's python must use its own stdlib: an inherited PYTHONHOME/PYTHONPATH
    // (set e.g. by an AppImage runtime or the user's shell) breaks its startup
    cmd.env_remove("PYTHONHOME").env_remove("PYTHONPATH");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd
}

/// uv may live in ~/.local/bin without being on PATH (fresh install).
fn prepend_local_bin(cmd: &mut Command) {
    let Ok(bin) = local_bin() else { return };
    let path = std::env::var_os("PATH").unwrap_or_default();
    let mut paths = vec![bin];
    paths.extend(std::env::split_paths(&path));
    if let Ok(new_path) = std::env::join_paths(paths) {
        cmd.env("PATH", new_path);
    }
}

/// Command `uv <args>` running in ~/panoptic (where the .venv lives).
fn uv_command(args: &[&str]) -> Result<Command, String> {
    let mut cmd = new_command(uv_bin());
    cmd.args(args).current_dir(panoptic_dir()?);
    // uv targets $VIRTUAL_ENV over ./.venv: an env inherited from the user's shell
    // would receive the install instead of ours
    cmd.env("VIRTUAL_ENV", venv_dir()?).env_remove("CONDA_PREFIX");
    prepend_local_bin(&mut cmd);
    Ok(cmd)
}

fn spawn_log_reader(
    app: AppHandle,
    event: &'static str,
    stream: &'static str,
    file: Option<std::sync::Arc<Mutex<std::fs::File>>>,
    reader: impl std::io::Read + Send + 'static,
) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        use std::io::Write;
        for line in BufReader::new(reader).lines().map_while(Result::ok) {
            if let Some(file) = &file {
                if let Ok(mut file) = file.lock() {
                    let _ = writeln!(file, "{line}");
                }
            }
            if event == "backend-log" {
                eprintln!("[backend] {line}");
            }
            let _ = app.emit(event, LogLine { line, stream });
        }
    })
}

/// Run a command to completion, streaming stdout/stderr lines to the frontend.
fn run_streamed(app: &AppHandle, mut cmd: Command, event: &'static str) -> Result<(), String> {
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to run {:?}: {e}", cmd.get_program()))?;
    let readers: Vec<_> = [
        child.stdout.take().map(|out| spawn_log_reader(app.clone(), event, "stdout", None, out)),
        child.stderr.take().map(|err| spawn_log_reader(app.clone(), event, "stderr", None, err)),
    ]
    .into_iter()
    .flatten()
    .collect();
    let status = child.wait().map_err(|e| e.to_string())?;
    for reader in readers {
        let _ = reader.join();
    }
    if status.success() {
        Ok(())
    } else {
        Err(format!("command exited with status {status}"))
    }
}

fn port_open(port: u16) -> bool {
    let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    std::net::TcpStream::connect_timeout(&addr, Duration::from_millis(400)).is_ok()
}

/// Older uv lack `--torch-backend` and can leave a broken cache on Windows
const MIN_UV_VERSION: (u64, u64, u64) = (0, 9, 0);

fn parse_uv_version(output: &str) -> Option<(u64, u64, u64)> {
    let mut parts = output.split_whitespace().nth(1)?.split('.').map(|p| p.parse::<u64>().ok());
    Some((parts.next()??, parts.next()??, parts.next().flatten().unwrap_or(0)))
}

/// A uv recent enough is reachable; otherwise the launcher installs astral's uv in ~/.local/bin
fn uv_available() -> bool {
    let mut cmd = new_command(uv_bin());
    prepend_local_bin(&mut cmd);
    cmd.arg("--version")
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| parse_uv_version(&String::from_utf8_lossy(&o.stdout)))
        .is_some_and(|version| version >= MIN_UV_VERSION)
}

fn installed_package_version(package: &str) -> Option<String> {
    let output = uv_command(&["pip", "show", package]).ok()?.output().ok()?;
    if !output.status.success() {
        return None;
    }
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .find_map(|l| l.strip_prefix("Version:").map(|v| v.trim().to_string()))
}

fn installed_panoptic_version() -> Option<String> {
    installed_package_version("panoptic")
}

fn backend_owned(app: &AppHandle) -> bool {
    app.try_state::<BackendProcess>()
        .map(|state| state.0.lock().unwrap().is_some())
        .unwrap_or(false)
}

#[tauri::command]
async fn check_status(app: AppHandle) -> Result<SetupStatus, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let venv_exists = venv_dir()?.is_dir();
        let installed_version = if venv_exists { installed_panoptic_version() } else { None };
        let backend_running = port_open(BACKEND_PORT);
        let chosen_db = chosen_db_path();
        Ok(SetupStatus {
            backend_running,
            uv_installed: uv_available(),
            venv_exists,
            panoptic_installed: installed_version.is_some(),
            installed_version,
            os: std::env::consts::OS,
            log_path: backend_log_path().ok().map(|p| p.display().to_string()),
            install_dir: panoptic_dir().ok().map(|p| p.display().to_string()),
            db_is_default: chosen_db.is_none(),
            db_path: chosen_db
                .or_else(|| default_db_path().ok())
                .map(|p| p.display().to_string()),
            backend_external: backend_running && !backend_owned(&app),
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

fn is_prerelease(version: &str) -> bool {
    version.chars().any(|c| c.is_ascii_alphabetic())
}

/// Versions available on PyPI via the venv's `pip index versions`, newest first
/// (the only pip/uv interface that can also list pre-releases for one package).
fn available_versions(package: &str, include_pre: bool) -> Option<Vec<String>> {
    let pip = venv_dir().ok()?.join(if cfg!(windows) { "Scripts/pip.exe" } else { "bin/pip" });
    let mut cmd = new_command(pip);
    cmd.args(["index", "versions", package, "--disable-pip-version-check"]);
    if include_pre {
        cmd.arg("--pre");
    }
    cmd.current_dir(panoptic_dir().ok()?);
    let output = cmd.output().ok()?;
    if !output.status.success() {
        return None;
    }
    // "Available versions: 0.4.2, 0.4.2.dev3, 0.4.1, ..."
    String::from_utf8_lossy(&output.stdout)
        .lines()
        .find_map(|l| l.strip_prefix("Available versions:").map(str::trim))
        .map(|versions| {
            versions
                .split(',')
                .map(|v| v.trim().to_string())
                .filter(|v| !v.is_empty())
                .collect()
        })
}


/// Only the packages the launcher lets the user pin
fn check_pinnable(package: &str) -> Result<(), String> {
    match package {
        "panoptic" | "panopticml" => Ok(()),
        _ => Err(format!("unsupported package {package}")),
    }
}

/// `package==version` requirement, rejecting anything that is not a plain PEP 440 version
fn pinned_requirement(package: &str, version: &str) -> Result<String, String> {
    let valid = !version.is_empty()
        && version
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '+' | '!' | '-' | '_'));
    if !valid {
        return Err(format!("invalid version {version:?} for {package}"));
    }
    Ok(format!("{package}=={version}"))
}

#[tauri::command]
async fn list_versions(package: String) -> Result<PackageVersions, String> {
    check_pinnable(&package)?;
    tauri::async_runtime::spawn_blocking(move || {
        let available = available_versions(&package, true)
            .ok_or_else(|| format!("could not list the versions of {package} on PyPI"))?;
        Ok(PackageVersions {
            installed: installed_package_version(&package),
            available,
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn check_update() -> Result<UpdateInfo, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let installed = installed_panoptic_version();
        let include_pre = !dev_updates_skipped();
        // all versions (pre-releases too) so the installed one can be located even if it is a dev
        let versions = available_versions("panoptic", true);
        let latest = versions.as_ref().and_then(|vs| {
            vs.iter().find(|v| include_pre || !is_prerelease(v)).cloned()
        });
        if let (Some(installed), Some(latest), Some(versions)) = (&installed, latest, &versions) {
            // newest first: offer only a version above the installed one. An installed version
            // missing from PyPI is a local build (editable dev install): never replace it
            let pos = |v: &str| versions.iter().position(|x| x == v);
            let update_available = match (pos(installed), pos(&latest)) {
                (Some(i), Some(l)) => l < i,
                _ => false,
            };
            return Ok(UpdateInfo {
                update_available,
                latest_is_dev: is_prerelease(&latest),
                installed_version: Some(installed.clone()),
                latest_version: Some(latest),
            });
        }
        // fallback: same detection as the install scripts (stable versions only)
        let output = uv_command(&["pip", "list", "--outdated", "--format", "json"])?
            .output()
            .map_err(|e| e.to_string())?;
        let stdout = String::from_utf8_lossy(&output.stdout);
        let panoptic = serde_json::from_str::<Vec<OutdatedEntry>>(&stdout)
            .ok()
            .and_then(|entries| entries.into_iter().find(|e| e.name == "panoptic"));
        Ok(UpdateInfo {
            update_available: panoptic.is_some(),
            installed_version: panoptic.as_ref().map(|e| e.version.clone()).or(installed),
            latest_version: panoptic.map(|e| e.latest_version),
            latest_is_dev: false,
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn set_skip_dev_updates() -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(|| {
        let path = skip_dev_updates_path()?;
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        std::fs::write(&path, b"").map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn install_uv(app: AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let mut cmd = if cfg!(windows) {
            let mut cmd = new_command("powershell");
            cmd.args([
                "-ExecutionPolicy",
                "ByPass",
                "-c",
                "irm https://astral.sh/uv/install.ps1 | iex",
            ]);
            cmd
        } else {
            let mut cmd = new_command("sh");
            cmd.args(["-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"]);
            cmd
        };
        cmd.current_dir(home_dir()?);
        run_streamed(&app, cmd, "install-log")?;
        if !uv_available() {
            return Err("no recent enough uv was found after installation".to_string());
        }
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn create_venv(app: AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        std::fs::create_dir_all(panoptic_dir()?).map_err(|e| e.to_string())?;
        if !venv_dir()?.exists() {
            run_streamed(&app, uv_command(&["venv", "--python", "3.12"])?, "install-log")?;
        }
        // like the install scripts, make sure pip exists in the venv on every launch
        run_streamed(&app, uv_command(&["pip", "install", "pip"])?, "install-log")
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn install_panoptic(
    app: AppHandle,
    gpu_mode: String,
    panoptic_version: Option<String>,
    panopticml_version: Option<String>,
) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let panoptic = match &panoptic_version {
            Some(v) => pinned_requirement("panoptic", v)?,
            None => "panoptic".to_string(),
        };
        let panopticml = panopticml_version
            .as_deref()
            .map(|v| pinned_requirement("panopticml", v))
            .transpose()?;
        // best effort: an old uv lacks --torch-backend, and a uv not installed by
        // astral's installer cannot self-update (the error stays in the install log)
        let _ = run_streamed(&app, uv_command(&["self", "update"])?, "install-log");
        run_streamed(&app, uv_command(&["pip", "install", &panoptic])?, "install-log")?;
        match gpu_mode.as_str() {
            "cuda" => run_streamed(
                &app,
                uv_command(&["pip", "install", "torch", "torchvision", "--torch-backend=auto"])?,
                "install-log",
            )?,
            "cpu" => run_streamed(
                &app,
                uv_command(&[
                    "pip",
                    "install",
                    "torch",
                    "torchvision",
                    "--index-url",
                    "https://download.pytorch.org/whl/cpu",
                ])?,
                "install-log",
            )?,
            // "default" (macOS): let panoptic pull the standard torch wheels
            _ => {}
        }
        let mut plugins = new_command(panoptic_bin()?);
        plugins.args(["plugins", "add", "vision"]).current_dir(panoptic_dir()?);
        run_streamed(&app, plugins, "install-log")?;
        // pinned after `plugins add`, which always pulls the latest panopticml (`pip install -U`)
        if let Some(panopticml) = panopticml {
            run_streamed(&app, uv_command(&["pip", "install", &panopticml])?, "install-log")?;
        }
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Install explicit versions on an existing install (hidden "versions" option of the launcher)
#[tauri::command]
async fn install_versions(
    app: AppHandle,
    panoptic_version: Option<String>,
    panopticml_version: Option<String>,
) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        for (package, version) in [("panoptic", panoptic_version), ("panopticml", panopticml_version)] {
            if let Some(version) = version {
                let requirement = pinned_requirement(package, &version)?;
                run_streamed(&app, uv_command(&["pip", "install", &requirement])?, "install-log")?;
            }
        }
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn update_panoptic(app: AppHandle, version: Option<String>) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        // pin the offered version explicitly: `-U panoptic` alone would skip pre-releases
        let cmd = match &version {
            Some(v) => uv_command(&["pip", "install", &format!("panoptic=={v}")])?,
            None => uv_command(&["pip", "install", "-U", "panoptic"])?,
        };
        run_streamed(&app, cmd, "install-log")
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn launch_backend(app: AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        if port_open(BACKEND_PORT) {
            // already running (e.g. dev backend) — nothing to launch, nothing to kill later
            return Ok(());
        }
        let bin = panoptic_bin()?;
        if !bin.exists() {
            return Err(format!("panoptic executable not found at {}", bin.display()));
        }
        let mut cmd = new_command(&bin);
        cmd.env("PANOPTIC_REMOTE", "1")
            // released versions default to port 8000: pin the port the embedded UI is built for
            .env("PANOPTIC_PORT", BACKEND_PORT.to_string())
            // lets the backend stop itself if we die without running the exit handler (macOS)
            .env("PANOPTIC_PARENT_PID", std::process::id().to_string())
            .current_dir(panoptic_dir()?)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        if let Some(db) = chosen_db_path() {
            cmd.env("PANOPTIC_DB", db);
        }
        #[cfg(target_os = "linux")]
        {
            use std::os::unix::process::CommandExt;
            // if the app dies without running the exit handler (crash, SIGKILL),
            // let the kernel kill the backend with it
            unsafe {
                cmd.pre_exec(|| {
                    libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL);
                    Ok(())
                });
            }
        }
        // PDEATHSIG fires when the spawning *thread* dies, so spawn from a dedicated
        // thread kept alive for the whole app lifetime (never from the ephemeral
        // tokio blocking pool, which would SIGKILL the backend seconds later)
        let (tx, rx) = std::sync::mpsc::channel();
        std::thread::spawn(move || {
            let spawned = cmd.spawn();
            let parent_must_stay = spawned.is_ok();
            let _ = tx.send(spawned);
            while parent_must_stay {
                std::thread::park();
            }
        });
        let mut child = rx
            .recv()
            .map_err(|e| e.to_string())?
            .map_err(|e| format!("failed to start backend: {e}"))?;
        let log_file = create_backend_log_file()
            .ok()
            .map(|f| std::sync::Arc::new(Mutex::new(f)));
        if let Some(out) = child.stdout.take() {
            spawn_log_reader(app.clone(), "backend-log", "stdout", log_file.clone(), out);
        }
        if let Some(err) = child.stderr.take() {
            spawn_log_reader(app.clone(), "backend-log", "stderr", log_file, err);
        }
        let state = app.state::<BackendProcess>();
        *state.0.lock().unwrap() = Some(child);

        let start = Instant::now();
        loop {
            if port_open(BACKEND_PORT) {
                return Ok(());
            }
            {
                let mut guard = state.0.lock().unwrap();
                if let Some(child) = guard.as_mut() {
                    if let Ok(Some(status)) = child.try_wait() {
                        guard.take();
                        return Err(format!("backend exited early with status {status}"));
                    }
                }
            }
            if start.elapsed() > BACKEND_START_TIMEOUT {
                // leave the child running: logs stay visible and a retry re-checks the port
                return Err(format!(
                    "backend did not answer on port {BACKEND_PORT} within {}s",
                    BACKEND_START_TIMEOUT.as_secs()
                ));
            }
            std::thread::sleep(Duration::from_millis(500));
        }
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn set_install_dir(path: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let dir = PathBuf::from(path.trim());
        if !dir.is_absolute() {
            return Err("install directory must be an absolute path".to_string());
        }
        std::fs::create_dir_all(&dir)
            .map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
        let config = install_dir_config_path()?;
        if let Some(parent) = config.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        std::fs::write(&config, dir.to_string_lossy().as_bytes()).map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Choose the main database (None = back to the default) and stop the backend we spawned:
/// the UI then reloads and the launcher starts a backend on the new database.
#[tauri::command]
async fn switch_db(app: AppHandle, path: Option<String>) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        if port_open(BACKEND_PORT) && !backend_owned(&app) {
            return Err("the running backend was not started by the app: its database cannot be switched".to_string());
        }
        let config = db_path_config_path()?;
        match path.as_deref().map(str::trim).filter(|p| !p.is_empty()) {
            Some(path) => {
                let db = PathBuf::from(path);
                if !db.is_absolute() {
                    return Err("database path must be absolute".to_string());
                }
                if db.is_dir() {
                    return Err(format!("{} is a folder, not a database file", db.display()));
                }
                if let Some(parent) = config.parent() {
                    std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
                }
                std::fs::write(&config, db.to_string_lossy().as_bytes()).map_err(|e| e.to_string())?;
            }
            None => {
                if config.exists() {
                    std::fs::remove_file(&config).map_err(|e| e.to_string())?;
                }
            }
        }
        kill_backend(&app);
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

/// Show the UI served by the backend, so it always matches the installed panoptic version
#[tauri::command]
fn open_backend_ui(webview: Webview, launcher: tauri::State<LauncherUrl>) -> Result<(), String> {
    let backend = Url::parse(&format!("http://localhost:{BACKEND_PORT}/")).map_err(|e| e.to_string())?;
    *launcher.0.lock().unwrap() = Some(webview.url().map_err(|e| e.to_string())?);
    webview.navigate(backend).map_err(|e| e.to_string())
}

/// Back to the embedded launcher (e.g. after switching the database)
#[tauri::command]
fn show_launcher(webview: Webview, launcher: tauri::State<LauncherUrl>) -> Result<(), String> {
    let url = launcher.0.lock().unwrap().clone().ok_or("launcher URL unknown")?;
    webview.navigate(url).map_err(|e| e.to_string())
}

/// "in", "out", "reset", or "apply" (re-apply the saved level after a page load). Returns the level.
#[tauri::command]
fn zoom(webview: Webview, state: tauri::State<Zoom>, action: String) -> Result<f64, String> {
    let mut level = state.0.lock().unwrap();
    let new_level = match action.as_str() {
        "in" => *level + ZOOM_STEP,
        "out" => *level - ZOOM_STEP,
        "reset" => 1.0,
        "apply" => *level,
        _ => return Err(format!("unknown zoom action {action:?}")),
    };
    let new_level = ((new_level * 100.0).round() / 100.0).clamp(ZOOM_MIN, ZOOM_MAX);
    webview.set_zoom(new_level).map_err(|e| e.to_string())?;
    if new_level != *level {
        *level = new_level;
        let path = zoom_config_path()?;
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        std::fs::write(&path, new_level.to_string()).map_err(|e| e.to_string())?;
    }
    Ok(new_level)
}

#[tauri::command]
fn frontend_log(message: String) {
    eprintln!("[webview] {message}");
}

#[tauri::command]
async fn stop_backend(app: AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        kill_backend(&app);
        Ok(())
    })
    .await
    .map_err(|e| e.to_string())?
}

fn kill_backend(app: &AppHandle) {
    // only kills a backend we spawned ourselves (state is None otherwise)
    // NOTE Windows contingency: if orphaned python children ever survive this,
    // switch to `taskkill /PID <pid> /T /F` to kill the whole tree.
    if let Some(state) = app.try_state::<BackendProcess>() {
        if let Some(mut child) = state.0.lock().unwrap().take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(
            tauri::plugin::Builder::<tauri::Wry>::new("zoom-hotkeys")
                .js_init_script(include_str!("zoom.js"))
                .build(),
        )
        .manage(BackendProcess(Mutex::new(None)))
        .manage(LauncherUrl(Mutex::new(None)))
        .manage(Zoom(Mutex::new(saved_zoom())))
        .invoke_handler(tauri::generate_handler![
            check_status,
            check_update,
            install_uv,
            create_venv,
            install_panoptic,
            update_panoptic,
            list_versions,
            install_versions,
            launch_backend,
            stop_backend,
            set_install_dir,
            set_skip_dev_updates,
            switch_db,
            open_backend_ui,
            show_launcher,
            zoom,
            frontend_log
        ])
        .setup(|app| {
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            if matches!(
                event,
                tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit
            ) {
                kill_backend(app_handle);
            }
        });
}
