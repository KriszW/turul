//! A value that is being fetched.

use std::sync::atomic::{AtomicU64, Ordering};

use crate::error::{Error, Kind, Result};

/// Something from the server: the last known value, and whether a newer one is coming.
#[derive(Clone, Debug)]
pub struct Load<T> {
    pub value: Option<T>,
    pub loading: bool,
    pub error: Option<Error>,
    ticket: u64,
}

impl<T> Default for Load<T> {
    fn default() -> Self {
        Self {
            value: None,
            loading: false,
            error: None,
            ticket: 0,
        }
    }
}

impl<T> Load<T> {
    /// True when nobody has asked for it yet.
    pub fn is_untouched(&self) -> bool {
        self.value.is_none() && !self.loading && self.error.is_none()
    }

    /// What a person has to know besides the value, or instead of it.
    pub fn note(&self) -> Option<String> {
        match (&self.value, &self.error) {
            (Some(_), Some(error)) => Some(format!("Not up to date. {}", error.sentence())),
            (None, Some(error)) => Some(error.sentence()),
            (None, None) => Some("Loading\u{2026}".into()),
            (Some(_), None) => None,
        }
    }

    /// Starts to fetch. Only the answer with the newest ticket is taken.
    pub(super) fn begin(&mut self) -> u64 {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        self.loading = true;
        self.ticket = NEXT.fetch_add(1, Ordering::Relaxed);
        self.ticket
    }

    pub(super) fn awaits(&self, ticket: u64) -> bool {
        self.loading && self.ticket == ticket
    }

    /// Takes an answer. When the server cannot be reached, the last known value stays.
    /// When it refuses, the value goes, because it may not be seen any more.
    pub(super) fn finish(&mut self, result: Result<T>) {
        self.loading = false;
        match result {
            Ok(value) => {
                self.value = Some(value);
                self.error = None;
            }
            Err(error) => {
                if !matches!(error.kind, Kind::Unavailable | Kind::Protocol) {
                    self.value = None;
                }
                self.error = Some(error);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_old_answer_is_not_awaited() {
        let mut load = Load::default();
        let old = load.begin();
        let new = load.begin();
        assert!(!load.awaits(old) && load.awaits(new));
        load.finish(Ok(1));
        assert!(!load.awaits(new));
    }

    #[test]
    fn what_is_refused_is_not_kept() {
        let mut load = Load::default();
        load.finish(Ok(1));
        load.finish(Err(Error::unavailable("gone for now")));
        assert_eq!(load.value, Some(1));
        load.finish(Err(Error::new(Kind::Denied, "denied", "no")));
        assert_eq!(load.value, None);
        assert!(load.error.is_some());
    }
}
