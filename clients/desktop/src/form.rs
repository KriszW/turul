//! Asking for a review.

use eframe::egui;
use egui::{ComboBox, Grid, Key, Response, TextEdit, Ui};
use turul_sdk::git::Uncommitted;
use turul_sdk::text::clean_line;

use crate::Window;
use crate::look::{self, Tone, pane};

/// A line of text with its name, for a grid with two columns.
fn field(ui: &mut Ui, name: &str, hint: &str, value: &mut String) -> Response {
    let name = ui.label(name);
    let field = TextEdit::singleline(value).hint_text(hint).desired_width(
        // The grid would otherwise grow with every frame.
        ui.available_width().clamp(140.0, 420.0),
    );
    let field = look::link(ui.add(field)).labelled_by(name.id);
    ui.end_row();
    field
}

impl Window {
    pub fn form(&mut self, ui: &mut Ui) {
        if let Some(path) = ui.input(|input| {
            let mut dropped = input.raw.dropped_files.iter();
            dropped.find_map(|file| file.path.clone())
        }) {
            self.app.form.repository = path.display().to_string();
            self.app.form.uncommitted = true;
        }
        ui.heading("New review");
        pane(ui, "form", |ui| {
            let (enter, is_typing) = self.fields(ui);
            self.about_profile(ui);
            ui.add_space(8.0);
            let is_sending = self.app.form.sending;
            ui.horizontal_wrapped(|ui| {
                let send = egui::Button::new("Ask for the review");
                let send = look::link(ui.add_enabled(!is_sending, send));
                if send.clicked() || enter {
                    self.app.submit();
                } else if self.app.form.sending {
                    Tone::Busy.show(ui, "Sending\u{2026}");
                }
            });
            if let Some(error) = &self.app.form.error {
                Tone::Bad.show(ui, error.sentence());
            }
            if self.app.form.uncommitted {
                // Every letter of a path would be another repository.
                if !is_typing && !self.app.form.sending && !self.app.form.is_work_current() {
                    self.app.read_work();
                }
                self.local_work(ui);
            }
        });
    }

    /// Returns whether Enter was pressed in a field, and whether one still has the focus.
    fn fields(&mut self, ui: &mut Ui) -> (bool, bool) {
        let mut all = Vec::new();
        Grid::new("fields").num_columns(2).show(ui, |ui| {
            let profiles = self.app.profiles.value.as_deref().unwrap_or_default();
            let form = &mut self.app.form;
            let name = ui.label("Profile");
            let chosen = clean_line(&form.profile);
            let shown = ComboBox::from_id_salt("profile")
                .selected_text(&chosen)
                .show_ui(ui, |ui| {
                    for profile in profiles {
                        let raw = profile.name.raw();
                        let is_chosen = form.profile == raw;
                        let choice = ui.selectable_label(is_chosen, profile.name.line());
                        if choice.clicked() {
                            form.profile = raw.to_owned();
                        }
                    }
                });
            shown.response.labelled_by(name.id);
            ui.end_row();
            let change = field(ui, "Change", "102 or main..next", &mut form.change);
            look::first(&mut self.fresh, &change);
            all.push(change);
            let hint = "SHOP-12 SHOP-15 (optional)";
            all.push(field(ui, "Tickets", hint, &mut form.tickets));
            let hint = "storefront=12 billing=main..next (optional)";
            all.push(field(ui, "Related changes", hint, &mut form.related));
            ui.label("Local work");
            look::link(ui.checkbox(&mut form.uncommitted, "send my uncommitted work"));
            ui.end_row();
            if form.uncommitted {
                let hint = "where Turul was started";
                all.push(field(ui, "Local repository", hint, &mut form.repository));
            }
        });
        if all.iter().any(Response::changed) {
            self.app.form.error = None;
        }
        let is_enter = ui.input(|input| input.key_pressed(Key::Enter));
        let sent = all.iter().find(|field| is_enter && field.lost_focus());
        // Sending may fail, and then the field is needed again.
        sent.inspect(|field| field.request_focus());
        let enter = sent.is_some();
        (enter, all.iter().any(Response::has_focus))
    }

    fn about_profile(&mut self, ui: &mut Ui) {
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
                if ui.button("Link them").clicked() {
                    let missing = self.app.missing();
                    self.app.link(&missing);
                }
            });
        }
    }

    fn local_work(&mut self, ui: &mut Ui) {
        ui.separator();
        ui.horizontal_wrapped(|ui| {
            ui.strong("Uncommitted work");
            if ui.button("Read again").clicked() {
                self.app.read_work();
            }
        });
        let work = &self.app.form.work;
        if let Some(note) = work.note() {
            Tone::Careful.show(ui, note);
        }
        if let Some(work) = &work.value {
            describe(ui, work);
        }
    }
}

fn describe(ui: &mut Ui, work: &Uncommitted) {
    ui.label(work.summary());
    if !work.skipped.is_empty() {
        Tone::Careful.show(ui, "Not sent, so the review will not see them:");
        for skipped in &work.skipped {
            Tone::Careful.show(ui, skipped.about());
        }
    }
    for file in &work.files {
        ui.monospace(file.about());
    }
}
