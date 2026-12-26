//! The conversation that is being looked at: its questions, and all that is known of them.

use std::time::Instant;

use uuid::Uuid;

use super::{App, Ends, Load, WATCH, is_passing};
use crate::Client;
use crate::describe::has_tokens;
use crate::error::Error;
use crate::models::{
    Answer, NameReport, Question, QuestionSummary, SentReport, ShownReport, UsageReport,
};
use crate::text::Text;

/// How many questions of a conversation are fetched at the same time.
const AT_ONCE: usize = 4;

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

/// A question of the conversation that is being looked at.
pub struct Open {
    pub id: Uuid,
    pub question: Load<Question>,
    /// Every question of the conversation, the oldest first. Only the question that is
    /// open has it.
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
    asked: Instant,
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

    pub(super) fn is_in_thread(&self, id: Uuid) -> bool {
        let mut thread = self.thread.value.iter().flatten();
        thread.any(|row| row.id == id)
    }

    /// The request to the model that is looked at, and how many there were.
    pub fn steps(&self) -> (u64, u64) {
        let steps = self.answer().map_or(1, |answer| answer.steps.max(1));
        (self.step.unwrap_or(steps).clamp(1, steps), steps)
    }

    /// True while something about it can still change by itself.
    fn is_watched(&self) -> bool {
        let question = &self.question;
        self.is_running() || (question.value.is_none() && is_passing(&question.error))
    }
}

// --- the conversation ------------------------------------------------------------------

impl App {
    /// Looks at a question. What is known of its conversation is kept.
    pub fn show(&mut self, id: Uuid) {
        self.notice = None;
        let before = self.open.take().filter(|before| before.is_in_thread(id));
        if before.is_none() || !self.beside {
            self.trail.clear();
        }
        let known = self.others.remove(&id);
        let mut open = known.unwrap_or_else(|| Open::new(id));
        if let Some(mut before) = before {
            open.thread = std::mem::take(&mut before.thread);
            open.tokens = before.tokens;
            if before.id != id {
                self.others.insert(before.id, before);
            }
        } else {
            self.others.clear();
        }
        self.open = Some(open);
        self.refresh_question();
    }

