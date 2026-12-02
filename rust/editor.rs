use crate::render::Fonts;
use libloading::Library;
use std::{
    collections::HashMap,
    ffi::{c_char, c_void, CStr, CString},
    path::Path,
    ptr,
};
type Handle = *mut c_void;
type Release = unsafe extern "C" fn(Handle);

pub struct Pinyin {
    _lib: Library,
    context: Handle,
    instance: Handle,
    free: Release,
    fini: Release,
    reset: unsafe extern "C" fn(Handle) -> bool,
    parse: unsafe extern "C" fn(Handle, *const c_char) -> usize,
    guess: unsafe extern "C" fn(Handle) -> bool,
    guess_candidates: unsafe extern "C" fn(Handle, usize, u32) -> bool,
    count_fn: unsafe extern "C" fn(Handle, *mut u32) -> bool,
    get: unsafe extern "C" fn(Handle, u32, *mut Handle) -> bool,
    value: unsafe extern "C" fn(Handle, Handle, *mut *const c_char) -> bool,
    choose_fn: unsafe extern "C" fn(Handle, usize, Handle) -> i32,
    pub raw: String,
    parsed: usize,
    pub count: usize,
    cache: HashMap<usize, String>,
    pub page: usize,
    starts: Vec<usize>,
}
impl Pinyin {
    pub fn open() -> Result<Self, String> {
        unsafe {
            let lib = Library::new("libpinyin.so.15").map_err(|_| "缺少 libpinyin 拼音词库")?;
            macro_rules! get {
                ($name:literal,$ty:ty) => {
                    *lib.get::<$ty>(concat!("pinyin_", $name, "\0").as_bytes())
                        .map_err(|_| "无法初始化拼音输入")?
                };
            }
            let init = get!(
                "init",
                unsafe extern "C" fn(*const c_char, *const c_char) -> Handle
            );
            let load = get!(
                "load_phrase_library",
                unsafe extern "C" fn(Handle, u8) -> bool
            );
            let alloc = get!("alloc_instance", unsafe extern "C" fn(Handle) -> Handle);
            let mut p = Self {
                context: ptr::null_mut(),
                instance: ptr::null_mut(),
                free: get!("free_instance", Release),
                fini: get!("fini", Release),
                reset: get!("reset", unsafe extern "C" fn(Handle) -> bool),
                parse: get!(
                    "parse_more_full_pinyins",
                    unsafe extern "C" fn(Handle, *const c_char) -> usize
                ),
                guess: get!("guess_sentence", unsafe extern "C" fn(Handle) -> bool),
                guess_candidates: get!(
                    "guess_candidates",
                    unsafe extern "C" fn(Handle, usize, u32) -> bool
                ),
                count_fn: get!(
                    "get_n_candidate",
                    unsafe extern "C" fn(Handle, *mut u32) -> bool
                ),
                get: get!(
                    "get_candidate",
                    unsafe extern "C" fn(Handle, u32, *mut Handle) -> bool
                ),
                value: get!(
                    "get_candidate_string",
                    unsafe extern "C" fn(Handle, Handle, *mut *const c_char) -> bool
                ),
                choose_fn: get!(
                    "choose_candidate",
                    unsafe extern "C" fn(Handle, usize, Handle) -> i32
                ),
                _lib: lib,
                raw: String::new(),
                parsed: 0,
                count: 0,
                cache: HashMap::new(),
                page: 0,
                starts: vec![0],
            };
            let dir = [
                "/usr/lib/aarch64-linux-gnu/libpinyin/data",
                "/usr/lib/x86_64-linux-gnu/libpinyin/data",
                "/usr/lib/libpinyin/data",
            ]
            .iter()
            .find(|d| Path::new(d).join("table.conf").is_file())
            .ok_or("缺少 libpinyin 拼音词库")?;
            let name = CString::new(*dir).unwrap();
            p.context = init(name.as_ptr(), ptr::null());
            if p.context.is_null() {
                return Err("无法初始化拼音词库".into());
            }
            load(p.context, 1);
            load(p.context, 3);
            p.instance = alloc(p.context);
            if p.instance.is_null() {
                return Err("无法初始化拼音输入".into());
            }
            Ok(p)
        }
    }
    pub fn update(&mut self, s: String) {
        if s.len() > 48 || !s.bytes().all(|b| b.is_ascii_lowercase() || b == b'\'') {
            return;
        }
        self.raw = s;
        self.cache.clear();
        self.starts = vec![0];
        self.page = 0;
        self.count = 0;
        self.parsed = 0;
        unsafe {
            (self.reset)(self.instance);
            if self.raw.is_empty() {
                return;
            }
            self.parsed = (self.parse)(
                self.instance,
                CString::new(self.raw.as_str()).unwrap().as_ptr(),
            );
            if self.parsed == 0 {
                return;
            }
            (self.guess)(self.instance);
            (self.guess_candidates)(self.instance, 0, 2 | 4 | 8 | 16);
            let mut n = 0;
            (self.count_fn)(self.instance, &mut n);
            self.count = n as usize;
        }
        for i in 0..self.count.min(30) {
            let _ = self.word(i);
        }
    }
    fn candidate(&self, i: usize) -> Option<Handle> {
        if i >= self.count {
            return None;
        }
        let mut p = ptr::null_mut();
        unsafe { ((self.get)(self.instance, i as u32, &mut p) && !p.is_null()).then_some(p) }
    }
    fn word(&mut self, i: usize) -> String {
        if let Some(s) = self.cache.get(&i) {
            return s.clone();
        }
        let Some(p) = self.candidate(i) else {
            return String::new();
        };
        let mut text = ptr::null();
        let s = unsafe {
            if !(self.value)(self.instance, p, &mut text) || text.is_null() {
                String::new()
            } else {
                CStr::from_ptr(text).to_string_lossy().into_owned()
            }
        };
        self.cache.insert(i, s.clone());
        s
    }
    pub fn current(&mut self, fonts: &mut Fonts) -> (usize, Vec<String>) {
        let start = self.starts[self.page];
        let mut words = Vec::new();
        let mut width = fonts.measure("◀  ▶") + 4;
        for i in start..self.count.min(start + 10) {
            let word = self.word(i);
            let label = format!("{} {}", (i - start + 1) % 10, word);
            let w = fonts.measure(&label) + 7;
            if !words.is_empty() && width + w > 312 {
                break;
            }
            width += w;
            words.push(label);
        }
        (start, words)
    }
    pub fn change_page(&mut self, next: bool, fonts: &mut Fonts) {
        if !next {
            self.page = self.page.saturating_sub(1);
            return;
        }
        let (start, words) = self.current(fonts);
        let end = start + words.len();
        if end >= self.count || end == start {
            return;
        }
        if self.page + 1 == self.starts.len() {
            self.starts.push(end);
        }
        self.page += 1;
    }
    pub fn select(&mut self, index: usize, fonts: &mut Fonts) -> String {
        let (start, words) = self.current(fonts);
        if index >= words.len() {
            return String::new();
        }
        let i = start + index;
        let Some(p) = self.candidate(i) else {
            return String::new();
        };
        let word = self.word(i);
        let n = unsafe { (self.choose_fn)(self.instance, 0, p) };
        if n <= 0 || n as usize > self.parsed || self.parsed > self.raw.len() {
            return String::new();
        }
        self.update(self.raw[n as usize..].trim_start_matches('\'').into());
        word
    }
}
impl Drop for Pinyin {
    fn drop(&mut self) {
        unsafe {
            if !self.instance.is_null() {
                (self.free)(self.instance);
            }
            if !self.context.is_null() {
                (self.fini)(self.context);
            }
        }
    }
}

