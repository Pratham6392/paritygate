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
    raw_cost.round() as i64
}
