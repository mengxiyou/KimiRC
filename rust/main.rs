mod api;
mod conversation;
mod desktop;
mod directories;
mod editor;
mod input;
mod live;
mod options;
mod panel;
mod render;
mod service;
mod store;
#[cfg(test)]
mod tests;
mod text;
mod ui;
mod voice;

use std::{
    fs::{File, OpenOptions},
    io::{self, Write},
    os::fd::AsRawFd,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::PathBuf,
    time::{Duration, Instant},
};

struct Trace {
    start: Instant,
    log: Option<File>,
}
impl Trace {
    fn mark(&mut self, stage: &'static str) {
        let mut ts = libc::timespec {
            tv_sec: 0,
            tv_nsec: 0,
        };
        unsafe {
            libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts);
        }
        let msg = format!(
            "[startup] stage={stage} boot_s={:.6} elapsed_s={:.6}\n",
            ts.tv_sec as f64 + ts.tv_nsec as f64 / 1e9,
            self.start.elapsed().as_secs_f64()
        );
        let _ = io::stderr().write_all(msg.as_bytes());
        if let Some(f) = &mut self.log {
            let _ = f.write_all(msg.as_bytes());
        }
    }
}
fn panel_lock() -> io::Result<File> {
    let uid = unsafe { libc::getuid() };
    let runtime = std::env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(format!("/run/user/{uid}")));
    let info = runtime.metadata()?;
    if !runtime.is_absolute() || !info.is_dir() || info.uid() != uid {
        return Err(io::Error::other("用户运行目录无效"));
    }
    let path = runtime.join("kimi-remote.lock");
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(path)?;
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return Err(io::Error::other("KimiRC 已在运行"));
    }
    Ok(file)
}
enum Surface {
    Panel(panel::Panel),
    Desktop(desktop::Desktop),
}
impl Surface {
    fn paint(&mut self, p: &[u16]) -> io::Result<()> {
        match self {
            Self::Panel(x) => x.paint(p),
            Self::Desktop(x) => x.paint(p),
        }
    }
    fn input(&mut self, e: &mut Vec<input::Input>) -> io::Result<()> {
        match self {
            Self::Panel(x) => x.input(e),
            Self::Desktop(x) => {
                x.input(e);
                Ok(())
            }
        }
    }
    fn wait(&self) {
        match self {
            Self::Panel(p) => p.wait(40),
            Self::Desktop(_) => std::thread::sleep(Duration::from_millis(16)),
        }
    }
}
extern "C" fn stop(_: libc::c_int) {
    STOP.store(true, std::sync::atomic::Ordering::Relaxed);
}
static STOP: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
fn run() -> Result<(), Box<dyn std::error::Error>> {
    let start = Instant::now();
    let mut args = std::env::args().skip(1);
    if let Some(mode) = std::env::args()
        .nth(1)
        .filter(|s| matches!(s.as_str(), "--pulse-record" | "--pulse-play"))
    {
        let result = voice::pulse::stream(mode == "--pulse-record");
        std::process::exit(result.err().unwrap_or(0));
    }
    let mut demo = false;
    let mut desktop = false;
    let mut simulated = None;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--demo" => demo = true,
            "--desktop" => desktop = true,
            "--from-launcher" | "--fullscreen" => {}
            "--simulate-panel" => {
                simulated = Some(PathBuf::from(args.next().ok_or("缺少模拟目录")?));
            }
            "--version" => {
                println!("KimiRC {}", env!("CARGO_PKG_VERSION"));
                return Ok(());
            }
            "--help" | "-h" => {
                println!("kimi-remote [--from-launcher | --desktop] [--demo]");
                return Ok(());
            }
            _ => return Err("未知启动参数".into()),
        }
    }
    if desktop && simulated.is_some() {
        return Err("显示入口冲突".into());
    }
    unsafe {
        libc::signal(libc::SIGTERM, stop as *const () as libc::sighandler_t);
        libc::signal(libc::SIGINT, stop as *const () as libc::sighandler_t);
    }
    let _lock = if desktop { None } else { Some(panel_lock()?) };
    let config = store::config()?;
    let mut trace = Trace {
        start,
        log: if desktop {
            None
        } else {
            store::directory("XDG_CACHE_HOME", ".cache")
                .ok()
                .and_then(|p| {
                    let file = p.join("device.log");
                    if file
                        .symlink_metadata()
                        .is_ok_and(|m| m.is_file() && m.len() > 1024 * 1024)
                    {
                        let _ = std::fs::rename(&file, p.join("device.previous.log"));
                    }
                    OpenOptions::new()
                        .create(true)
                        .append(true)
                        .mode(0o600)
                        .custom_flags(libc::O_NOFOLLOW)
                        .open(file)
                        .ok()
                })
        },
    };
    trace.mark("exec_entry");
    let mut surface = if let Some(path) = simulated {
        Surface::Panel(panel::Panel::simulated(&path)?)
    } else if desktop {
        Surface::Desktop(desktop::Desktop::open()?)
    } else {
        Surface::Panel(panel::Panel::open()?)
    };
    let mut prefs = store::Preferences::load(config.join("preferences.json"));
    prefs.memory_only = demo;
    let saved = config.join("native-auth.json").is_file();
    let mut app = ui::Ui::new(prefs, demo, desktop, saved);
    app.paint();
    surface.paint(&app.fonts.pixels)?;
    trace.mark("panel_frame_written");
    trace.mark("input_ready");
    let mut service = service::Service::start(config, demo);
    app.boot(&service);
    let mut events = Vec::new();
    let mut input_seen = false;
    while !app.quit && !STOP.load(std::sync::atomic::Ordering::Relaxed) {
        surface.input(&mut events)?;
        let pressed = !events.is_empty();
        for e in events.drain(..) {
            app.input(&service, e);
        }
        while let Ok(reply) = service.rx.try_recv() {
            app.reply(reply, &service);
        }
        app.tick(&service);
        if app.dirty {
            app.paint();
            surface.paint(&app.fonts.pixels)?;
            if pressed && !input_seen {
                trace.mark("first_input_painted");
                input_seen = true;
            }
            if let Some(stage) = app.trace.take() {
                trace.mark(stage);
            }
        }
        if !app.quit {
            surface.wait();
        }
    }
    drop(surface);
    drop(app);
    drop(service);
    Ok(())
}
fn main() {
    if let Err(e) = run() {
        eprintln!("KimiRC: {e}");
        std::process::exit(1);
    }
}
