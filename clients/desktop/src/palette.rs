//! One field that finds conversations and commands.

use eframe::egui;
use egui::{Align2, Frame, Id, Key, Margin, Modal, Modifiers, ScrollArea, TextEdit, Ui, vec2};
use jiff::Timestamp;
use turul_sdk::app::{App, TOOLS, about, talks};
use turul_sdk::describe::ago;

use crate::chat::Row;
use crate::kit::{self, block, icon, keys, list_caption};
use crate::panel::title;
use crate::prefs::Theme;
use crate::sidebar::sign_of;
use crate::theme::{Tone, palette};
use crate::{Act, Place, icons};

/// How many conversations are listed at most.
const MOST: usize = 40;

#[derive(Default)]
pub struct Palette {
    text: String,
    at: usize,
}

/// What a person did in it.
pub enum Did {
    Nothing,
    Leave,
    Take(Box<Act>),
}

/// Something that can be chosen.
struct Entry {
    heading: String,
    about: String,
    trail: String,
    lead: char,
    sign: Option<(char, Tone)>,
    is_running: bool,
    act: Act,
}

/// A command, and the key that does the same if there is one.
fn command(lead: char, heading: &str, key: &str, act: Act) -> Entry {
    Entry {
        heading: heading.into(),
        about: String::new(),
        trail: if key.is_empty() {
            String::new()
        } else {
            keys(key)
        },
        lead,
        sign: None,
        is_running: false,
        act,
    }
}

fn commands() -> Vec<Entry> {
    let mut all = vec![
        command(icons::PLUS, "New question", "N", Act::New),
        command(icons::LOOK, "Look something up", "2", Act::LookUp),
        command(icons::KEY, "Accounts", "3", Act::Go(Place::Accounts)),
        command(icons::SETTINGS, "Settings", ",", Act::Go(Place::Settings)),
        command(icons::KEYBOARD, "Keyboard shortcuts", "/", Act::Shortcuts),
        command(
            icons::SIDEBAR,
            "Show or hide the conversations",
            "B",
            Act::Sidebar,
        ),
    ];
    all.extend(TOOLS.map(|tool| {
        let heading = format!("Look up: {}", title(tool));
        Entry {
            about: about(tool).into(),
            ..command(icons::tool(tool), &heading, "", Act::Find(tool))
        }
    }));
    all.extend(Theme::ALL.map(|(theme, name, sign)| {
        let heading = format!("Colours: {name}");
        command(sign, &heading, "", Act::Theme(theme))
    }));
    all.push(command(icons::SERVER, "Other server", "", Act::OtherServer));
    all.push(command(icons::LOG_OUT, "Sign out", "", Act::SignOut));
    all
}

/// True when all words are somewhere in the text.
fn has_words(text: &str, words: &str) -> bool {
    let text = text.to_lowercase();
    let words = words.to_lowercase();
    words.split_whitespace().all(|word| text.contains(word))
}

impl Palette {
    fn commands(&self) -> Vec<Entry> {
        let mut found = commands();
        if self.text.trim().is_empty() {
            // The others are found by their names.
            found.truncate(4);
        }
        found.retain(|entry| has_words(&format!("{} {}", entry.heading, entry.about), &self.text));
        found
    }

    fn talks(&self, app: &App) -> Vec<Entry> {
        let rows = app.history.value.as_deref().unwrap_or_default();
        let now = Timestamp::now();
        let talks = talks(rows).into_iter();
        let found = talks.filter(|talk| talk.is_about(&self.text)).take(MOST);
        let entries = found.map(|talk| {
            let newest = talk.newest();
            let time = ago(newest.created_at, now);
            Entry {
                heading: talk.heading(),
                about: format!("{}  {time}", newest.outcome()),
                trail: time,
                lead: icons::TALK,
                sign: sign_of(&talk),
                is_running: talk.is_running(),
                act: Act::Show(newest.id),
            }
        });
        entries.collect()
    }

    pub fn show(&mut self, ctx: &egui::Context, app: &App, is_new: bool) -> Did {
        let id = Id::new("palette");
        let window = ctx.content_rect();
        let top = (window.height() * 0.12).clamp(8.0, 110.0);
        let area = Modal::default_area(id).anchor(Align2::CENTER_TOP, vec2(0.0, top));
        let frame = Frame::popup(&ctx.global_style())
            .corner_radius(16)
            .inner_margin(Margin::same(8));
        let modal = Modal::new(id).area(area).frame(frame);
        let shown = modal.show(ctx, |ui| {
            ui.set_width((window.width() - 40.0).clamp(200.0, 640.0));
            self.content(ui, app, is_new, (window.height() - top - 90.0).max(80.0))
        });
        let leaves = shown.should_close();
        match shown.inner {
            Did::Nothing if leaves => Did::Leave,
            did => did,
        }
    }

