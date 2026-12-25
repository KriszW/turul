//! The reviews that this person asked for.

use eframe::egui;
use egui::{Id, Key, Ui};
use turul_sdk::app::Question;
use turul_sdk::describe::{short, when};

use crate::look::{self, Cell, Tone, columns, pane, pressed, row, tone_of};
use crate::{Place, Window};

impl Window {
    pub fn history(&mut self, ui: &mut Ui) {
        let mut place = None;
        ui.horizontal_wrapped(|ui| {
            ui.heading("Reviews");
            if ui.button("Refresh").clicked() {
                self.app.refresh_history();
            }
        });
        if let Some(note) = self.app.history.note() {
            Tone::Careful.show(ui, note);
        }
        let accounts = self.app.accounts.value.as_deref().unwrap_or_default();
        if !accounts.is_empty() && accounts.iter().all(|account| !account.linked) {
            ui.horizontal_wrapped(|ui| {
                Tone::Careful.show(ui, "No account is linked yet.");
                if ui.button("Link accounts").clicked() {
                    place = Some(Place::Accounts);
                }
            });
        }
        let rows = self.app.history.value.as_deref().unwrap_or_default();
        if self.app.history.value.is_some() && rows.is_empty() {
            ui.label("There are no reviews yet.");
            let ask = ui.button("Ask for a review");
            look::first(&mut self.fresh, &ask);
            if ask.clicked() {
                place = Some(Place::NewReview);
            }
        }
        let is_wide = ui.available_width() >= 620.0;
        let names = [
            (1.0, "Review"),
            (1.6, "Asked"),
            (1.3, "Profile"),
            (3.4, "Change"),
            (2.7, "Result"),
        ];
        let first = if is_wide { 0 } else { 3 };
        if !rows.is_empty() {
            columns(ui, &names[first..]);
        }
        let mut open = None;
        let mut stop = None;
        let mut older = false;
        pane(ui, "history", |ui| {
            ui.spacing_mut().item_spacing.y = 0.0;
            for review in rows {
                let texts = [
                    (short(review.id), Tone::Weak),
                    (when(review.created_at), Tone::Weak),
                    (review.profile.line(), Tone::Plain),
                    (review.heading(), Tone::Plain),
                    (review.outcome(), tone_of(review.state, review.findings)),
                ];
                let cells: Vec<_> = names
                    .iter()
                    .zip(texts)
                    .map(|((share, _), (text, tone))| Cell::new(*share, text, tone))
                    .collect();
                let id = Id::new(("review", review.id));
                let shown = row(ui, id, &cells, first);
                look::first(&mut self.fresh, &shown);
                if shown.clicked() {
                    open = Some(review.id);
                }
                if shown.has_focus() && !review.state.is_final() && pressed(ui, Key::X) {
                    stop = Some(review.id);
                }
            }
            if self.app.next.is_some() {
                ui.add_space(6.0);
                older = look::link(ui.button("Older reviews")).clicked();
            }
        });
        if let Some(id) = open {
            self.app.show(id);
            self.start_over(ui);
        }
        if let Some(id) = stop {
            self.app.ask(Question::Cancel(id));
        }
        if older {
            self.app.more_history();
        }
        if let Some(place) = place {
            self.go(ui, place);
        }
    }
}
