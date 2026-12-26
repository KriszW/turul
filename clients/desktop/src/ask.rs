//! Asking a question, and the questions that were asked before.

use eframe::egui;
use egui::{ComboBox, Event, Id, Key, KeyboardShortcut, Modifiers, Response, TextEdit, Ui};
use turul_sdk::app::{Confirm, Form};
use turul_sdk::describe::when;
use turul_sdk::text::clean_line;
use uuid::Uuid;

use crate::Window;
use crate::look::{self, Cell, Tone, block, columns, pane, pressed, row, tone_of};

/// Stands before a question that goes on from another one.
pub const FOLLOWS: &str = "\u{bb}";

/// The row of a question in the list.
pub fn row_of(question: Uuid) -> Id {
    Id::new(("question", question))
}

/// A field for a question. Returns it, and whether the question should be sent: Enter does
/// that, and Shift+Enter starts a new line.
pub fn field(ui: &mut Ui, id: Id, form: &mut Form, hint: &str, rows: usize) -> (Response, bool) {
    let sending = form.sending;
    let is_sent = ui.memory(|memory| memory.has_focus(id)) && enter(ui);
    let text = TextEdit::multiline(&mut form.text)
        .id(id)
        .hint_text(hint)
        .desired_rows(rows)
        .desired_width(f32::INFINITY)
        .interactive(!sending)
        .return_key(KeyboardShortcut::new(Modifiers::SHIFT, Key::Enter));
    let text = ui.add(text);
    if text.changed() {
        form.error = None;
    }
    // Sending may fail, and then the field is needed again.
    let was_sending = ui.data_mut(|data| {
        let last = data.get_temp_mut_or_default::<bool>(id);
        std::mem::replace(last, sending)
    });
    let is_free = ui.memory(|memory| memory.focused().is_none());
    if was_sending && !sending && form.error.is_some() && is_free {
        text.request_focus();
    }
    (text, is_sent && !sending)
}

/// Takes Enter, unless it is meant for a new line. A key that is held down sends once.
fn enter(ui: &Ui) -> bool {
    let mut is_pressed = false;
    ui.input_mut(|input| {
        input.events.retain(|event| match event {
            Event::Key {
                key: Key::Enter,
                pressed: true,
                repeat,
                modifiers,
                ..
            } if !modifiers.shift => {
                is_pressed |= !repeat;
                false
            }
            _ => true,
        });
    });
    is_pressed
}

/// What became of the question in a field.
pub fn sending(ui: &mut Ui, form: &Form) {
    if form.sending {
        Tone::Busy.show(ui, "Sending\u{2026}");
    } else if let Some(error) = &form.error {
        Tone::Bad.show(ui, error.sentence());
    }
}

impl Window {
    pub fn ask(&mut self, ui: &mut Ui) {
        pane(ui, "ask", |ui| {
            self.new_question(ui);
            ui.separator();
            self.questions(ui);
        });
    }

    fn new_question(&mut self, ui: &mut Ui) {
        let id = Id::new("new question");
        let rows = self.app.history.value.as_deref().unwrap_or_default();
        // An empty field has no use for this key, and the list is what lies below.
        if let Some(first) = rows.first()
            && self.app.form.text.is_empty()
            && ui.memory(|memory| memory.has_focus(id))
            && ui.input_mut(|input| input.consume_key(Modifiers::NONE, Key::ArrowDown))
        {
            ui.memory_mut(|memory| memory.request_focus(row_of(first.id)));
        }
        let name = ui.heading("Question");
        let is_low = ui.ctx().content_rect().height() < 400.0;
        let hint = "Ask anything about the business";
        let rows = if is_low { 2 } else { 3 };
        let (text, enter) = field(ui, id, &mut self.app.form, hint, rows);
        look::first(&mut self.fresh, &text.labelled_by(name.id));
        ui.horizontal_wrapped(|ui| {
            self.choose_profile(ui);
            let send = egui::Button::new("Ask this question");
            let send = look::link(ui.add_enabled(!self.app.form.sending, send));
            if send.clicked() || enter {
                self.app.submit();
            }
        });
        sending(ui, &self.app.form);
        if let Some(obstacle) = self.app.obstacle() {
            Tone::Careful.show(ui, obstacle);
        }
        self.about_profile(ui);
    }

