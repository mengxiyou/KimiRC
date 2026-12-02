use crate::{
    input::{Input, Key, Stroke},
    render::{HEIGHT, WIDTH},
};
use libloading::Library;
use std::{
    ffi::{c_char, c_int, c_void, CStr},
    io, ptr,
};

type Handle = *mut c_void;
type RendererFn = unsafe extern "C" fn(Handle) -> c_int;
type Destroy = unsafe extern "C" fn(Handle);
#[repr(C, align(8))]
struct RawEvent([u8; 56]);
pub struct Desktop {
    _lib: Library,
    window: Handle,
    renderer: Handle,
    texture: Handle,
    poll: unsafe extern "C" fn(*mut RawEvent) -> c_int,
    update: unsafe extern "C" fn(Handle, *const c_void, *const c_void, c_int) -> c_int,
    clear: RendererFn,
    copy: unsafe extern "C" fn(Handle, Handle, *const c_void, *const c_void) -> c_int,
    present: Destroy,
    free_texture: Destroy,
    free_renderer: Destroy,
    free_window: Destroy,
    quit: unsafe extern "C" fn(),
}
impl Desktop {
    pub fn open() -> io::Result<Self> {
        unsafe {
            let lib = Library::new("libSDL2-2.0.so.0").map_err(io::Error::other)?;
            macro_rules! func {
                ($n:literal,$ty:ty) => {
                    *lib.get::<$ty>(concat!($n, "\0").as_bytes())
                        .map_err(io::Error::other)?
                };
            }
            let init = func!("SDL_Init", unsafe extern "C" fn(u32) -> c_int);
            let quit = func!("SDL_Quit", unsafe extern "C" fn());
            let new_window = func!(
                "SDL_CreateWindow",
                unsafe extern "C" fn(*const c_char, c_int, c_int, c_int, c_int, u32) -> Handle
            );
            let new_renderer = func!(
                "SDL_CreateRenderer",
                unsafe extern "C" fn(Handle, c_int, u32) -> Handle
            );
            let new_texture = func!(
                "SDL_CreateTexture",
                unsafe extern "C" fn(Handle, u32, c_int, c_int, c_int) -> Handle
            );
            let error = func!("SDL_GetError", unsafe extern "C" fn() -> *const c_char);
            let cursor = func!("SDL_ShowCursor", unsafe extern "C" fn(c_int) -> c_int);
            let start_text = func!("SDL_StartTextInput", unsafe extern "C" fn());
            let mut s = Self {
                poll: func!(
                    "SDL_PollEvent",
                    unsafe extern "C" fn(*mut RawEvent) -> c_int
                ),
                update: func!(
                    "SDL_UpdateTexture",
                    unsafe extern "C" fn(Handle, *const c_void, *const c_void, c_int) -> c_int
                ),
                clear: func!("SDL_RenderClear", RendererFn),
                copy: func!(
                    "SDL_RenderCopy",
                    unsafe extern "C" fn(Handle, Handle, *const c_void, *const c_void) -> c_int
                ),
                present: func!("SDL_RenderPresent", Destroy),
                free_texture: func!("SDL_DestroyTexture", Destroy),
                free_renderer: func!("SDL_DestroyRenderer", Destroy),
                free_window: func!("SDL_DestroyWindow", Destroy),
                quit,
                window: ptr::null_mut(),
                renderer: ptr::null_mut(),
                texture: ptr::null_mut(),
                _lib: lib,
            };
            let failed =
                || io::Error::other(CStr::from_ptr(error()).to_string_lossy().into_owned());
            if init(0x20) != 0 {
                return Err(failed());
            }
            s.window = new_window(
                c"KimiRC".as_ptr(),
                0x2fff0000,
                0x2fff0000,
                WIDTH as i32,
                HEIGHT as i32,
                0,
            );
            if s.window.is_null() {
                return Err(failed());
            }
            s.renderer = new_renderer(s.window, -1, 1);
            if s.renderer.is_null() {
                return Err(failed());
            }
            s.texture = new_texture(s.renderer, 0x15151002, 1, WIDTH as i32, HEIGHT as i32);
            if s.texture.is_null() {
                return Err(failed());
            }
            cursor(0);
            start_text();
            Ok(s)
        }
    }
    pub fn paint(&mut self, pixels: &[u16]) -> io::Result<()> {
        unsafe {
            if (self.update)(
                self.texture,
                ptr::null(),
                pixels.as_ptr().cast(),
                (WIDTH * 2) as i32,
            ) != 0
                || (self.clear)(self.renderer) != 0
                || (self.copy)(self.renderer, self.texture, ptr::null(), ptr::null()) != 0
            {
                return Err(io::Error::other("桌面窗口无法绘制"));
            }
            (self.present)(self.renderer);
            Ok(())
        }
    }
    pub fn input(&self, out: &mut Vec<Input>) {
        let mut raw = RawEvent([0; 56]);
        while unsafe { (self.poll)(&mut raw) } != 0 {
            let bytes = &raw.0;
            let int = |i: usize| i32::from_ne_bytes(bytes[i..i + 4].try_into().unwrap());
            match int(0) {
                0x100 => out.push(Input::Quit),
                0x200 if bytes[12] == 13 => out.push(Input::Blur),
                0x303 => {
                    let s = &bytes[12..44];
                    let end = s.iter().position(|b| *b == 0).unwrap_or(s.len());
                    if let Ok(text) = std::str::from_utf8(&s[..end]) {
                        out.push(Input::Text(text.into()));
                    }
                }
                0x401 => {
                    let (x, y) = (int(20), int(24));
                    if x >= 0 && y >= 0 {
                        out.push(Input::Click(x as usize, y as usize));
                    }
                }
                code @ (0x300 | 0x301) => {
                    let modifiers = u16::from_ne_bytes([bytes[24], bytes[25]]);
                    let sym = int(20);
                    let key = match sym {
                        13 | 1073741912 => Key::Enter,
                        27 => Key::Escape,
                        32 => Key::Space,
                        8 => Key::Backspace,
                        127 => Key::Delete,
                        9 => Key::Tab,
                        1073741906 => Key::Up,
                        1073741905 => Key::Down,
                        1073741904 => Key::Left,
                        1073741903 => Key::Right,
                        1073741899 => Key::PageUp,
                        1073741902 => Key::PageDown,
                        1073741898 => Key::Home,
                        1073741901 => Key::End,
                        1073742048 | 1073742052 => Key::Control,
                        1073742049 | 1073742053 => Key::Shift,
                        33..=126 => Key::Char(char::from_u32(sym as u32).unwrap()),
                        _ => continue,
                    };
                    out.push(Input::Key(Stroke {
                        key,
                        down: code == 0x300,
                        repeat: bytes[13] != 0,
                        ctrl: modifiers & 0xc0 != 0,
                    }));
                }
                _ => {}
            }
        }
    }
}
impl Drop for Desktop {
    fn drop(&mut self) {
        unsafe {
            if !self.texture.is_null() {
                (self.free_texture)(self.texture);
            }
            if !self.renderer.is_null() {
                (self.free_renderer)(self.renderer);
            }
            if !self.window.is_null() {
                (self.free_window)(self.window);
            }
            (self.quit)();
        }
    }
}
