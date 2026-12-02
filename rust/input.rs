#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Key {
    Char(char),
    Enter,
    Escape,
    Space,
    Backspace,
    Delete,
    Up,
    Down,
    Left,
    Right,
    PageUp,
    PageDown,
    Home,
    End,
    Tab,
    Control,
    Shift,
}
#[derive(Clone, Copy, Debug)]
pub struct Stroke {
    pub key: Key,
    pub down: bool,
    pub repeat: bool,
    pub ctrl: bool,
}
pub enum Input {
    Key(Stroke),
    Text(String),
    Click(usize, usize),
    Blur,
    Quit,
}

#[derive(Default)]
pub struct Keyboard {
    shift: [bool; 2],
    ctrl: [bool; 2],
}
impl Keyboard {
    pub fn decode(&mut self, code: u16, value: i32) -> Option<Stroke> {
        if !(0..=2).contains(&value) {
            return None;
        }
        let down = value != 0;
        match code {
            42 => self.shift[0] = down,
            54 => self.shift[1] = down,
            29 => self.ctrl[0] = down,
            97 => self.ctrl[1] = down,
            _ => {}
        }
        let shift = self.shift.contains(&true);
        let key = match code {
            1 => Key::Escape,
            14 => Key::Backspace,
            15 => Key::Tab,
            28 | 96 => Key::Enter,
            29 | 97 => Key::Control,
            42 | 54 => Key::Shift,
            57 => Key::Space,
            102 => Key::Home,
            103 => Key::Up,
            104 => Key::PageUp,
            105 => Key::Left,
            106 => Key::Right,
            107 => Key::End,
            108 => Key::Down,
            109 => Key::PageDown,
            111 => Key::Delete,
            2..=11 => Key::Char("1234567890".as_bytes()[(code - 2) as usize] as char),
            16..=25 => Key::Char("qwertyuiop".as_bytes()[(code - 16) as usize] as char),
            30..=38 => Key::Char("asdfghjkl".as_bytes()[(code - 30) as usize] as char),
            44..=50 => Key::Char("zxcvbnm".as_bytes()[(code - 44) as usize] as char),
            _ => Key::Char(match code {
                26 => '!',
                27 => '@',
                39 => '#',
                40 => '$',
                41 => '%',
                43 => '^',
                51 => '&',
                52 => '*',
                53 => '(',
                94 => ')',
                55 => '~',
                69 => '\x60',
                70 => '_',
                71 => '-',
                72 => '+',
                73 => '=',
                74 => '[',
                75 => ']',
                76 => '{',
                77 => '}',
                79 => ';',
                80 => ':',
                81 => '\'',
                82 => '"',
                83 => '<',
                85 => '>',
                86 => '\\',
                89 => '|',
                90 => ',',
                91 => '.',
                92 => '/',
                93 => '?',
                _ => return None,
            }),
        };
        let key = match key {
            Key::Char(c) if shift => Key::Char(c.to_ascii_uppercase()),
            other => other,
        };
        Some(Stroke {
            key,
            down,
            repeat: value == 2,
            ctrl: self.ctrl.contains(&true),
        })
    }
}
