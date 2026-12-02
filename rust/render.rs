use ab_glyph::{point, Font, FontRef, PxScale, ScaleFont};
use memmap2::Mmap;
use std::cell::OnceCell;
use std::collections::HashMap;
use std::fs::File;
use std::sync::{Arc, OnceLock};

pub const WIDTH: usize = 320;
pub const HEIGHT: usize = 170;
const GW: usize = 16;
pub const LINE: usize = 18;
const RECORD: usize = 5 + GW * LINE;
static ATLAS: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/ui-font.bin"));

pub fn rgb(color: u32) -> u16 {
    (((color >> 19) & 31) << 11 | ((color >> 10) & 63) << 5 | ((color >> 3) & 31)) as u16
}

pub struct Colors {
    pub bg: u16,
    pub panel: u16,
    pub fg: u16,
    pub line: u16,
    pub selected: u16,
    pub accent: u16,
    pub ok: u16,
    pub brand: u16,
    pub dim: u16,
    pub error: u16,
}
impl Colors {
    pub fn new(light: bool) -> Self {
        let colors = if light {
            [
                0xffffff, 0xf0f2f5, 0x202124, 0xa9afb8, 0xdce7f5, 0x1557a0, 0x176b3a, 0x875600,
                0x59636e, 0xb3261e,
            ]
        } else {
            [
                0x25282c, 0x30343a, 0xe8eaed, 0x646b75, 0x414a56, 0x8ab4f8, 0x81c995, 0xfdd663,
                0xaab2bd, 0xf28b82,
            ]
        };
        let [bg, panel, fg, line, selected, accent, ok, brand, dim, error] = colors.map(rgb);
        Self {
            bg,
            panel,
            fg,
            line,
            selected,
            accent,
            ok,
            brand,
            dim,
            error,
        }
    }
}

struct Glyph {
    width: usize,
    mask: [u8; GW * LINE],
}
#[derive(Default)]
pub struct Fonts {
    fallback: OnceCell<Option<FontRef<'static>>>,
    cache: HashMap<char, Arc<Glyph>>,
}

fn system_font() -> Option<FontRef<'static>> {
    static BYTES: OnceLock<Option<Mmap>> = OnceLock::new();
    let bytes = BYTES.get_or_init(|| {
        let file = File::open("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc").ok()?;
        // Debian replaces this system-owned font by rename. The read-only mapping
        // keeps that inode alive for as long as any FontRef borrows its pages.
        unsafe { Mmap::map(&file) }.ok()
    });
    FontRef::try_from_slice_and_index(bytes.as_ref()?, 2).ok()
}

impl Fonts {
    #[cfg(test)]
    pub fn requested_system_font(&self) -> bool {
        self.fallback.get().is_some()
    }
    fn atlas(c: char) -> Option<&'static [u8]> {
        let mut low = 0;
        let mut high = ATLAS.len() / RECORD;
        while low < high {
            let mid = (low + high) / 2;
            let record = &ATLAS[mid * RECORD..(mid + 1) * RECORD];
            match u32::from_le_bytes(record[..4].try_into().unwrap()).cmp(&(c as u32)) {
                std::cmp::Ordering::Equal => return Some(record),
                std::cmp::Ordering::Less => low = mid + 1,
                std::cmp::Ordering::Greater => high = mid,
            }
        }
        None
    }
    fn other(&mut self, c: char) -> Arc<Glyph> {
        if let Some(g) = self.cache.get(&c) {
            return Arc::clone(g);
        }
        let mut glyph = Glyph {
            width: 13,
            mask: [0; GW * LINE],
        };
        if let Some(font) = self.fallback.get_or_init(system_font) {
            let scale = PxScale::from(font.pt_to_px_scale(9.75).map_or(16., |x| x.y));
            let scaled = font.as_scaled(scale);
            let mut source = scaled.scaled_glyph(c);
            glyph.width = scaled.h_advance(source.id).round().clamp(1., 16.) as usize;
            source.position = point(0., 13.);
            if let Some(outline) = font.outline_glyph(source) {
                let bounds = outline.px_bounds();
                outline.draw(|x, y, a| {
                    let x = x as i32 + bounds.min.x as i32;
                    let y = y as i32 + bounds.min.y as i32;
                    if (0..GW as i32).contains(&x) && (0..LINE as i32).contains(&y) {
                        glyph.mask[y as usize * GW + x as usize] = (255. * a) as u8;
                    }
                });
            }
        }
        if !glyph.mask.iter().any(|v| *v != 0) {
            for y in 3..13 {
                for x in 1..11 {
                    if x == 1 || x == 10 || y == 3 || y == 12 {
                        glyph.mask[y * GW + x] = 180;
                    }
                }
            }
        }
        if self.cache.len() >= 768 {
            self.cache.clear();
        }
        let glyph = Arc::new(glyph);
        self.cache.insert(c, Arc::clone(&glyph));
        glyph
    }
    pub fn width(&mut self, c: char) -> usize {
        Self::atlas(c)
            .map(|r| r[4] as usize)
            .unwrap_or_else(|| self.other(c).width)
    }
    pub fn measure(&mut self, text: &str) -> usize {
        text.chars().map(|c| self.width(c)).sum()
    }
    pub fn wrap(&mut self, text: &str, max: usize) -> Vec<String> {
        let mut lines = Vec::new();
        let mut line = String::new();
        let mut width = 0;
        for c in text.chars() {
            if c == '\n' {
                lines.push(std::mem::take(&mut line));
                width = 0;
                continue;
            }
            let advance = self.width(c);
            if width + advance > max {
                lines.push(std::mem::take(&mut line));
                width = 0;
            }
            line.push(c);
            width += advance;
        }
        lines.push(line);
        lines
    }
}

