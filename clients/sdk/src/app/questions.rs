//! Asking questions, and looking at the answers.

use std::time::Instant;

use uuid::Uuid;

use super::{App, Ends, Form, Load, PAGE, is_end, is_passing};
use crate::Client;
use crate::describe::{count, has_tokens, short};
use crate::error::Error;
use crate::models::{
    Answer, JobState, NameReport, Question, QuestionSummary, SentReport, ShownReport, UsageReport,
};
use crate::text::Text;

/// The parts of a question.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Section {
    Answer,
    /// Everything that was shown to the model.
    Shown,
    /// The requests to the model as they were sent.
    Sent,
    Usage,
}

impl Section {
    pub const ALL: [Self; 4] = [Self::Answer, Self::Shown, Self::Sent, Self::Usage];

    pub fn title(self) -> &'static str {
        match self {
            Self::Answer => "Answer",
            Self::Shown => "Shown",
            Self::Sent => "Sent",
            Self::Usage => "Usage",
        }
    }
}

/// The question that is being looked at.
pub struct Open {
    pub id: Uuid,
    pub question: Load<Question>,
    /// Every question of the conversation, the oldest first.
    pub thread: Load<Vec<QuestionSummary>>,
    pub names: Load<NameReport>,
    /// Shows the answer as the model gave it, with tokens instead of names.
    pub tokens: bool,
    pub shown: Load<ShownReport>,
    pub sent: Load<SentReport>,
    pub usage: Load<UsageReport>,
    /// The request to the model that was chosen. Without one it is the last, which has
    /// everything in it.
    step: Option<u64>,
    /// It was still running when it was last asked about.
    ran: bool,
    names_end: Ends,
    pub(super) asked: Instant,
}

impl Open {
    fn new(id: Uuid) -> Self {
        Self {
            id,
            question: Load::default(),
            thread: Load::default(),
            names: Load::default(),
            tokens: false,
            shown: Load::default(),
            sent: Load::default(),
            usage: Load::default(),
            step: None,
            ran: false,
            names_end: Ends::default(),
            asked: Instant::now(),
        }
    }

    pub fn answer(&self) -> Option<&Answer> {
        self.question.value.as_ref()?.answer.as_ref()
    }

    /// True when it can still be stopped.
    pub fn is_running(&self) -> bool {
        let question = self.question.value.as_ref();
        question.is_some_and(|question| !question.state.is_final())
    }

    /// True when another question can go on from this one.
    pub fn can_follow(&self) -> bool {
        let question = self.question.value.as_ref();
        question.is_some_and(|question| question.state.is_final() && !question.withheld)
    }

    /// Something that the answer says, with names where they are known.
    pub fn read(&self, text: &str) -> String {
        match &self.names.value {
            Some(names) if !self.tokens => names.read(text),
            _ => text.to_owned(),
        }
    }

    fn has_tokens(&self) -> bool {
        let mut texts = self.answer().into_iter().flat_map(Answer::texts);
        texts.any(|text| has_tokens(&self.read(&text)))
    }

    /// Why tokens are in the answer, although names were asked for.
    pub fn names_note(&self) -> Option<String> {
        if self.tokens || !self.has_tokens() {
            return None;
        }
        if let Some(error) = &self.names.error {
            return Some(format!("The names could not be read. {}", error.sentence()));
        }
        match &self.names.value {
            None => Some("Reading the names again\u{2026}".into()),
            Some(names) if !names.gaps.is_empty() => {
                let gaps: Vec<_> = names.gaps.iter().map(Text::line).collect();
                let gaps = gaps.join("; ");
                Some(format!("Some names could not be read. {gaps}"))
            }
            Some(_) => None,
        }
    }

    /// Its number in the conversation and how many questions that has, if it is not alone.
    pub fn place(&self) -> Option<(usize, usize)> {
        let thread = self.thread.value.as_deref().filter(|rows| rows.len() > 1)?;
        let at = thread.iter().position(|row| row.id == self.id)?;
        Some((at + 1, thread.len()))
    }

