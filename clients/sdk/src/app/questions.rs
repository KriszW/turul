//! Asking questions, and looking at the answers.

use std::collections::BTreeMap;
use std::time::Instant;

use uuid::Uuid;

use super::{App, Form, PAGE, is_end, is_passing};
use crate::describe::{count, short};
use crate::models::{JobState, Question, QuestionSummary};
use crate::requests::{MAX_LOOKUPS, NewLookup};

/// A conversation, as the list of questions knows it.
pub struct Talk<'a> {
    pub id: Uuid,
    /// Its questions, the newest first. Older ones can be missing.
    pub rows: Vec<&'a QuestionSummary>,
}

impl<'a> Talk<'a> {
    pub fn newest(&self) -> &'a QuestionSummary {
        self.rows[0]
    }

    /// What it is about: its first question, or the oldest that is known.
    pub fn heading(&self) -> String {
        self.rows[self.rows.len() - 1].heading()
    }

    pub fn is_running(&self) -> bool {
        self.rows.iter().any(|row| !row.state.is_final())
    }

    /// True when every one of the words is in one of its questions, or in its profile.
    pub fn is_about(&self, words: &str) -> bool {
        let rows = self.rows.iter();
        let texts: Vec<_> = rows
            .flat_map(|row| {
                [
                    row.heading().to_lowercase(),
                    row.profile.line().to_lowercase(),
                ]
            })
            .collect();
        let words = words.to_lowercase();
        let mut words = words.split_whitespace();
        words.all(|word| texts.iter().any(|text| text.contains(word)))
    }
}

/// The conversations in the list of questions, the one that went on last first.
pub fn talks(rows: &[QuestionSummary]) -> Vec<Talk<'_>> {
    let mut talks: Vec<Talk<'_>> = Vec::new();
    let mut places = BTreeMap::new();
    for row in rows {
        let place = *places.entry(row.conversation).or_insert(talks.len());
        match talks.get_mut(place) {
            Some(talk) => talk.rows.push(row),
            None => talks.push(Talk {
                id: row.conversation,
                rows: vec![row],
            }),
        }
    }
    talks
}

/// What the list of questions says about unfinished ones.
pub fn unfinished(rows: &[QuestionSummary]) -> Option<String> {
    let running = rows.iter().filter(|row| row.state == JobState::Running);
    let queued = rows.iter().filter(|row| row.state == JobState::Queued);
    match (running.count(), queued.count()) {
        (0, 0) => None,
        (running, 0) => Some(format!("{} running", count(running as u64, "question"))),
        (running, queued) => Some(format!("{running} running, {queued} waiting")),
    }
}

// --- asking ----------------------------------------------------------------------------

impl App {
    /// Why the chosen profile will not answer. It is only told: the server decides.
    pub fn obstacle(&self) -> Option<String> {
        let profile = self.profile()?;
        let Some(model) = &profile.model else {
            return Some("This profile has no model, so it can only look things up.".into());
        };
        let is_missing = profile.missing_accounts.contains(&model.name);
        is_missing.then(|| {
            let name = model.name.line();
            format!("Link the account {name} first. It answers the questions of this profile.")
        })
    }

    /// Sends the question in the field.
    pub fn submit(&mut self) {
        self.send(None);
    }

    /// Sends what goes on from the question on the screen.
    pub fn submit_reply(&mut self) {
        if self.reply().is_some() {
            self.send(self.open.as_ref().map(|open| open.id));
        }
    }

    /// The field for a question that goes on from the one on the screen. What was written
    /// there stays until it is sent, also when other questions are looked at meanwhile.
    pub fn reply(&self) -> Option<&Form> {
        let open = self.open.as_ref().filter(|open| open.can_follow())?;
        self.replies.get(&open.id)
    }

    pub fn reply_mut(&mut self) -> Option<&mut Form> {
        self.reply()?;
        self.draft_mut()
    }

    /// The field that a person writes in now: the one below the open question, also while
    /// that is still running, or the one for new conversations.
    pub fn draft(&self) -> Option<&Form> {
        let Some(open) = &self.open else {
            return Some(&self.form);
        };
        let question = open.question.value.as_ref()?;
        self.replies
            .get(&question.id)
            .filter(|_| !question.withheld)
    }

    pub fn draft_mut(&mut self) -> Option<&mut Form> {
        self.draft()?;
        self.field(self.open.as_ref().map(|open| open.id))
    }

    /// Brings something along with the question in the field. It is looked at before the
    /// question is answered.
    pub fn attach(&mut self, lookup: NewLookup) {
        let Some(form) = self.draft_mut() else { return };
        if form.lookups.contains(&lookup) {
            return;
        }
        if form.lookups.len() < MAX_LOOKUPS {
            form.lookups.push(lookup);
        } else {
            self.tell(format!(
                "A question can bring along {MAX_LOOKUPS} things. Take one away first."
            ));
        }
    }

    /// The profile that is used here and now: the one of the open conversation if things
    /// are looked up beside it, or the chosen one.
    pub fn profile_here(&self) -> &str {
        let open = self.open.as_ref().filter(|_| self.beside);
        let question = open.and_then(|open| open.question.value.as_ref());
        question.map_or(self.form.profile.as_str(), |question| {
            question.profile.raw()
        })
    }

    /// The field that a question comes from: the one for new conversations, or the one
    /// below another question.
    fn field(&mut self, from: Option<Uuid>) -> Option<&mut Form> {
        match from {
            None => Some(&mut self.form),
            Some(id) => self.replies.get_mut(&id),
        }
    }