    pub fn close_question(&mut self) {
        self.trail.clear();
        self.others.clear();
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

    /// Any question of the conversation, as far as it has been fetched.
    pub fn opened(&self, id: Uuid) -> Option<&Open> {
        let open = self.open.as_ref().filter(|open| open.id == id);
        open.or_else(|| self.others.get(&id))
    }

    fn opened_mut(&mut self, id: Uuid) -> Option<&mut Open> {
        let open = self.open.as_mut().filter(|open| open.id == id);
        open.or_else(|| self.others.get_mut(&id))
    }

    /// Fetches the newest questions of the conversation in full, a few at a time. It is
    /// cheap to call whenever they are drawn.
    pub fn need_thread(&mut self, most: usize) {
        let Some(open) = &self.open else { return };
        let others = self.others.values();
        let busy = others.filter(|other| other.question.loading).count();
        let is_new = |id: &Uuid| {
            let other = self.others.get(id);
            *id != open.id && other.is_none_or(|other| other.question.is_untouched())
        };
        let newest = open.thread.value.iter().flatten().rev().take(most);
        let missing = newest.map(|row| row.id).filter(is_new);
        let missing: Vec<_> = missing.take(AT_ONCE.saturating_sub(busy)).collect();
        let tokens = open.tokens;
        for id in missing {
            let mut other = Open::new(id);
            other.tokens = tokens;
            self.others.insert(id, other);
            self.refresh_opened(id);
        }
    }

    /// Shows all answers of the conversation with tokens instead of names, or with names.
    pub fn show_tokens(&mut self, tokens: bool) {
        for open in self.open.iter_mut().chain(self.others.values_mut()) {
            open.tokens = tokens;
        }
    }

    pub(super) fn watches_questions(&self) -> bool {
        let mut all = self.open.iter().chain(self.others.values());
        all.any(Open::is_watched)
    }

    /// Asks again about the questions that are unfinished.
    pub(super) fn watch_questions(&mut self) {
        let all = self.open.iter().chain(self.others.values());
        let due = all.filter(|open| {
            open.is_watched() && !open.question.loading && open.asked.elapsed() >= WATCH
        });
        for id in due.map(|open| open.id).collect::<Vec<_>>() {
            self.refresh_opened(id);
        }
    }

    pub fn refresh_question(&mut self) {
        if let Some(id) = self.open.as_ref().map(|open| open.id) {
            self.refresh_opened(id);
        }
    }

    pub(super) fn refresh_opened(&mut self, id: Uuid) {
        let Some(open) = self.opened_mut(id) else {
            return;
        };
        open.asked = Instant::now();
        self.load(
            move |app| app.opened_mut(id).map(|open| &mut open.question),
            move |client| client.question(id),
            move |app| app.take_question(id),
        );
    }

    pub(super) fn take_question(&mut self, id: Uuid) {
        let Some(open) = self.opened_mut(id) else {
            return;
        };
        let question = open.question.value.as_ref();
        if question.is_none_or(|question| question.withheld) {
            // It may not be seen any more, so neither may its parts.
            open.names = Load::default();
            open.shown = Load::default();
            open.sent = Load::default();
        }
        let Some(question) = question else {
            if !is_passing(&open.question.error) {
                // Nor may the lists go on showing what it was about.
                self.refuse(id);
            }
            return;
        };
        let summary = question.summary();
        let profile = question.profile.raw().to_owned();
        if std::mem::replace(&mut open.ran, !summary.state.is_final()) && !open.ran {
            open.usage = Load::default();
        }
        if !summary.withheld {
            let form = self.replies.entry(id).or_default();
            form.follows = Some(id);
            form.profile = profile;
        }
        for row in self.history.value.iter_mut().flatten() {
            if row.id == id {
                *row = summary.clone();
            }
        }
        let Some(open) = &mut self.open else { return };
        let is_open = open.id == id;
        let mut thread = open.thread.value.iter_mut().flatten();
        match thread.find(|row| row.id == id) {
            Some(row) if !is_open || row.withheld == summary.withheld => *row = summary,
            // The others may have been withheld, too.
            _ if is_open && !open.thread.loading => self.refresh_thread(),
            _ => {}
        }
    }

    /// Forgets what the lists say about a question that may not be seen any more.
    fn refuse(&mut self, id: Uuid) {
        match &mut self.open {
            Some(open) if open.id == id => {
                open.thread = Load::default();
                self.others.clear();
            }
            _ => self.refresh_thread(),
        }
        self.refresh_history();
    }

    fn refresh_thread(&mut self) {
        let question = self.open.as_ref().and_then(|o| o.question.value.as_ref());
        let Some(conversation) = question.map(|question| question.conversation) else {
            return;
        };
        self.load(
            |app| app.open.as_mut().map(|open| &mut open.thread),
            move |client| client.conversation(conversation),
            Self::take_thread,
        );
    }

    /// Drops what is known of questions that are gone, or that may be seen only now or not
    /// any more. They are fetched again when they are needed.
    fn take_thread(&mut self) {
        let thread = self
            .open
            .as_ref()
            .and_then(|open| open.thread.value.as_ref());
        let rows = thread.map_or(&[][..], Vec::as_slice);
        let before = self.others.len();
        self.others.retain(|id, other| {
            let row = rows.iter().find(|row| row.id == *id);
            let question = other.question.value.as_ref();
            row.is_some_and(|row| question.is_none_or(|one| one.withheld == row.withheld))
        });
        if self.others.len() < before {
            self.refresh_history();
        }
    }

    /// Stops a question that is still running.
    pub(super) fn cancel(&mut self, id: Uuid) {
        self.run(
            move |client| client.cancel_question(id),
            move |app, result: Result<(), Error>| {
                match result {
                    Ok(()) => app.tell("The question has been stopped."),
                    Err(error) => app.complain(&error),
                }
                app.refresh_opened(id);
                app.refresh_history();
            },
        );
    }
}

// --- the parts of a question -----------------------------------------------------------

impl App {
    /// Fetches what a part of the open question needs. See [`App::need_of`].
    pub fn need(&mut self, section: Section) {
        if let Some(id) = self.open.as_ref().map(|open| open.id) {
            self.need_of(id, section);
        }
    }

