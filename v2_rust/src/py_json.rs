//! A byte-exact port of Python's `json.dumps(value, separators=(",", ":"))`.
//!
//! v1 serializes tool-call arguments with Python defaults, which differ from
//! `serde_json::to_string` in three observable ways:
//!
//! 1. `ensure_ascii=True`: every char outside printable ASCII (0x20..=0x7E),
//!    including DEL, is written as `\uXXXX` (lowercase hex, UTF-16 surrogate
//!    pairs above U+FFFF). serde_json writes raw UTF-8.
//! 2. Floats use Python's `repr`: `1e+16`, `2.5e-07`, `3.0`. serde_json
//!    writes `2.5e-7`.
//! 3. Key order is insertion order (serde_json's `preserve_order` feature).
//!
//! Control characters below 0x20 already escape identically (`\n`, `\u0001`).

use std::io::{self, Write};

use serde::Serialize;
use serde_json::ser::{Formatter, Serializer};
use serde_json::Value;

/// Python's repr() switches to exponent notation outside this decimal-point range.
const REPR_MIN_DECIMAL_POINT: i32 = -4;
const REPR_MAX_DECIMAL_POINT: i32 = 16;
const PRINTABLE_ASCII: std::ops::RangeInclusive<char> = ' '..='~';

struct PythonFormatter;

impl Formatter for PythonFormatter {
    fn write_string_fragment<W: ?Sized + Write>(&mut self, writer: &mut W, fragment: &str) -> io::Result<()> {
        let mut units = [0u16; 2];
        for ch in fragment.chars() {
            if PRINTABLE_ASCII.contains(&ch) {
                writer.write_all(&[ch as u8])?;
            } else {
                for unit in ch.encode_utf16(&mut units) {
                    write!(writer, "\\u{unit:04x}")?;
                }
            }
        }
        Ok(())
    }

    fn write_f64<W: ?Sized + Write>(&mut self, writer: &mut W, value: f64) -> io::Result<()> {
        writer.write_all(python_float_repr(value).as_bytes())
    }
}

/// Python's `repr(float)` for finite values (JSON cannot carry NaN or infinity).
pub fn python_float_repr(value: f64) -> String {
    let sign = if value.is_sign_negative() { "-" } else { "" };
    // `{:e}` yields the shortest round-tripping digits, e.g. "1.2345e16" — the same digits Python uses.
    let scientific = format!("{:e}", value.abs());
    let (mantissa, exponent) = scientific.split_once('e').expect("LowerExp always contains 'e'");
    let digits: String = mantissa.chars().filter(char::is_ascii_digit).collect();
    let exponent: i32 = exponent.parse().expect("LowerExp exponent is an integer");
    let decimal_point = exponent + 1;

    let body = if decimal_point <= REPR_MIN_DECIMAL_POINT || decimal_point > REPR_MAX_DECIMAL_POINT {
        let (first, rest) = digits.split_at(1);
        let fraction = if rest.is_empty() { String::new() } else { format!(".{rest}") };
        format!("{first}{fraction}e{exponent:+03}")
    } else if decimal_point <= 0 {
        format!("0.{}{digits}", "0".repeat(decimal_point.unsigned_abs() as usize))
    } else if decimal_point as usize >= digits.len() {
        format!("{digits}{}.0", "0".repeat(decimal_point as usize - digits.len()))
    } else {
        let (whole, fraction) = digits.split_at(decimal_point as usize);
        format!("{whole}.{fraction}")
    };
    format!("{sign}{body}")
}

/// `json.dumps(value, separators=(",", ":"))` with Python's defaults otherwise.
pub fn dumps_compact(value: &Value) -> String {
    let mut out = Vec::new();
    value
        .serialize(&mut Serializer::with_formatter(&mut out, PythonFormatter))
        .expect("serializing a JSON value into memory cannot fail");
    String::from_utf8(out).expect("output is pure ASCII")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn float_repr_matches_cpython() {
        // (value, CPython repr) pairs captured from CPython 3.15.
        let cases = [
            (0.1, "0.1"), (1.0, "1.0"), (-0.0, "-0.0"), (1e16, "1e+16"), (1.5e16, "1.5e+16"),
            (1e-05, "1e-05"), (0.0001, "0.0001"), (123456789.123, "123456789.123"), (1e22, "1e+22"),
            (5e-324, "5e-324"), (1.7976931348623157e308, "1.7976931348623157e+308"),
            (12345678901234567.0, "1.2345678901234568e+16"), (0.000123, "0.000123"), (2.5e-7, "2.5e-07"),
            (9999999999999998.0, "9999999999999998.0"),
        ];
        for (value, expected) in cases {
            assert_eq!(python_float_repr(value), expected, "repr({value:?})");
        }
    }

    #[test]
    fn dumps_matches_cpython_ensure_ascii() {
        let value = json!({
            "q": "fire 🔥 é \"x\" \\ /\n\t\r\u{8}\u{c}\u{1}\u{1f}\u{7f} end",
            "n": [1, -2, 18446744073709551615u64, 0.5, null, true, {"ü": []}],
        });
        let expected = r#"{"q":"fire \ud83d\udd25 \u00e9 \"x\" \\ /\n\t\r\b\f\u0001\u001f\u007f end","n":[1,-2,18446744073709551615,0.5,null,true,{"\u00fc":[]}]}"#;
        assert_eq!(dumps_compact(&value), expected);
    }
}
