//! One question with its answer, and the parts of it.

use std::fmt::Debug;
use std::hash::Hash;

use eframe::egui;
use egui::{Align, Button, Frame, Id, Key, Layout, Margin, Modifiers, Panel, ScrollArea, Ui};
use turul_sdk::Text;
use turul_sdk::app::{Confirm, Load, Open, Section};
use turul_sdk::describe::{ESTIMATES, GAPS, NO_USAGE, NOT_KNOWN, count, when};
use turul_sdk::models::{Answer, Question, SentReport, ShownReport, Statement, UsageReport};
use turul_sdk::text::clean_line;
use uuid::Uuid;

use crate::Window;
use crate::ask::{field, sending};
use crate::look::{self, Tone, block, pane, pressed, tone_of};

const REPLY: &str = "What else do you want to know?";

/// Where the person is in the open question.
pub struct Look {
    pub id: Uuid,
    pub section: Section,
    /// The field for the next question gets the focus as soon as it is there.
    wants_reply: bool,
}

impl Look {
    pub fn new(id: Uuid) -> Self {
        Self {
            id,
            section: Section::Answer,
            wants_reply: false,
        }
    }
}

/// What could not be read or found.
pub fn gaps(ui: &mut Ui, gaps: &[Text], read: impl Fn(&str) -> String) {
    if gaps.is_empty() {
        return;
    }
    ui.add_space(4.0);
    ui.strong(GAPS);
    for gap in gaps {
        let gap = read(&gap.line());
        Tone::Careful.show(ui, format!("\u{2022} {gap}"));
    }
}

impl Window {
    // --- keys -------------------------------------------------------------------------

    /// Keys that work while something is written, too.
    pub fn commands_of_question(&mut self, ui: &Ui) {
        for (key, by) in [(Key::PageUp, -1), (Key::PageDown, 1)] {
            if ui.input_mut(|input| input.consume_key(Modifiers::COMMAND, key)) {
                self.turn_question(ui, by);
            }
        }
    }

    pub fn keys_of_question(&mut self, ui: &Ui) {
        let digits = [Key::Num1, Key::Num2, Key::Num3, Key::Num4];
        for (section, key) in Section::ALL.into_iter().zip(digits) {
            if pressed(ui, key) {
                self.turn_to(ui, section);
            }
        }
        let (Some(open), Some(look)) = (&mut self.app.open, &mut self.look) else {
            return;
        };
        if open.is_running() {
            if pressed(ui, Key::X) {
                let id = open.id;
                self.app.ask_first(Confirm::Cancel(id));
            }
            return;
        }
        match look.section {
            Section::Answer if pressed(ui, Key::T) => open.tokens ^= true,
            Section::Sent if pressed(ui, Key::N) => {
                self.app.turn_step(1);
            }
            Section::Sent if pressed(ui, Key::P) => {
                self.app.turn_step(-1);
            }
            _ if !open.can_follow() => {}
            _ if pressed(ui, Key::F) => {
                look.section = Section::Answer;
                look.wants_reply = true;
            }
            _ if pressed(ui, Key::E) => self.change_question(ui),
            _ => {}
        }
    }

    fn turn_to(&mut self, ui: &Ui, section: Section) {
        if let Some(look) = &mut self.look {
            look.section = section;
        }
        self.start_over(ui);
    }

    /// Shows another question of the conversation, and the same part of it.
    fn turn_question(&mut self, ui: &Ui, by: isize) {
        let section = self.look.as_ref().map(|look| look.section);
        if self.app.turn(by)
            && let (Some(open), Some(section)) = (&self.app.open, section)
        {
            self.look = Some(Look {
                section,
                ..Look::new(open.id)
            });
            self.start_over(ui);
        }
    }

    /// Goes to the field with the question that is open.
    fn change_question(&mut self, ui: &Ui) {
        let before = self.look.as_ref().map(|look| look.id);
        self.app.ask_again();
        let now = self.app.open.as_ref().map(|open| open.id);
        if now != before {
            self.look = now.map(|id| Look {
                wants_reply: true,
                ..Look::new(id)
            });
            self.start_over(ui);
        }
    }

    // --- drawing ----------------------------------------------------------------------

