//! What a person fills in to ask for a review.

use std::path::PathBuf;

use uuid::Uuid;

use super::Load;
use crate::error::{Error, Result};
use crate::git::Uncommitted;
use crate::requests::{NewReview, NewSelection, related};

#[derive(Default)]
pub struct Form {
    pub profile: String,
    /// `102`, `main..next` or, with uncommitted work, nothing.
    pub change: String,
    /// Separated by spaces or commas.
    pub tickets: String,
    /// `storefront=12, billing=main..next`
    pub related: String,
    pub uncommitted: bool,
    /// The local repository. Empty is the current directory.
    pub repository: String,
    /// The uncommitted work as it was last shown.
    pub work: Load<Uncommitted>,
    /// The change and repository that it was read for.
    read_for: Option<(String, String)>,
    pub sending: bool,
    pub error: Option<Error>,
    /// The last request with its key, so that sending it again after a lost answer does
    /// not start a second review.
    sent: Option<(NewReview, String)>,
}

fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|c: char| c == ',' || c.is_whitespace())
        .filter(|word| !word.is_empty())
}

impl Form {
    /// True when the local work that is shown belongs to what the form says now.
    pub fn is_work_current(&self) -> bool {
        self.read_for.as_ref().is_some_and(|(change, repository)| {
            *change == self.change && *repository == self.repository
        })
    }

    pub(super) fn reads(&mut self) {
        self.read_for = Some((self.change.clone(), self.repository.clone()));
    }

    pub(super) fn directory(&self) -> PathBuf {
        let path = self.repository.trim();
        if path.is_empty() { "." } else { path }.into()
    }

    /// Where the uncommitted work starts, when the person named a revision.
    pub(super) fn head(&self) -> Option<String> {
        NewSelection::parse(self.change.trim()).ok()?.head
    }

    /// The request without the uncommitted work.
    pub(super) fn request(&self) -> Result<NewReview> {
        if self.profile.is_empty() {
            return Err(Error::invalid("choose a profile"));
        }
        let change = self.change.trim();
        let selection = match change {
            "" if self.uncommitted => NewSelection::default(),
            "" => {
                return Err(Error::invalid(
                    "write a change number or BASE..HEAD, or add uncommitted work",
                ));
            }
            change => NewSelection::parse(change)?,
        };
        let mut review = NewReview::new(self.profile.clone(), selection);
        review.tickets = words(&self.tickets).map(str::to_owned).collect();
        for word in words(&self.related) {
            let (name, selection) = related(word)?;
            review.related.insert(name, selection);
        }
        if !self.uncommitted {
            review.check()?;
        }
        Ok(review)
    }

    /// The key for a request. The same request keeps its key until it has arrived.
    pub(super) fn key(&mut self, review: &NewReview) -> String {
        match &self.sent {
            Some((sent, key)) if sent == review => key.clone(),
            _ => {
                let key = Uuid::new_v4().to_string();
                self.sent = Some((review.clone(), key.clone()));
                key
            }
        }
    }

    pub(super) fn arrived(&mut self) {
        self.sent = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn form() -> Form {
        Form {
            profile: "backend".into(),
            change: "102".into(),
            ..Form::default()
        }
    }

    #[test]
    fn fields_become_a_request() {
        let mut form = form();
        form.tickets = "SHOP-1, SHOP-2".into();
        form.related = "storefront=main..next billing=7".into();
        let review = form.request().unwrap();
        assert_eq!(review.tickets, ["SHOP-1", "SHOP-2"]);
        assert_eq!(review.related["billing"], NewSelection::change(7));
        assert_eq!(review.related.len(), 2);
    }

    #[test]
    fn what_is_missing_is_named() {
        for (field, value) in [
            ("profile", ""),
            ("change", ""),
            ("change", "main"),
            ("related", "x"),
        ] {
            let mut form = form();
            match field {
                "profile" => form.profile = value.into(),
                "change" => form.change = value.into(),
                _ => form.related = value.into(),
            }
            assert!(form.request().is_err(), "{field} {value:?}");
        }
        let mut form = form();
        form.change.clear();
        form.uncommitted = true;
        assert!(form.request().is_ok());
    }

    #[test]
    fn a_repeated_request_keeps_its_key_until_it_arrives() {
        let mut form = form();
        let review = form.request().unwrap();
        let key = form.key(&review);
        assert_eq!(form.key(&review), key);
        form.change = "103".into();
        let other = form.request().unwrap();
        assert_ne!(form.key(&other), key);
        let key = form.key(&other);
        form.arrived();
        assert_ne!(form.key(&other), key);
    }
}
