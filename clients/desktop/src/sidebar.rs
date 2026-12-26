//! The list of conversations, and the way to everything else.

use eframe::egui;
use egui::{FontId, Id, Layout, Margin, Panel, Popup, RectAlign, Sense, Ui, pos2, vec2};
use jiff::Timestamp;
use jiff::tz::TimeZone;
use turul_sdk::app::{App, Gate, Talk, talks, unfinished};
use turul_sdk::describe::{ago, day};
use turul_sdk::models::JobState;
use turul_sdk::text::clean_line;
use uuid::Uuid;

use crate::chat::Row;
use crate::kit::{self, Press, block, cut, from_right, list_caption, pane, ring, spinner};
use crate::theme::{Tone, medium, palette, semibold};
use crate::{Act, Place, icons};

/// The row of a conversation, so that the focus can go back to it.
pub fn row_of(conversation: Uuid) -> Id {
    Id::new(("conversation", conversation))
}

/// The conversation that is open, if any.
pub fn conversation(app: &App) -> Option<Uuid> {
    let open = app.open.as_ref()?;
    let question = open.question.value.as_ref();
    let known = question.map(|question| question.conversation);
    known.or_else(|| {
        let mut rows = app.history.value.iter().flatten();
        Some(rows.find(|row| row.id == open.id)?.conversation)
    })
}

pub fn show(ui: &mut Ui, app: &App, place: Place, has_keys: bool, acts: &mut Vec<Act>) {
    kit::bar(ui, |ui| {
        ui.add_space(4.0);
        kit::logo(ui, 24.0);
        ui.add_space(4.0);
        let name = egui::RichText::new("Turul").family(semibold()).size(15.5);
        ui.label(name);
        from_right(ui, |ui| {
            let hide = Press::icon(icons::SIDEBAR, "Hide the conversations").tone(Tone::Weak);
            if hide.clicked(ui) {
                acts.push(Act::Sidebar);
            }
        });
    });
    let sides = Margin::symmetric(8, 0);
    egui::Frame::new().inner_margin(sides).show(ui, |ui| {
        ui.spacing_mut().item_spacing.y = 1.0;
        ways(ui, app, place, acts);
    });
    ui.add_space(6.0);
    Panel::bottom("person")
        .resizable(false)
        .show_separator_line(false)
        .frame(egui::Frame::new().inner_margin(8))
        .show(ui, |ui| person(ui, app, place, acts));
    egui::CentralPanel::no_frame().show(ui, |ui| {
        pane(ui, "conversations", has_keys, |ui| {
            egui::Frame::new().inner_margin(sides).show(ui, |ui| {
                ui.spacing_mut().item_spacing.y = 1.0;
                list(ui, app, place, acts);
            });
        });
    });
}

/// The places and the commands that are needed most.
fn ways(ui: &mut Ui, app: &App, place: Place, acts: &mut Vec<Act>) {
    let is_new = place == Place::Chat && app.open.is_none();
    let (new_keys, search_keys) = (kit::keys("N"), kit::keys("K"));
    let new = Press::new("New question").with(icons::PLUS);
    if new.trail(&new_keys).chosen(is_new).wide().clicked(ui) {
        acts.push(Act::New);
    }
    let search = Press::new("Search").with(icons::SEARCH);
    if search.trail(&search_keys).wide().clicked(ui) {
        acts.push(Act::Palette);
    }
    let look = Press::new("Look something up").with(icons::LOOK);
    if look.wide().clicked(ui) {
        acts.push(Act::LookUp);
    }
    let accounts = app.accounts.value.as_deref().unwrap_or_default();
    let missing = accounts.iter().filter(|account| !account.linked).count();
    let missing = format!("{missing} not linked");
    let mut way = Press::new("Accounts").with(icons::KEY);
    if accounts.iter().any(|account| !account.linked) {
        way = way.trail(&missing);
    }
    if way.chosen(place == Place::Accounts).wide().clicked(ui) {
        acts.push(Act::Go(Place::Accounts));
    }
}

fn list(ui: &mut Ui, app: &App, place: Place, acts: &mut Vec<Act>) {
    let history = &app.history;
    if history.error.is_some()
        && let Some(note) = history.note()
    {
        Tone::Careful.small(ui, note);
        if Press::new("Try again").small().clicked(ui) {
            acts.push(Act::RefreshHistory);
        }
    }
    let Some(rows) = &history.value else {
        if history.error.is_none() {
            ui.horizontal(|ui| {
                ui.add_space(8.0);
                spinner(ui, 14.0);
                Tone::Weak.small(ui, "Reading your questions\u{2026}");
            });
        }
        return;
    };
    if rows.is_empty() {
        ui.add_space(8.0);
        Tone::Weak.small(ui, "Your questions will be here.");
        return;
    }
    let now = Timestamp::now().to_zoned_datetime(TimeZone::system());
    let chosen = conversation(app).filter(|_| place == Place::Chat);
    let mut last = "";
    for talk in talks(rows) {
        let part = day(talk.newest().created_at, &now);
        if part != last {
            last = part;
            ui.add_space(8.0);
            list_caption(ui, part);
        }
        if row(ui, &talk, chosen == Some(talk.id), now.timestamp()).clicked() {
            acts.push(Act::Show(talk.newest().id));
        }
    }
    if app.next.is_some() {
        ui.add_space(6.0);
        let more = Press::new("Older conversations").with(icons::DOWN);
        if history.loading {
            ui.horizontal(|ui| {
                ui.add_space(8.0);
                spinner(ui, 14.0);
            });
        } else if more.small().clicked(ui) {
            acts.push(Act::Older);
        }
    }
    ui.add_space(8.0);
}

