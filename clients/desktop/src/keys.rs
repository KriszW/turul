//! What the keyboard does in the whole window.

use eframe::egui;
use egui::{Event, Key, Modifiers, Popup, Ui, ViewportCommand};
use turul_sdk::app::{Confirm, Section, talks};
use uuid::Uuid;

use crate::composer::{self, last_question};
use crate::kit::pressed;
use crate::sidebar;
use crate::turn::written;
use crate::window::{Over, Window};
use crate::{Act, Place, dialogs};

fn command(ui: &Ui, key: Key) -> bool {
    ui.input_mut(|input| input.consume_key(Modifiers::COMMAND, key))
}

pub fn quit(ui: &Ui) {
    if command(ui, Key::Q) {
        ui.ctx().send_viewport_cmd(ViewportCommand::Close);
    }
}

/// Text that a person writes, and not a space that presses a button.
fn is_writing(ui: &Ui) -> bool {
    ui.input(|input| {
        let mut events = input.events.iter();
        events.any(|event| matches!(event, Event::Text(text) if !text.trim().is_empty()))
    })
}

impl Window {
    pub fn keys(&mut self, ui: &Ui, acts: &mut Vec<Act>) {
        quit(ui);
        if dialogs::name(&self.app).is_some() {
            return;
        }
        let is_used = ui.input(|input| input.pointer.any_pressed())
            || ui.memory(|memory| memory.focused().is_some());
        if is_used {
            self.fresh = false;
            self.chat.composer.wants_focus = false;
        }
        if command(ui, Key::R) || pressed(ui, Key::F5) {
            self.refresh();
        }
        if !self.is_open() {
            return;
        }
        if self.keys_of_over(ui, acts) {
            return;
        }
        for (key, act) in [
            (Key::N, Act::New),
            (Key::B, Act::Sidebar),
            (Key::Num1, Act::Go(Place::Chat)),
            (Key::Num2, Act::LookUp),
            (Key::Num3, Act::Go(Place::Accounts)),
            (Key::Comma, Act::Go(Place::Settings)),
        ] {
            if command(ui, key) {
                acts.push(act);
            }
        }
        for (key, by) in [(Key::PageUp, -1), (Key::PageDown, 1)] {
            if command(ui, key)
                && let Some(id) = self.neighbour(by)
            {
                acts.push(Act::Show(id));
            }
        }
        self.keys_of_chat(ui, acts);
        // An open list closes with the same key.
        if !Popup::is_any_open(ui.ctx()) && pressed(ui, Key::Escape) {
            self.leave(acts);
        }
    }

    /// Returns whether something is on top, which has the keyboard then.
    fn keys_of_over(&mut self, ui: &Ui, acts: &mut Vec<Act>) -> bool {
        let is_palette = matches!(self.over, Some((Over::Palette(_), ..)));
        let is_shortcuts = matches!(self.over, Some((Over::Shortcuts, ..)));
        if command(ui, Key::K) {
            if is_palette {
                self.close_over(ui);
            } else {
                acts.push(Act::Palette);
            }
        }
        if command(ui, Key::Slash) {
            if is_shortcuts {
                self.close_over(ui);
            } else {
                acts.push(Act::Shortcuts);
            }
        }
        self.over.is_some()
    }

    fn keys_of_chat(&mut self, ui: &Ui, acts: &mut Vec<Act>) {
        if self.place != Place::Chat || self.is_covered || self.drawer {
            return;
        }
        for (key, by) in [(Key::ArrowUp, -1), (Key::ArrowDown, 1)] {
            if ui.input_mut(|input| input.consume_key(Modifiers::ALT, key)) {
                self.chat.step(by);
            }
        }
        let copies = ui.input_mut(|input| {
            // The window system makes a command of its own out of these keys.
            let is_copied = input.modifiers.shift && input.events.contains(&Event::Copy);
            input.consume_key(Modifiers::COMMAND | Modifiers::SHIFT, Key::C) || is_copied
        });
        if copies && let Some(text) = self.last_answer() {
            acts.push(Act::Copy(text, "The last answer"));
        }
        if is_writing(ui) && !ui.ctx().text_edit_focused() && !Popup::is_any_open(ui.ctx()) {
            let field = composer::field_of(&self.app);
            ui.memory_mut(|memory| memory.request_focus(field));
        }
    }

    fn last_answer(&self) -> Option<String> {
        let open = self.app.opened(last_question(&self.app)?)?;
        Some(written(open, open.answer()?))
    }

    /// Goes one step back.
    fn leave(&mut self, acts: &mut Vec<Act>) {
        let is_problem = self.app.notice.as_ref().is_some_and(|it| it.is_problem);
        let running = self.app.open.as_ref().filter(|open| open.is_running());
        if is_problem {
            self.app.notice = None;
        } else if self.drawer {
            acts.push(Act::Sidebar);
        } else if self.place != Place::Chat {
            acts.push(Act::Go(Place::Chat));
        } else if self.chat.composer.close_commands(&self.app) {
            self.chat.composer.wants_focus = true;
        } else if self.app.depth() > 0 {
            acts.push(Act::Back);
        } else if self.side.is_some() {
            acts.push(Act::ClosePanel);
        } else if let Some(id) = running.map(|open| open.id) {
            self.app.ask_first(Confirm::Cancel(id));
        } else {
            self.chat.composer.wants_focus = true;
        }
    }

    /// The conversation before or after the open one in the list.
    fn neighbour(&self, by: isize) -> Option<Uuid> {
        let talks = talks(self.app.history.value.as_deref()?);
        let open = sidebar::conversation(&self.app);
        let at = open.and_then(|open| talks.iter().position(|talk| talk.id == open));
        let next = match at {
            Some(at) => at.checked_add_signed(by)?,
            None => 0,
        };
        Some(talks.get(next)?.newest().id)
    }

    /// Reads what is shown again.
    pub fn refresh(&mut self) {
        if !self.is_open() {
            self.app.check_sign_in();
            return;
        }
        match self.place {
            Place::Accounts => self.app.refresh_accounts(),
            Place::Settings => {}
            Place::Chat => {
                self.app.refresh_history();
                if self.has_panel() {
                    self.refresh_panel();
                }
                if self.app.open.is_some() {
                    self.app.refresh_with(Section::Answer);
                } else {
                    self.app.refresh_profiles();
                }
            }
        }
    }

    pub fn refresh_panel(&mut self) {
        if self.app.page().is_some() {
            self.app.refresh_page();
        } else if let Some((id, section)) = self.details() {
            self.app.refresh_part(id, section);
        } else {
            self.app.refresh_sources();
        }
    }
}
