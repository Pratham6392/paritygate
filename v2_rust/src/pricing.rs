//! Token counting and cost calculation.

use crate::contract::{model_price, CHARS_PER_TOKEN};
use crate::text::char_len;

/// ceil(code points / CHARS_PER_TOKEN)
pub fn count_tokens(text: &str) -> i64 {
    char_len(text).div_ceil(CHARS_PER_TOKEN) as i64
}

pub fn cost_microdollars(model: &str, input_tokens: i64, output_tokens: i64) -> i64 {
    let price = model_price(model).expect("model was validated before pricing");
    let raw_cost = input_tokens as f64 * price.input_per_token + output_tokens as f64 * price.output_per_token;
    // v1 uses Python's round(): half-to-even ("banker's rounding"), so 2.5 -> 2.
    // f64::round() would round half away from zero (2.5 -> 3).
    raw_cost.round_ties_even() as i64
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rounds_half_to_even_like_python() {
        assert_eq!(cost_microdollars("pg-small", 3, 0), 4); // 4.5 -> 4
        assert_eq!(cost_microdollars("pg-small", 5, 0), 8); // 7.5 -> 8
    }

    #[test]
    fn counts_code_points_not_bytes() {
        assert_eq!(count_tokens(""), 0);
        assert_eq!(count_tokens("🔥🔥🔥🔥🔥"), 2);
    }
}