    /// Whether that field is still what the person has before them.
    fn is_at(&self, from: Option<Uuid>) -> bool {
        let is_free = self.beside || self.trail.is_empty();
        is_free && self.open.as_ref().map(|open| open.id) == from
    }

    fn send(&mut self, from: Option<Uuid>) {
        if from.is_none()
            && let Some(error) = self.no_profile()
        {
            self.form.error = Some(error);
            return;
        }
        let Some(form) = self.field(from).filter(|form| !form.sending) else {
            return;
        };
        let question = match form.request() {
            Ok(question) => question,
            Err(error) => {
                form.error = Some(error);
                return;
            }
        };
        let key = form.key(&question);
        form.error = None;
        form.sending = true;
        self.run(
            move |client| client.ask(&question, Some(&key)),
            move |app, result| {
                let Some(form) = app.field(from) else { return };
                form.sending = false;
                match result {
                    Ok(question) => {
                        form.arrived();
                        app.take_asked(from, &question);
                    }
                    Err(error) if is_end(&error) => app.leave(&error),
                    Err(error) => {
                        form.error = Some(error.clone());
                        if !app.is_at(from) {
                            app.complain(&error);
                        }
                    }
                }
            },
        );
    }

    /// Shows a question that has been accepted, unless the person has gone on to something
    /// else in the meantime.
    fn take_asked(&mut self, from: Option<Uuid>, question: &Question) {
        let is_here = self.is_at(from);
        if let Some(open) = &mut self.open
            && !open.is_in_thread(question.id)
            && let Some(thread) = &mut open.thread.value
            && thread
                .iter()
                .any(|row| row.conversation == question.conversation)
        {
            thread.push(question.summary());
        }
        if is_here {
            self.show(question.id);
            // It is known already, so nobody has to wait to see it.
            if let Some(open) = &mut self.open {
                open.question.value = Some(question.clone());
            }
            self.take_question(question.id);
        } else {
            self.tell(format!("Question {} has been asked.", short(question.id)));
        }
        self.refresh_history();
    }

    /// Puts the question on the screen back into its field, so that it can be changed and
    /// asked again.
    pub fn ask_again(&mut self) {
        if let Some(id) = self.open.as_ref().map(|open| open.id) {
            self.change(id);
        }
    }

    /// Asks a question of the conversation again as it was.
    pub fn retry(&mut self, id: Uuid) {
        let question = self
            .opened(id)
            .and_then(|open| open.question.value.as_ref());
        let from = question.and_then(|question| question.request.follows);
        if self.change(id) {
            self.send(from);
        }
    }

    /// Puts a question of the conversation back into the field that it came from. Returns
    /// false when that cannot be done.
    pub fn change(&mut self, id: Uuid) -> bool {
        let question = self.opened(id).filter(|open| open.can_follow());
        let Some(question) = question.and_then(|open| open.question.value.clone()) else {
            return false;
        };
        let from = question.request.follows;
        let profile = question.profile.raw().to_owned();
        if let Some(id) = from {
            self.replies.entry(id).or_default().follows = from;
        }
        let Some(form) = self.field(from) else {
            return false;
        };
        if !form.text.trim().is_empty() {
            self.tell("Another question is still in the field. Send or clear it first.");
            return false;
        }
        form.text = question.asked();
        form.profile = profile;
        form.lookups = question
            .request
            .lookups
            .iter()
            .map(NewLookup::from)
            .collect();
        form.error = None;
        match from {
            Some(id) => self.show(id),
            None => self.close_question(),
        }
        true
    }
}

// --- the list of questions -------------------------------------------------------------

impl App {
    /// Fetches the newest questions and keeps older ones that are already there.
    pub fn refresh_history(&mut self) {
        self.followed = Instant::now();
        let ticket = self.history.begin();
        self.run(
            |client| client.questions(PAGE, None, None),
            move |app, page| {
                if !app.history.awaits(ticket) {
                    return;
                }
                let page = match page {
                    Ok(page) => page,
                    Err(error) if is_end(&error) => return app.leave(&error),
                    Err(error) => return app.history.finish(Err(error)),
                };
                let (mut rows, mut next) = (page.questions, page.next);
                if let (Some(last), Some(old)) = (rows.last(), app.history.value.take())
                    && let Some(place) = old.iter().position(|row| row.id == last.id)
                    && place + 1 < old.len()
                {
                    rows.extend(old.into_iter().skip(place + 1));
                    next = app.next.take();
                }
                app.next = next;
                app.history.finish(Ok(rows));
            },
        );
    }

    /// Fetches older questions.
    pub fn more_history(&mut self) {
        let Some(before) = self.next.clone().filter(|_| !self.history.loading) else {
            return;
        };
        let ticket = self.history.begin();
        self.run(
            move |client| client.questions(PAGE, Some(before.raw()), None),
            move |app, page| {
                if !app.history.awaits(ticket) {
                    return;
                }
                let mut rows = app.history.value.clone().unwrap_or_default();
                let result = page.map(|page| {
                    rows.extend(page.questions);
                    app.next = page.next;
                    rows
                });
                match result {
                    Err(error) if is_end(&error) => app.leave(&error),
                    result => app.history.finish(result),
                }
            },
        );
    }

    pub(super) fn watches_history(&self) -> bool {
        let unfinished = |rows: &Vec<QuestionSummary>| rows.iter().any(|row| !row.state.is_final());
        self.history.value.as_ref().is_some_and(unfinished) || is_passing(&self.history.error)
    }
}