    /// Fetches what a part of a question needs, unless that has been done. It is cheap to
    /// call whenever the part is drawn.
    pub fn need_of(&mut self, id: Uuid, section: Section) {
        let Some(open) = self.opened(id) else { return };
        let is_answered = open.answer().is_some();
        match section {
            Section::Answer => {
                if !open.tokens && open.names.is_untouched() && open.has_tokens() {
                    self.refresh_names(id);
                }
            }
            Section::Shown if is_answered && open.shown.is_untouched() => self.refresh(id, section),
            Section::Sent if is_answered && open.sent.is_untouched() => self.refresh(id, section),
            Section::Usage if open.usage.is_untouched() => self.refresh(id, section),
            _ => {}
        }
    }

    /// Reads what the tokens of an answer stand for.
    pub fn refresh_names(&mut self, id: Uuid) {
        let Some(open) = self.opened_mut(id) else {
            return;
        };
        open.names_end = Ends::default();
        let stop = open.names_end.stop();
        self.load(
            move |app| app.opened_mut(id).map(|open| &mut open.names),
            move |client| client.names(id, &stop),
            |_| {},
        );
    }

    /// Fetches the conversation again, and the part of the open question that is being
    /// looked at.
    pub fn refresh_with(&mut self, section: Section) {
        self.refresh_question();
        self.refresh_thread();
        for id in self.others.keys().copied().collect::<Vec<_>>() {
            self.refresh_opened(id);
            self.refresh_part(id, Section::Answer);
        }
        if let Some(id) = self.open.as_ref().map(|open| open.id) {
            self.refresh_part(id, section);
        }
    }

    /// Fetches a part of a question again, if there is one.
    pub fn refresh_part(&mut self, id: Uuid, section: Section) {
        let Some(open) = self.opened(id) else { return };
        let is_answered = open.answer().is_some();
        match section {
            Section::Answer => {
                if open.names.error.is_some() || open.names.value.is_some() {
                    self.refresh_names(id);
                }
            }
            Section::Usage => self.refresh(id, section),
            _ if is_answered => self.refresh(id, section),
            _ => {}
        }
    }

    fn refresh(&mut self, id: Uuid, section: Section) {
        let Some(open) = self.opened(id) else { return };
        let (step, _) = open.steps();
        match section {
            Section::Answer => self.refresh_opened(id),
            Section::Shown => self.load(
                move |app| app.opened_mut(id).map(|open| &mut open.shown),
                move |client| client.shown(id),
                |_| {},
            ),
            Section::Sent => self.load(
                move |app| app.opened_mut(id).map(|open| &mut open.sent),
                move |client| client.sent(id, step),
                |_| {},
            ),
            Section::Usage => self.load(
                move |app| app.opened_mut(id).map(|open| &mut open.usage),
                move |client: &Client| client.usage(Some(id), 100),
                |_| {},
            ),
        }
    }

    /// Shows another request to the model for the open question. See [`App::turn_step_of`].
    pub fn turn_step(&mut self, by: i64) -> bool {
        let open = self.open.as_ref().map(|open| open.id);
        open.is_some_and(|id| self.turn_step_of(id, by))
    }

    /// Shows the request to the model that is `by` places further on, starting over at the
    /// end. Returns false when there was only one.
    pub fn turn_step_of(&mut self, id: Uuid, by: i64) -> bool {
        let Some(open) = self.opened_mut(id) else {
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
        self.refresh(id, Section::Sent);
        true
    }
}