    pub fn question(&mut self, ui: &mut Ui) {
        let (Some(open), Some(look)) = (&self.app.open, &self.look) else {
            return;
        };
        let section = look.section;
        let Some(question) = open.question.value.clone() else {
            let note = open.question.note().unwrap_or_default();
            Tone::Careful.show(ui, note);
            return;
        };
        self.head(ui, &question);
        self.conversation(ui);
        let mut turn = None;
        ui.horizontal_wrapped(|ui| {
            for (index, part) in Section::ALL.into_iter().enumerate() {
                let name = format!("{} {}", index + 1, part.title());
                if ui.selectable_label(part == section, name).clicked() {
                    turn = Some(part);
                }
            }
            if section == Section::Answer
                && question.answer.is_some()
                && let Some(open) = &mut self.app.open
            {
                ui.separator();
                ui.checkbox(&mut open.tokens, "Tokens instead of names");
            }
        });
        ui.separator();
        // The field for the next question stays below the answer, unless there is no room
        // for both. Then it comes after the answer and scrolls with it.
        let has_room = ui.available_height() >= 220.0;
        if section == Section::Answer && has_room {
            let frame = Frame::new().inner_margin(Margin::symmetric(0, 6));
            Panel::bottom("reply")
                .frame(frame)
                .show(ui, |ui| self.reply(ui));
        }
        self.part(ui, section, &question, has_room);
        if let Some(part) = turn {
            self.turn_to(ui, part);
        }
    }

    /// What was asked, what became of it, and what can be done with it.
    fn head(&mut self, ui: &mut Ui, question: &Question) {
        let Some(open) = &self.app.open else { return };
        let (is_running, can_follow) = (open.is_running(), open.can_follow());
        let note = open
            .question
            .error
            .as_ref()
            .and_then(|_| open.question.note());
        let mut change = false;
        ui.horizontal_wrapped(|ui| {
            ui.heading(question.summary().heading());
            if ui.button("Refresh").clicked() {
                self.refresh();
            }
            if is_running && ui.button("Stop").clicked() {
                self.app.ask_first(Confirm::Cancel(question.id));
            }
            change = can_follow && ui.button("Change and ask again").clicked();
        });
        tone_of(question.state, question.summary().statements).show(ui, question.about());
        if let Some(note) = note {
            Tone::Careful.show(ui, note);
        }
        if change {
            self.change_question(ui);
        }
    }

    fn conversation(&mut self, ui: &mut Ui) {
        let place = self.app.open.as_ref().and_then(Open::place);
        let Some((at, of)) = place else { return };
        let mut by = 0;
        ui.horizontal_wrapped(|ui| {
            ui.label(format!("Question {at} of {of}"));
            for (name, step, is_there) in [
                ("Previous question", -1, at > 1),
                ("Next question", 1, at < of),
            ] {
                if ui.add_enabled(is_there, Button::new(name)).clicked() {
                    by = step;
                }
            }
        });
        if by != 0 {
            self.turn_question(ui, by);
        }
    }

    /// The field for a question that goes on from this one.
    fn reply(&mut self, ui: &mut Ui) {
        let Some(look) = &mut self.look else { return };
        let Some(form) = self.app.reply_mut() else {
            return;
        };
        let sent = ui.with_layout(Layout::right_to_left(Align::Min), |ui| {
            let send = look::link(ui.add_enabled(!form.sending, Button::new("Ask further")));
            let id = Id::new(("reply", look.id));
            let area = ScrollArea::vertical()
                .id_salt(id)
                .max_height(90.0)
                .auto_shrink([false, true]);
            let shown = area.show(ui, |ui| field(ui, id, form, REPLY, 1));
            let (text, enter) = shown.inner;
            look::name(ui, &text, REPLY);
            if std::mem::take(&mut look.wants_reply) {
                text.request_focus();
                self.fresh = false;
            }
            look::link(text);
            enter || send.clicked()
        });
        sending(ui, form);
        if sent.inner {
            self.app.submit_reply();
        }
    }

    fn part(&mut self, ui: &mut Ui, section: Section, question: &Question, has_room: bool) {
        let Some(open) = &self.app.open else { return };
        let id = (question.id, section.title());
        if section == Section::Usage {
            return told(ui, id, &open.usage, usage);
        }
        if let Some(reason) = question.no_answer() {
            ui.label(reason);
            return;
        }
        let Some(answer) = &question.answer else {
            return;
        };
        match section {
            Section::Answer => {
                let cited = pane(ui, id, |ui| {
                    // Long lines are hard to read.
                    ui.set_max_width(ui.available_width().min(820.0));
                    let asked = question.asked();
                    if clean_line(&asked) != question.title.line() {
                        ui.strong(asked);
                    }
                    let open = self.app.open.as_ref()?;
                    let cited = said(ui, open, answer, &mut self.fresh);
                    if !has_room {
                        ui.add_space(8.0);
                        self.reply(ui);
                    }
                    cited
                });
                if let Some(index) = cited {
                    self.app.open_citation(index);
                }
            }
            Section::Shown => told(ui, id, &open.shown, shown),
            Section::Sent => {
                let mut by = 0;
                if answer.steps > 1 {
                    ui.horizontal_wrapped(|ui| {
                        for (name, step) in [("Previous request", -1), ("Next request", 1)] {
                            if ui.button(name).clicked() {
                                by = step;
                            }
                        }
                    });
                }
                let step = open.sent.value.as_ref().map(|sent| sent.step);
                told(ui, (id, step), &open.sent, sent);
                if by != 0 {
                    self.app.turn_step(by);
                }
            }
            Section::Usage => {}
        }
    }
}