#[derive(Default)]
pub struct Editor {
    pub body: String,
    pub cursor: usize,
    pub active: bool,
    pub ime: Option<Pinyin>,
}
impl Editor {
    pub fn set(&mut self, s: String) {
        self.cursor = s.len();
        self.body = s;
        if let Some(ime) = &mut self.ime {
            ime.update(String::new());
        }
    }
    pub fn insert(&mut self, s: &str) {
        let room = 8192usize.saturating_sub(self.body.chars().count());
        let value: String = s
            .chars()
            .filter(|c| !crate::text::disallowed(*c))
            .take(room)
            .collect();
        self.body.insert_str(self.cursor, &value);
        self.cursor += value.len();
    }
    pub fn left(&mut self) {
        if let Some((i, _)) = self.body[..self.cursor].char_indices().next_back() {
            self.cursor = i;
        }
    }
    pub fn right(&mut self) {
        if let Some(c) = self.body[self.cursor..].chars().next() {
            self.cursor += c.len_utf8();
        }
    }
    pub fn erase(&mut self, back: bool) {
        if back {
            let end = self.cursor;
            self.left();
            self.body.replace_range(self.cursor..end, "");
        } else if let Some(c) = self.body[self.cursor..].chars().next() {
            self.body
                .replace_range(self.cursor..self.cursor + c.len_utf8(), "");
        }
    }
    pub fn raw(&self) -> &str {
        self.ime.as_ref().map(|p| p.raw.as_str()).unwrap_or("")
    }
    pub fn toggle(&mut self) -> Result<(), String> {
        if !self.active && self.ime.is_none() {
            self.ime = Some(Pinyin::open()?);
        }
        self.literal();
        self.active = !self.active;
        Ok(())
    }
    pub fn literal(&mut self) {
        if let Some(p) = &mut self.ime {
            let s = p.raw.clone();
            p.update(String::new());
            self.insert(&s);
        }
    }
    pub fn letter(&mut self, c: char) -> Result<bool, String> {
        if !self.active || !(c.is_ascii_lowercase() || c == '\'' && !self.raw().is_empty()) {
            return Ok(false);
        }
        if self.ime.is_none() {
            self.ime = Some(Pinyin::open()?);
        }
        let p = self.ime.as_mut().unwrap();
        if p.raw.len() < 48 {
            p.update(format!("{}{c}", p.raw));
        }
        Ok(true)
    }
    pub fn choose(&mut self, n: usize, fonts: &mut Fonts) {
        if let Some(p) = &mut self.ime {
            let word = p.select(n, fonts);
            self.insert(&word);
        }
    }
}
