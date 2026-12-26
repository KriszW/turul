//! What the models used, in words. Cost is information and never a limit.

use super::{count, thousands, when};
use crate::models::{UsageReport, UsageRow, UsageTotal};

pub const NO_USAGE: &str = "No model was used.";
pub const ESTIMATES: &str = "Estimates are information from the providers, not an invoice.";

impl UsageTotal {
    /// The model and the program that called it.
    pub fn name(&self) -> String {
        format!("{} ({})", self.model.line(), self.sdk.line())
    }

    pub fn tokens(&self) -> String {
        format!(
            "{}: {} tokens in, {} out; cache: {} read, {} written",
            count(self.calls, "call"),
            thousands(self.input_tokens),
            thousands(self.output_tokens),
            thousands(self.cache_read_tokens),
            thousands(self.cache_write_tokens),
        )
    }

    /// The provider's estimate. It is information, never a limit.
    pub fn cost(&self) -> String {
        let mut parts = Vec::new();
        if let Some(usd) = self.estimated_usd {
            parts.push(format!("about ${usd:.2}"));
        }
        if let Some(credits) = self.ai_credits {
            parts.push(format!("{credits:.2} AI credits"));
        }
        if parts.is_empty() {
            return "no estimate".into();
        }
        if self.calls_without_estimate > 0 {
            parts.push(format!(
                "{} without an estimate",
                count(self.calls_without_estimate, "call")
            ));
        }
        parts.join(", ")
    }
}

impl UsageRow {
    pub fn about(&self) -> String {
        format!(
            "{} {} by {}: {}, {} in, {} out",
            when(self.started_at),
            self.phase.line(),
            self.model.line(),
            self.status,
            tokens(self.input_tokens),
            tokens(self.output_tokens),
        )
    }
}

/// A number of tokens that may not have been reported.
pub fn tokens(number: Option<u64>) -> String {
    number.map_or_else(|| "?".into(), thousands)
}

impl UsageReport {
    /// Says so when the totals leave something out.
    pub fn unreported(&self) -> Option<String> {
        let calls = self.totals.iter().map(|t| t.calls_without_usage).sum();
        (calls > 0).then(|| {
            let calls = count(calls, "call");
            format!("{calls} did not report tokens, so these numbers are too low.")
        })
    }
}