/// What the server said about a part, and why it is not all.
fn told<T>(ui: &mut Ui, id: impl Hash + Debug, load: &Load<T>, show: impl FnOnce(&mut Ui, &T)) {
    if let Some(note) = load.note() {
        Tone::Careful.show(ui, note);
    }
    if let Some(value) = &load.value {
        pane(ui, id, |ui| show(ui, value));
    }
}

/// Shows an answer. Returns the number of the source that the person wants to see.
fn said(ui: &mut Ui, open: &Open, answer: &Answer, fresh: &mut bool) -> Option<usize> {
    let mut wanted = None;
    if let Some(note) = open.names_note() {
        Tone::Careful.show(ui, note);
    } else if open.tokens {
        let note = "This is what the model wrote. It never sees the names.";
        Tone::Weak.show(ui, note);
    }
    if answer.statements.is_empty() {
        ui.label("What was found does not answer this.");
    }
    for (index, statement) in answer.statements.iter().enumerate() {
        let cited = block(ui, ("statement", index), |ui| {
            stated(ui, open, answer, statement, fresh)
        });
        wanted = wanted.or(cited);
    }
    let missing = answer.missing.as_str().trim();
    if !missing.is_empty() {
        ui.add_space(4.0);
        ui.strong(NOT_KNOWN);
        ui.label(open.read(missing));
    }
    if !answer.citations.is_empty() {
        ui.add_space(4.0);
        ui.strong("Sources");
    }
    for (index, citation) in answer.citations.iter().enumerate() {
        let link = block(ui, ("source", index), |ui| {
            let line = ui.horizontal_wrapped(|ui| {
                Tone::Weak.show(ui, citation.id.line());
                look::text_link(ui, open.read(&citation.about()))
            });
            line.inner
        });
        look::first(fresh, &link);
        if link.clicked() {
            wanted = Some(index);
        }
    }
    gaps(ui, &answer.gaps, |gap| open.read(gap));
    ui.add_space(4.0);
    for remark in answer.remarks() {
        Tone::Weak.show(ui, remark);
    }
    wanted
}

/// Shows a statement with a link for each of its sources.
fn stated(
    ui: &mut Ui,
    open: &Open,
    answer: &Answer,
    statement: &Statement,
    fresh: &mut bool,
) -> Option<usize> {
    let mut wanted = None;
    ui.horizontal_wrapped(|ui| {
        ui.label(open.read(statement.text.as_str().trim()));
        for id in &statement.evidence {
            let place = answer.citations.iter().position(|one| one.id == *id);
            let Some(index) = place else {
                Tone::Weak.show(ui, id.line());
                continue;
            };
            let about = open.read(&answer.citations[index].about());
            let link = look::text_link(ui, id.line());
            look::name(ui, &link, &format!("source {}: {about}", id.line()));
            look::first(fresh, &link);
            if link.on_hover_text(about).clicked() {
                wanted = Some(index);
            }
        }
    });
    wanted
}

fn shown(ui: &mut Ui, report: &ShownReport) {
    ui.strong("Shown to the model");
    ui.label(count(report.shown.len() as u64, "thing"));
    for thing in &report.shown {
        let id = thing.id.line();
        ui.label(format!("{id}, step {}: {}", thing.step, thing.about()));
    }
    ui.add_space(4.0);
    let until = when(report.expires_at);
    Tone::Weak.show(ui, format!("The server keeps this until {until}."));
}

fn sent(ui: &mut Ui, report: &SentReport) {
    let about = format!(
        "This is request {} of {} as it was sent. The server keeps it until {}.",
        report.step,
        report.steps,
        when(report.expires_at)
    );
    Tone::Weak.show(ui, about);
    ui.monospace(report.text.as_str());
}

fn usage(ui: &mut Ui, report: &UsageReport) {
    if report.totals.is_empty() {
        ui.label(NO_USAGE);
        return;
    }
    for total in &report.totals {
        ui.strong(total.name());
        ui.label(total.tokens());
        ui.label(total.cost());
        ui.add_space(4.0);
    }
    if let Some(unreported) = report.unreported() {
        Tone::Careful.show(ui, unreported);
    }
    ui.separator();
    for call in &report.calls {
        ui.label(call.about());
    }
    ui.add_space(4.0);
    Tone::Weak.show(ui, ESTIMATES);
}