    fn is_in_thread(&self, id: Uuid) -> bool {
        let mut thread = self.thread.value.iter().flatten();
        thread.any(|row| row.id == id)
    }

    /// The request to the model that is looked at, and how many there were.
    fn steps(&self) -> (u64, u64) {
        let steps = self.answer().map_or(1, |answer| answer.steps.max(1));
        (self.step.unwrap_or(steps).clamp(1, steps), steps)
    }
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
        let open = self.open.as_ref().filter(|open| open.can_follow())?;
        self.replies.get_mut(&open.id)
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
        self.trail.is_empty() && self.open.as_ref().map(|open| open.id) == from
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
        } else {
            self.tell(format!("Question {} has been asked.", short(question.id)));
        }
        self.refresh_history();
    }

    /// Puts the question on the screen back into its field, so that it can be changed and
    /// asked again.
    pub fn ask_again(&mut self) {
        let question = self.open.as_ref().filter(|open| open.can_follow());
        let Some(question) = question.and_then(|open| open.question.value.clone()) else {
            return;
        };
        let from = question.request.follows;
        let profile = question.profile.raw().to_owned();
        if let Some(id) = from {
            self.replies.entry(id).or_default().follows = from;
        }
        let Some(form) = self.field(from) else { return };
        if !form.text.trim().is_empty() {
            return self.tell("Another question is still in the field. Send or clear it first.");
        }
        form.text = question.asked();
        form.profile = profile;
        form.error = None;
        match from {
            Some(id) => self.show(id),
            None => self.close_question(),
        }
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

// --- looking at a question -------------------------------------------------------------

impl App {
    pub fn show(&mut self, id: Uuid) {
        self.notice = None;
        self.trail.clear();
        let mut open = Open::new(id);
        if let Some(before) = self.open.take().filter(|before| before.is_in_thread(id)) {
            open.thread = before.thread;
            open.tokens = before.tokens;
        }
        self.open = Some(open);
        self.refresh_question();
    }

    pub fn close_question(&mut self) {
        self.trail.clear();
        self.open = None;
    }

    /// Shows the question that is `by` places further on in the conversation. Returns
    /// false when there is none.
    pub fn turn(&mut self, by: isize) -> bool {
        let next = self.open.as_ref().and_then(|open| {
            let (place, _) = open.place()?;
            let next = (place - 1).checked_add_signed(by)?;
            Some(open.thread.value.as_ref()?.get(next)?.id)
        });
        next.inspect(|id| self.show(*id)).is_some()
    }

    pub(super) fn watches_question(&self) -> bool {
        self.open.as_ref().is_some_and(|open| {
            let question = &open.question;
            open.is_running() || (question.value.is_none() && is_passing(&question.error))
        })
    }

    pub fn refresh_question(&mut self) {
        let Some(open) = &mut self.open else { return };
        open.asked = Instant::now();
        let id = open.id;
        self.load(
            |app| app.open.as_mut().map(|open| &mut open.question),
            move |client| client.question(id),
            Self::take_question,
        );
    }

    fn take_question(&mut self) {
        let Some(open) = &mut self.open else { return };
        let question = open.question.value.as_ref();
        if question.is_none_or(|question| question.withheld) {
            // It may not be seen any more, so neither may its parts.
            open.names = Load::default();
            open.shown = Load::default();
            open.sent = Load::default();
        }
        let Some(question) = question else {
            open.thread = Load::default();
            if !is_passing(&open.question.error) {
                // Nor may the list go on showing what it was about.
                self.refresh_history();
            }
            return;
        };
        let summary = question.summary();
        if std::mem::replace(&mut open.ran, !summary.state.is_final()) && !open.ran {
            open.usage = Load::default();
        }
        for row in self.history.value.iter_mut().flatten() {
            if row.id == summary.id {
                *row = summary.clone();
            }
        }
        let mut thread = open.thread.value.iter_mut().flatten();
        match thread.find(|row| row.id == summary.id) {
            Some(row) if row.withheld == summary.withheld => *row = summary,
            // The others may have been withheld, too.
            _ if !open.thread.loading => self.refresh_thread(),
            _ => {}
        }
        let open = self.open.as_ref().filter(|open| open.can_follow());
        if let Some(question) = open.and_then(|open| open.question.value.as_ref()) {
            let id = question.id;
            let form = self.replies.entry(id).or_default();
            form.follows = Some(id);
            form.profile = question.profile.raw().to_owned();
        }
    }

    fn refresh_thread(&mut self) {
        let question = self.open.as_ref().and_then(|o| o.question.value.as_ref());
        let Some(conversation) = question.map(|question| question.conversation) else {
            return;
        };
        self.load(
            |app| app.open.as_mut().map(|open| &mut open.thread),
            move |client| client.conversation(conversation),
            |_| {},
        );
    }

    /// Reads what the tokens of the answer stand for.
    pub fn refresh_names(&mut self) {
        let Some(open) = &mut self.open else { return };
        open.names_end = Ends::default();
        let (id, stop) = (open.id, open.names_end.stop());
        self.load(
            |app| app.open.as_mut().map(|open| &mut open.names),
            move |client| client.names(id, &stop),
            |_| {},
        );
    }

    /// Fetches what a part of the open question needs, unless that has been done. It is
    /// cheap to call whenever the part is drawn.
    pub fn need(&mut self, section: Section) {
        let Some(open) = &self.open else { return };
        let is_answered = open.answer().is_some();
        match section {
            Section::Answer => {
                if !open.tokens && open.names.is_untouched() && open.has_tokens() {
                    self.refresh_names();
                }
            }
            Section::Shown if is_answered && open.shown.is_untouched() => self.refresh(section),
            Section::Sent if is_answered && open.sent.is_untouched() => self.refresh(section),
            Section::Usage if open.usage.is_untouched() => self.refresh(section),
            _ => {}
        }
    }

    /// Fetches the open question again with its conversation, and the part that is being
    /// looked at.
    pub fn refresh_with(&mut self, section: Section) {
        self.refresh_question();
        self.refresh_thread();
        let Some(open) = &self.open else { return };
        let is_answered = open.answer().is_some();
        match section {
            Section::Answer => {
                if open.names.error.is_some() || open.names.value.is_some() {
                    self.refresh_names();
                }
            }
            Section::Usage => self.refresh(section),
            _ if is_answered => self.refresh(section),
            _ => {}
        }
    }

    /// Fetches a part of the open question again.
    fn refresh(&mut self, section: Section) {
        let Some(open) = &self.open else { return };
        let (id, (step, _)) = (open.id, open.steps());
        match section {
            Section::Answer => self.refresh_question(),
            Section::Shown => self.load(
                |app| app.open.as_mut().map(|open| &mut open.shown),
                move |client| client.shown(id),
                |_| {},
            ),
            Section::Sent => self.load(
                |app| app.open.as_mut().map(|open| &mut open.sent),
                move |client| client.sent(id, step),
                |_| {},
            ),
            Section::Usage => self.load(
                |app| app.open.as_mut().map(|open| &mut open.usage),
                move |client: &Client| client.usage(Some(id), 100),
                |_| {},
            ),
        }
    }

    /// Shows the request to the model that is `by` places further on, starting over at the
    /// end. Returns false when there was only one.
    pub fn turn_step(&mut self, by: i64) -> bool {
        let Some(open) = &mut self.open else {
            return false;
        };
        let (step, steps) = open.steps();
        if steps < 2 {
            return false;
        }
        let next = (step.cast_signed() - 1 + by).rem_euclid(steps.cast_signed());
        open.step = Some(next.cast_unsigned() + 1);
        // The text of one request must not be taken for that of another.
        open.sent = Load::default();
        self.refresh(Section::Sent);
        true
    }

    /// Stops a question that is still running.
    pub(super) fn cancel(&mut self, id: Uuid) {
        self.run(
            move |client| client.cancel_question(id),
            move |app, result: Result<(), Error>| {
                match result {
                    Ok(()) => app.tell(format!("Question {} has been stopped.", short(id))),
                    Err(error) => app.complain(&error),
                }
                app.refresh_question();
                app.refresh_history();
            },
        );
    }
}