    fn content(&mut self, ui: &mut Ui, app: &App, is_new: bool, room: f32) -> Did {
        let taken = |key| ui.input_mut(|input| input.consume_key(Modifiers::NONE, key));
        let (up, down) = (taken(Key::ArrowUp), taken(Key::ArrowDown));
        let enter = taken(Key::Enter);
        ui.horizontal(|ui| {
            ui.add_space(8.0);
            icon(ui, icons::SEARCH, 17.0, Tone::Weak);
            let field = TextEdit::singleline(&mut self.text)
                .id(Id::new("palette field"))
                .frame(Frame::new())
                .margin(Margin::symmetric(4, 8))
                .font(egui::FontId::proportional(15.5))
                .hint_text("Search or run a command")
                .desired_width(f32::INFINITY);
            let field = ui.add(field);
            kit::name(ui, &field, "Search");
            if is_new || !field.has_focus() {
                field.request_focus();
            }
            if field.changed() {
                self.at = 0;
            }
        });
        let line = palette(ui).line;
        let (rect, _) =
            ui.allocate_exact_size(vec2(ui.available_width(), 1.0), egui::Sense::hover());
        ui.painter().rect_filled(rect, 0, line);

        let parts = [
            ("Commands", self.commands()),
            ("Conversations", self.talks(app)),
        ];
        let all: usize = parts.iter().map(|(_, entries)| entries.len()).sum();
        let last = all.saturating_sub(1);
        self.at = self.at.min(last);
        if down {
            self.at = if self.at == last { 0 } else { self.at + 1 };
        }
        if up {
            self.at = self.at.checked_sub(1).unwrap_or(last);
        }
        let mut did = Did::Nothing;
        let room = room.min(460.0);
        let area = ScrollArea::vertical().max_height(room);
        area.min_scrolled_height(room).show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.spacing_mut().item_spacing.y = 1.0;
            let mut index = 0;
            for (name, entries) in parts {
                if entries.is_empty() {
                    continue;
                }
                ui.add_space(6.0);
                list_caption(ui, name);
                for entry in entries {
                    let is_chosen = index == self.at;
                    let row = Row {
                        id: Id::new(("palette", index)),
                        heading: &entry.heading,
                        about: &entry.about,
                        trail: &entry.trail,
                        lead: Some(entry.lead),
                        sign: entry.sign,
                        is_running: entry.is_running,
                        is_chosen,
                    };
                    let row = row.show(ui);
                    if is_chosen && (up || down) {
                        row.scroll_to_me(None);
                    }
                    if row.clicked() || (is_chosen && enter) {
                        did = Did::Take(Box::new(entry.act));
                    }
                    index += 1;
                }
            }
            if all == 0 {
                ui.add_space(10.0);
                ui.horizontal(|ui| {
                    ui.add_space(10.0);
                    Tone::Soft.show(ui, "Nothing here is called that.");
                });
                ui.add_space(6.0);
            }
            if app.next.is_some() && !app.history.loading {
                block(ui, "older", |ui| {
                    ui.add_space(4.0);
                    let older = kit::Press::new("Search older conversations, too");
                    if older.with(icons::DOWN).small().clicked(ui) {
                        did = Did::Take(Box::new(Act::Older));
                    }
                });
            }
        });
        did
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(text: &str) -> Vec<String> {
        let palette = Palette {
            text: text.into(),
            at: 0,
        };
        let commands = palette.commands().into_iter();
        commands.map(|entry| entry.heading).collect()
    }

    #[test]
    fn commands_are_found_by_any_of_their_words() {
        assert_eq!(names("").len(), 4);
        assert_eq!(names("sign out"), ["Sign out"]);
        assert_eq!(names("DARK col"), ["Colours: Dark"]);
        assert_eq!(names("server other"), ["Other server"]);
        assert!(names("look up").contains(&"Look up: Rows".to_owned()));
        assert_eq!(names("no such command"), Vec::<String>::new());
    }
}