pub struct Canvas {
    pub pixels: Vec<u16>,
    pub fonts: Fonts,
}
impl Canvas {
    pub fn new() -> Self {
        Self {
            pixels: vec![0; WIDTH * HEIGHT],
            fonts: Fonts::default(),
        }
    }
    pub fn rect(&mut self, x: usize, y: usize, w: usize, h: usize, color: u16) {
        if x >= WIDTH || y >= HEIGHT {
            return;
        }
        for yy in y..y.saturating_add(h).min(HEIGHT) {
            self.pixels[yy * WIDTH + x..yy * WIDTH + x.saturating_add(w).min(WIDTH)].fill(color);
        }
    }
    fn mask(&mut self, x: usize, y: usize, mask: &[u8], color: u16, limit: usize) {
        let fg = color as u32;
        for gy in 0..LINE.min(HEIGHT.saturating_sub(y)) {
            for gx in 0..GW.min(limit.saturating_sub(x)).min(WIDTH.saturating_sub(x)) {
                let a = mask[gy * GW + gx] as u32;
                if a == 0 {
                    continue;
                }
                let dest = &mut self.pixels[(y + gy) * WIDTH + x + gx];
                if a == 255 {
                    *dest = color;
                    continue;
                }
                let bg = *dest as u32;
                let mix = |mask: u32, shift: u32| {
                    ((((fg >> shift) & mask) * a + ((bg >> shift) & mask) * (255 - a) + 127) / 255)
                        << shift
                };
                *dest = (mix(31, 11) | mix(63, 5) | mix(31, 0)) as u16;
            }
        }
    }
    pub fn text(&mut self, mut x: usize, y: usize, text: &str, color: u16, right: usize) {
        for c in text.chars() {
            if c == '\n' || x >= right {
                break;
            }
            if let Some(r) = Fonts::atlas(c) {
                if x + r[4] as usize > right {
                    break;
                }
                self.mask(x, y, &r[5..], color, right);
                x += r[4] as usize;
            } else {
                let glyph = self.fonts.other(c);
                if x + glyph.width > right {
                    break;
                }
                self.mask(x, y, &glyph.mask, color, right);
                x += glyph.width;
            }
        }
    }
    pub fn qr(&mut self, x: usize, y: usize, max: usize, qr: &qrcodegen::QrCode) {
        let n = qr.size() as usize;
        let scale = max / (n + 8);
        if scale == 0 {
            return;
        }
        self.rect(x, y, (n + 8) * scale, (n + 8) * scale, 0xffff);
        for row in 0..n {
            for col in 0..n {
                if qr.get_module(col as i32, row as i32) {
                    self.rect(
                        x + (col + 4) * scale,
                        y + (row + 4) * scale,
                        scale,
                        scale,
                        0,
                    );
                }
            }
        }
    }
}