fn row(ui: &mut Ui, talk: &Talk<'_>, is_chosen: bool, now: Timestamp) -> egui::Response {
    let newest = talk.newest();
    let time = ago(newest.created_at, now);
    let outcome = newest.outcome();
    Row {
        lead: None,
        id: row_of(talk.id),
        heading: &talk.heading(),
        about: &format!("{outcome}  {time}"),
        trail: &time,
        sign: sign_of(talk),
        is_running: talk.is_running(),
        is_chosen,
    }
    .show(ui)
}

/// A sign for what did not go well. Everything else needs none.
pub fn sign_of(talk: &Talk<'_>) -> Option<(char, Tone)> {
    let newest = talk.newest();
    match (newest.state, newest.statements) {
        _ if newest.withheld => Some((icons::LOCK, Tone::Weak)),
        (JobState::Failed | JobState::Interrupted, _) => Some((icons::FAILED, Tone::Bad)),
        (JobState::Completed, None | Some(0)) => Some((icons::UNKNOWN, Tone::Careful)),
        _ => None,
    }
}

/// Who is signed in, and where.
fn person(ui: &mut Ui, app: &App, place: Place, acts: &mut Vec<Act>) {
    if let Some(work) = app.history.value.as_deref().and_then(unfinished) {
        ui.horizontal(|ui| {
            ui.add_space(6.0);
            spinner(ui, 13.0);
            Tone::Busy.small(ui, work);
        });
        ui.add_space(4.0);
    }
    let Gate::Open(me) = &app.gate else { return };
    let subject = me.subject.line();
    let server = clean_line(app.server());
    let short = server.trim_start_matches("https://").to_owned();
    ui.horizontal(|ui| {
        ui.spacing_mut().item_spacing.x = 2.0;
        let size = vec2(ui.available_width() - 34.0, 44.0);
        let (rect, _) = ui.allocate_exact_size(size, Sense::hover());
        let name = format!("{subject} at {server}");
        let card = kit::area(ui, Id::new("person"), rect, &name);
        let palette = palette(ui);
        if card.hovered() || Popup::is_id_open(ui.ctx(), Popup::default_response_id(&card)) {
            ui.painter().rect_filled(rect, 9, palette.hover);
        }
        ring(ui, &card, 9);
        let middle = pos2(rect.left() + 22.0, rect.center().y);
        ui.painter().circle_filled(middle, 14.0, palette.select);
        let letter = subject.chars().next().unwrap_or('?').to_uppercase();
        let font = FontId::new(13.0, semibold());
        let align = egui::Align2::CENTER_CENTER;
        ui.painter()
            .text(middle, align, letter, font, palette.accent);
        let left = rect.left() + 44.0;
        let room = rect.width() - 50.0;
        let line = |y: f32| pos2(left, rect.top() + y);
        let font = FontId::new(13.5, medium());
        cut(ui, line(14.0), room, &subject, font, palette.text);
        let font = FontId::proportional(12.0);
        cut(ui, line(31.0), room, &short, font, palette.weak);
        menu(&card, acts);
        ui.with_layout(Layout::right_to_left(egui::Align::Center), |ui| {
            let settings = Press::icon(icons::SETTINGS, "Settings").tone(Tone::Weak);
            if settings.chosen(place == Place::Settings).clicked(ui) {
                acts.push(Act::Go(Place::Settings));
            }
        });
    });
}

fn menu(card: &egui::Response, acts: &mut Vec<Act>) {
    let popup = Popup::menu(card).align(RectAlign::TOP_START).width(230.0);
    popup.show(|ui| {
        for (sign, name, act) in [
            (icons::KEYBOARD, "Keyboard shortcuts", Act::Shortcuts),
            (icons::SERVER, "Other server", Act::OtherServer),
            (icons::LOG_OUT, "Sign out", Act::SignOut),
        ] {
            block(ui, name, |ui| {
                if Press::new(name).with(sign).wide().clicked(ui) {
                    acts.push(act);
                }
            });
        }
    });
}

#[cfg(test)]
mod tests {
    use serde_json::json;
    use turul_sdk::models::QuestionSummary;

    use super::*;

    fn sign(state: &str, statements: Option<u64>, withheld: bool) -> Option<Tone> {
        let row: QuestionSummary = serde_json::from_value(json!({
            "id": Uuid::nil(), "conversation": Uuid::nil(), "profile": "backend",
            "title": "x", "state": state, "statements": statements, "withheld": withheld,
            "created_at": "2026-01-01T00:00:00Z", "finished_at": null, "failure": null,
        }))
        .expect("a question");
        let rows = [row];
        sign_of(&talks(&rows)[0]).map(|(_, tone)| tone)
    }

    #[test]
    fn only_what_did_not_go_well_has_a_sign() {
        assert_eq!(sign("completed", Some(2), false), None);
        assert_eq!(sign("running", None, false), None);
        assert_eq!(sign("cancelled", None, false), None);
        assert_eq!(sign("completed", Some(0), false), Some(Tone::Careful));
        assert_eq!(sign("failed", None, false), Some(Tone::Bad));
        assert_eq!(sign("completed", None, true), Some(Tone::Weak));
    }
}