    /// What is asked and what is looked up use the same profile.
    pub fn choose_profile(&mut self, ui: &mut Ui) {
        let profiles = self.app.profiles.value.as_deref().unwrap_or_default();
        let form = &mut self.app.form;
        let name = ui.label("Profile");
        let shown = ComboBox::from_id_salt("profile")
            .selected_text(clean_line(&form.profile))
            .show_ui(ui, |ui| {
                for profile in profiles {
                    let raw = profile.name.raw();
                    let choice = ui.selectable_label(form.profile == raw, profile.name.line());
                    if choice.clicked() {
                        form.profile = raw.to_owned();
                    }
                }
            });
        shown.response.labelled_by(name.id);
    }

    pub fn about_profile(&mut self, ui: &mut Ui) {
        if let Some(note) = self.app.profiles.note() {
            Tone::Careful.show(ui, note);
        } else if self.app.profiles.value.as_ref().is_some_and(Vec::is_empty) {
            Tone::Careful.show(ui, "You may not use any profile.");
        }
        let Some(profile) = self.app.profile() else {
            return;
        };
        if !profile.description.is_empty() {
            ui.label(profile.description.line());
        }
        Tone::Weak.show(ui, profile.about());
        if let Some(missing) = profile.missing() {
            ui.horizontal_wrapped(|ui| {
                Tone::Careful.show(ui, missing);
                if look::link(ui.button("Link them")).clicked() {
                    let missing = self.app.missing();
                    self.app.link(&missing);
                }
            });
        }
    }

    fn questions(&mut self, ui: &mut Ui) {
        ui.horizontal_wrapped(|ui| {
            ui.heading("Your questions");
            if look::link(ui.button("Refresh")).clicked() {
                self.app.refresh_history();
            }
        });
        if let Some(note) = self.app.history.note() {
            Tone::Careful.show(ui, note);
        }
        let rows = self.app.history.value.as_deref().unwrap_or_default();
        if rows.is_empty() {
            if self.app.history.value.is_some() {
                ui.label("You have not asked anything yet.");
            }
            return;
        }
        let names = [
            (1.6, "Asked"),
            (1.2, "Profile"),
            (4.0, "Question"),
            (2.4, "Result"),
        ];
        let is_wide = ui.available_width() >= 620.0;
        let first = if is_wide { 0 } else { 2 };
        columns(ui, &names[first..]);
        let mut open = None;
        let mut stop = None;
        ui.scope(|ui| {
            ui.spacing_mut().item_spacing.y = 0.0;
            for question in rows {
                let mut asked = question.heading();
                if question.conversation != question.id {
                    asked = format!("{FOLLOWS} {asked}");
                }
                let texts = [
                    (when(question.created_at), Tone::Weak),
                    (question.profile.line(), Tone::Plain),
                    (asked, Tone::Plain),
                    (
                        question.outcome(),
                        tone_of(question.state, question.statements),
                    ),
                ];
                let cells: Vec<_> = names
                    .iter()
                    .zip(texts)
                    .map(|((share, _), (text, tone))| Cell::new(*share, text, tone))
                    .collect();
                let shown = row(ui, row_of(question.id), &cells, first);
                if shown.clicked() {
                    open = Some(question.id);
                }
                if shown.has_focus() && !question.state.is_final() && pressed(ui, Key::X) {
                    stop = Some(question.id);
                }
            }
        });
        if self.app.next.is_some() {
            let older = block(ui, "older", |ui| look::link(ui.button("Older questions")));
            if older.clicked() {
                self.app.more_history();
            }
        }
        if let Some(id) = open {
            self.app.show(id);
        }
        if let Some(id) = stop {
            self.app.ask_first(Confirm::Cancel(id));
        }
    }
}
