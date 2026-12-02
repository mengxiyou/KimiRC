use std::borrow::Cow;

const EN: &[(&str, &str)] = include!(concat!(env!("OUT_DIR"), "/translations.rs"));

pub fn tr(zh: bool, source: &str) -> Cow<'_, str> {
    if zh {
        return Cow::Borrowed(source);
    }
    let translation = EN.binary_search_by(|(key, _)| (*key).cmp(source));
    Cow::Borrowed(translation.map(|index| EN[index].1).unwrap_or(source))
}

pub fn disallowed(c: char) -> bool {
    let code = c as u32;
    include!(concat!(env!("OUT_DIR"), "/text-controls.rs"))
}
pub fn path_control(c: char) -> bool {
    c == '\n' || c == '\t' || disallowed(c)
}
pub fn clean(text: &str, limit: usize) -> String {
    text.chars()
        .filter(|c| !disallowed(*c))
        .take(limit)
        .collect()
}
