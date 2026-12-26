//! What a person fills in to ask something.

use uuid::Uuid;

use crate::error::{Error, Result};
use crate::requests::{NewLookup, NewQuestion};

#[derive(Default)]
pub struct Form {
    pub profile: String,
    pub text: String,
    /// The question that this one goes on from.
    pub follows: Option<Uuid>,
    /// What is looked at before the question is answered.
    pub lookups: Vec<NewLookup>,
    pub sending: bool,
    pub error: Option<Error>,
    /// The last request with its key, so that sending it again after a lost answer does
    /// not ask a second time.
    sent: Option<(NewQuestion, String)>,
}

impl Form {
    pub(super) fn request(&self) -> Result<NewQuestion> {
        if self.profile.is_empty() {
            return Err(Error::invalid("choose a profile"));
        }
        let mut question = NewQuestion::new(self.profile.clone(), self.text.trim());
        question.follows = self.follows;
        question.lookups.clone_from(&self.lookups);
        question.check()?;
        Ok(question)
    }

    /// The key for a request. The same request keeps its key until it has arrived.
    pub(super) fn key(&mut self, question: &NewQuestion) -> String {
        match &self.sent {
            Some((sent, key)) if sent == question => key.clone(),
            _ => {
                let key = Uuid::new_v4().to_string();
                self.sent = Some((question.clone(), key.clone()));
                key
            }
        }
    }

    pub(super) fn arrived(&mut self) {
        self.sent = None;
        self.text.clear();
        self.lookups.clear();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn form() -> Form {
        Form {
            profile: "backend".into(),
            text: " Who may cancel an order?\n".into(),
            ..Form::default()
        }
    }

    #[test]
    fn a_question_is_sent_without_the_space_around_it() {
        let mut form = form();
        form.follows = Some(Uuid::nil());
        form.lookups = vec![NewLookup::open("SHOP-12")];
        let question = form.request().unwrap();
        assert_eq!(question.question, "Who may cancel an order?");
        assert_eq!(question.follows, Some(Uuid::nil()));
        assert_eq!(question.lookups, form.lookups);
    }

    #[test]
    fn what_is_missing_is_named() {
        let mut without = form();
        without.profile.clear();
        let error = without.request().unwrap_err();
        assert_eq!(error.message, "choose a profile");
        let mut empty = form();
        empty.text = " \n".into();
        assert!(empty.request().is_err());
    }

    #[test]
    fn a_repeated_request_keeps_its_key_until_it_arrives() {
        let mut form = form();
        let question = form.request().unwrap();
        let key = form.key(&question);
        assert_eq!(form.key(&question), key);
        form.text = "Who else?".into();
        let other = form.request().unwrap();
        assert_ne!(form.key(&other), key);
        let key = form.key(&other);
        form.arrived();
        assert!(form.text.is_empty() && form.lookups.is_empty());
        assert_ne!(form.key(&other), key);
    }
}
