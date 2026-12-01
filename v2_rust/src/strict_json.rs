//! Strict JSON decoding with the same acceptance rules as v1's `strict_json.py`.
//!
//! serde_json already rejects NaN/Infinity, overflowing numbers, lone surrogates
//! and invalid UTF-8, and decodes out-of-range integers as floats. We add v1's
//! explicit nesting limit.

use serde_json::Value;

pub const MAX_JSON_DEPTH: usize = 64;

#[derive(Debug)]
pub struct InvalidJson;

fn depth(value: &Value) -> usize {
    match value {
        Value::Array(items) => 1 + items.iter().map(depth).max().unwrap_or(0),
        Value::Object(map) => 1 + map.values().map(depth).max().unwrap_or(0),
        _ => 0,
    }
}

pub fn parse_strict(bytes: &[u8]) -> Result<Value, InvalidJson> {
    let value: Value = serde_json::from_slice(bytes).map_err(|_| InvalidJson)?;
    if depth(&value) > MAX_JSON_DEPTH {
        return Err(InvalidJson);
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_what_python_v1_rejects() {
        let deep = format!("{}{}", "[".repeat(65), "]".repeat(65));
        for raw in ["NaN", "[Infinity]", "1e999", "\"\\ud83d\"", "", "{\"a\":1} x", deep.as_str()] {
            assert!(parse_strict(raw.as_bytes()).is_err(), "should reject {raw:?}");
        }
        assert!(parse_strict(&[0xff]).is_err());
    }

    #[test]
    fn huge_integers_become_floats() {
        assert!(parse_strict(b"1180591620717411303424").unwrap().is_f64());
    }
}
