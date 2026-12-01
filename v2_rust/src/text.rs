//! Python-compatible text helpers.
//!
//! Python's `str.strip()` treats U+001C..U+001F as whitespace; Rust's
//! `char::is_whitespace` does not. Lengths are code points (`len(str)`), not bytes.

pub fn is_py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

/// `str.strip()`
pub fn py_strip(text: &str) -> &str {
    text.trim_matches(is_py_space)
}

/// `str.rstrip()`
pub fn py_rstrip(text: &str) -> &str {
    text.trim_end_matches(is_py_space)
}

/// `len(str)` — code points.
pub fn char_len(text: &str) -> usize {
    text.chars().count()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Every code point for which CPython's str.isspace() is True.
    const PYTHON_WHITESPACE: [u32; 29] = [
        0x9, 0xa, 0xb, 0xc, 0xd, 0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x85, 0xa0, 0x1680, 0x2000, 0x2001, 0x2002, 0x2003,
        0x2004, 0x2005, 0x2006, 0x2007, 0x2008, 0x2009, 0x200a, 0x2028, 0x2029, 0x202f, 0x205f, 0x3000,
    ];

    #[test]
    fn whitespace_set_matches_python_exactly() {
        let ours: Vec<u32> = (0..=0x10FFFF_u32).filter_map(char::from_u32).filter(|c| is_py_space(*c)).map(u32::from).collect();
        assert_eq!(ours, PYTHON_WHITESPACE);
    }

    #[test]
    fn strip_and_length() {
        assert_eq!(py_strip("\u{1f} hi \t"), "hi");
        assert_eq!(py_rstrip("  hi  \n"), "  hi");
        assert_eq!(char_len("🔥é"), 2);
    }
}
