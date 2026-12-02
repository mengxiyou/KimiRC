use crate::input::{Input, Keyboard};
use crate::render::{HEIGHT, WIDTH};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read},
    os::fd::AsRawFd,
    os::unix::fs::{FileExt, FileTypeExt, MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
};

fn invalid() -> io::Error {
    io::Error::other("未找到匹配的 320×170 RGB565 内屏")
}

fn internal_card() -> io::Result<PathBuf> {
    let alias = Path::new("/dev/dri/cardputer-zero-internal");
    if let Ok(card) = alias.canonicalize() {
        return Ok(card);
    }
    for entry in fs::read_dir("/sys/class/drm")?.flatten() {
        let name = entry.file_name();
        let name = name.to_string_lossy();
        if !name.contains("-SPI-") {
            continue;
        }
        let path = entry.path();
        if fs::read_to_string(path.join("status"))
            .unwrap_or_default()
            .trim()
            == "connected"
            && fs::read_to_string(path.join("modes"))
                .unwrap_or_default()
                .lines()
                .any(|s| s == "320x170")
        {
            return Ok(Path::new("/dev/dri").join(name.split('-').next().ok_or_else(invalid)?));
        }
    }
    Err(invalid())
}

fn framebuffer() -> io::Result<File> {
    let card = internal_card()?;
    let device = Path::new("/sys/class/drm")
        .join(card.file_name().ok_or_else(invalid)?)
        .join("device")
        .canonicalize()?;
    let preferred = std::env::var_os("APPLAUNCH_LINUX_FBDEV_DEVICE")
        .map(PathBuf::from)
        .map(|p| p.canonicalize())
        .transpose()?;
    for fb in fs::read_dir("/sys/class/graphics")?.flatten() {
        let sys = fb.path();
        let dev = Path::new("/dev").join(fb.file_name());
        if preferred.as_ref().is_some_and(|p| p != &dev)
            || sys.join("device").canonicalize().ok().as_ref() != Some(&device)
        {
            continue;
        }
        if fs::read_to_string(sys.join("stride"))?.trim() != (WIDTH * 2).to_string() {
            continue;
        }
        let f = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_NOFOLLOW)
            .open(dev)?;
        let meta = f.metadata()?;
        if !meta.file_type().is_char_device()
            || fs::read_to_string(sys.join("dev"))?.trim()
                != format!("{}:{}", libc::major(meta.rdev()), libc::minor(meta.rdev()))
        {
            return Err(invalid());
        }
        let mut geometry = [0u32; 40];
        if unsafe { libc::ioctl(f.as_raw_fd(), 0x4600, geometry.as_mut_ptr()) } < 0 {
            return Err(io::Error::last_os_error());
        }
        if geometry[..17] != [320, 170, 320, 170, 0, 0, 16, 0, 11, 5, 0, 5, 6, 0, 0, 5, 0] {
            return Err(invalid());
        }
        return Ok(f);
    }
    Err(invalid())
}

pub struct Panel {
    fb: File,
    key: File,
    keyboard: Keyboard,
    latest: Vec<u8>,
    partial: Vec<u8>,
}
impl Panel {
    pub fn open() -> io::Result<Self> {
        let fb = framebuffer()?;
        let key_path = std::env::var_os("APPLAUNCH_LINUX_KEYBOARD_DEVICE")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("/dev/input/cardputer-zero-internal"));
        let key = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK)
            .open(key_path)?;
        if !key.metadata()?.file_type().is_char_device() {
            return Err(io::Error::other("内置键盘节点无效"));
        }
        Ok(Self::new(fb, key))
    }
    pub fn simulated(dir: &Path) -> io::Result<Self> {
        let fb = OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_NOFOLLOW)
            .open(dir.join("panel.rgb565"))?;
        let key = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NONBLOCK | libc::O_NOFOLLOW)
            .open(dir.join("keyboard"))?;
        if !fb.metadata()?.is_file()
            || fb.metadata()?.len() != (WIDTH * HEIGHT * 2) as u64
            || !key.metadata()?.file_type().is_fifo()
        {
            return Err(io::Error::other("模拟器需要定长画面文件与按键管道"));
        }
        Ok(Self::new(fb, key))
    }
    fn new(fb: File, key: File) -> Self {
        Self {
            fb,
            key,
            keyboard: Keyboard::default(),
            latest: Vec::new(),
            partial: Vec::new(),
        }
    }
    pub fn paint(&mut self, pixels: &[u16]) -> io::Result<()> {
        let bytes = unsafe {
            std::slice::from_raw_parts(pixels.as_ptr().cast::<u8>(), std::mem::size_of_val(pixels))
        };
        self.fb.write_all_at(bytes, 0)?;
        self.latest.clear();
        self.latest.extend_from_slice(bytes);
        Ok(())
    }
    pub fn input(&mut self, out: &mut Vec<Input>) -> io::Result<()> {
        let mut buffer = [0u8; 24 * 32];
        loop {
            match self.key.read(&mut buffer) {
                Ok(0) => break,
                Ok(n) => self.partial.extend_from_slice(&buffer[..n]),
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            }
            if self.partial.len() >= 24 * 128 {
                break;
            }
        }
        let used = self.partial.len() / 24 * 24;
        for event in self.partial[..used].chunks_exact(24) {
            if u16::from_ne_bytes([event[16], event[17]]) == 1 {
                let code = u16::from_ne_bytes([event[18], event[19]]);
                let val = i32::from_ne_bytes(event[20..24].try_into().unwrap());
                if let Some(key) = self.keyboard.decode(code, val) {
                    out.push(Input::Key(key));
                }
            }
        }
        self.partial.drain(..used);
        Ok(())
    }
    pub fn wait(&self, ms: i32) {
        let mut poll = libc::pollfd {
            fd: self.key.as_raw_fd(),
            events: libc::POLLIN,
            revents: 0,
        };
        unsafe {
            libc::poll(&mut poll, 1, ms);
        }
    }
}
impl Drop for Panel {
    fn drop(&mut self) {
        if self.latest.is_empty() {
            return;
        }
        let mut current = vec![0; self.latest.len()];
        if self.fb.read_exact_at(&mut current, 0).is_ok() && current == self.latest {
            current.fill(0);
            let _ = self.fb.write_all_at(&current, 0);
        }
    }
}
