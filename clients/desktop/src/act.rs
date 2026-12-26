//! Does what a person wants.

use eframe::egui;
use egui::Ui;
use turul_sdk::app::{Confirm, Field, Section};
use turul_sdk::text::clean_line;

use crate::composer::{self, field_of, put_cursor_at_end};
use crate::palette::Palette;
use crate::panel::Side;
use crate::prefs::Prefs;
use crate::window::{Over, Window, surrender_focus};
use crate::{Act, Place};

impl Window {
    pub fn act(&mut self, ui: &Ui, act: Act, prefs: &mut Prefs) {
        match act {
            Act::New => {
                self.app.close_question();
                self.write(ui);
            }
            Act::Show(id) => {
                self.chat.awaits = false;
                self.app.show(id);
                self.write(ui);
            }
            Act::Go(place) => self.go(ui, place),
            Act::Palette => self.open_over(ui, Over::Palette(Palette::default())),
            Act::Shortcuts => self.open_over(ui, Over::Shortcuts),
            Act::Sidebar if self.is_narrow => {
                self.drawer = !self.drawer;
                self.give_back(ui, None);
                self.is_back = !self.drawer;
            }
            Act::Sidebar => prefs.sidebar = !prefs.sidebar,
            Act::Theme(theme) => prefs.theme = theme,
            Act::Copy(text, what) => {
                ui.ctx().copy_text(text);
                self.news = None;
                self.app.tell(format!("{what} has been copied."));
            }
            Act::Older => self.app.more_history(),
            Act::Refresh => {
                self.app.refresh_with(Section::Answer);
                self.app.refresh_history();
            }
            Act::RefreshHistory => {
                self.app.refresh_history();
                self.app.refresh_profiles();
            }
            Act::Link(names) => self.app.link(&names),
            Act::Type(account) => self.app.type_credential(*account),
            Act::Check(names) => self.app.check_accounts(names),
            Act::Unlink(name) => self.app.ask_first(Confirm::Unlink(name)),
            Act::SignOut => self.app.ask_first(Confirm::SignOut),
            Act::OtherServer => self.wants_other_server = true,
            act => self.act_in_chat(ui, act),
        }
    }

    fn act_in_chat(&mut self, ui: &Ui, act: Act) {
        match act {
            Act::Suggest(text) => {
                let field = field_of(&self.app);
                if let Some(form) = self.app.draft_mut() {
                    put_cursor_at_end(ui, field, &text);
                    form.text = text;
                    form.error = None;
                }
                self.write(ui);
            }
            Act::Submit => self.submit(ui),
            Act::Stop(id) => {
                self.app.ask_first(Confirm::Cancel(id));
                self.app.confirm();
            }
            Act::Retry(id) => {
                self.app.retry(id);
                self.chat.awaits = self.app.draft().is_some_and(|form| form.sending);
            }
            Act::Change(id) => {
                self.chat.awaits = false;
                if self.app.change(id) {
                    self.write(ui);
                    let text = self.app.draft().map_or("", |form| form.text.as_str());
                    put_cursor_at_end(ui, field_of(&self.app), text);
                }
            }
            Act::ReplyFrom(id) => {
                self.chat.stays = self.app.open.as_ref().is_none_or(|open| open.id != id);
                self.app.show(id);
                self.write(ui);
            }
            Act::Tokens(tokens) => self.app.show_tokens(tokens),
            Act::Fold(fold, is_unfolded) => self.chat.fold(fold, is_unfolded),
            Act::Profile(name) => {
                self.app.form.profile = name;
                self.app.form.error = None;
                self.write(ui);
            }
            Act::Detach(index) => {
                if let Some(form) = self.app.draft_mut()
                    && index < form.lookups.len()
                {
                    form.lookups.remove(index);
                }
                self.write(ui);
            }
            act => self.act_in_panel(ui, act),
        }
    }

    fn act_in_panel(&mut self, ui: &Ui, act: Act) {
        match act {
            Act::LookUp => self.open_side(ui, Side::LookUp),
            Act::Find(tool) => {
                self.app.finder.tool = tool;
                self.app.finder.error = None;
                self.open_side(ui, Side::LookUp);
            }
            Act::Aim(tool, source, table) => {
                let finder = &mut self.app.finder;
                finder.tool = tool;
                finder.error = None;
                source.raw().clone_into(finder.value_mut(Field::Source));
                if let Some(table) = table {
                    table.raw().clone_into(finder.value_mut(Field::Table));
                }
                self.open_side(ui, Side::LookUp);
            }
            Act::LookItUp => self.app.look_up(),
            Act::Evidence(question, id) => {
                self.close_pages();
                self.side = None;
                self.app.open_evidence(question, &id);
            }
            Act::Details(id, section) => match &mut self.side {
                // Only another part of the same.
                Some((side @ Side::Details(..), _)) if self.app.depth() == 0 => {
                    *side = Side::Details(id, section);
                }
                _ => self.open_side(ui, Side::Details(id, section)),
            },
            Act::Step(id, by) => {
                self.app.turn_step_of(id, by);
            }
            Act::OpenItem(index) => self.app.open_item(index),
            Act::OpenPart(part) => self.app.open_part(part),
            Act::Bring(index) => self.bring(ui, index),
            Act::Back => {
                self.app.back();
            }
            Act::ClosePanel => self.close_panel(ui),
            Act::Reread if self.place == Place::Chat => self.refresh_panel(),
            Act::Reread => self.refresh(),
            _ => {}
        }
    }

    // --- going somewhere --------------------------------------------------------------

    /// Goes to the field for questions.
    fn write(&mut self, ui: &Ui) {
        self.place = Place::Chat;
        self.drawer = false;
        if self.is_covered {
            self.close_pages();
            self.side = None;
        }
        self.fresh = false;
        surrender_focus(ui);
        self.chat.composer.wants_focus = true;
    }

    fn go(&mut self, ui: &Ui, place: Place) {
        if place == Place::Chat {
            self.write(ui);
            return;
        }
        self.place = place;
        self.drawer = false;
        self.start_over(ui);
        if place == Place::Accounts {
            self.app.refresh_accounts();
        }
    }

    fn close_pages(&mut self) {
        self.app.close_pages();
        self.views.clear();
    }

    fn open_side(&mut self, ui: &Ui, side: Side) {
        let before = match self.side {
            Some((_, before)) => before,
            None => ui.memory(egui::Memory::focused),
        };
        self.close_pages();
        self.place = Place::Chat;
        self.drawer = false;
        self.side = Some((side, before));
        self.start_over(ui);
    }

    fn close_panel(&mut self, ui: &Ui) {
        let page = self.views.first().and_then(|view| view.from);
        let before = self.side.map_or(page, |(_, before)| before);
        self.close_pages();
        self.side = None;
        self.give_back(ui, before);
    }

    // --- asking -----------------------------------------------------------------------

    fn submit(&mut self, ui: &Ui) {
        let Some(form) = self.app.draft().filter(|form| !form.sending) else {
            return;
        };
        let text = form.text.clone();
        if let Some((tool, about)) = composer::command(&text) {
            composer::fill(&mut self.app.finder, tool, about);
            self.look_up_from_field(ui);
            return;
        }
        let open = self.app.open.as_ref();
        match open.map(turul_sdk::app::Open::is_running) {
            None => self.app.submit(),
            Some(false) => self.app.submit_reply(),
            Some(true) => {
                self.app.tell("Wait for the answer, or stop it first.");
                return;
            }
        }
        self.chat.awaits = self.app.draft().is_some_and(|form| form.sending);
    }

    /// Looks up what a command in the field for questions says.
    fn look_up_from_field(&mut self, ui: &Ui) {
        self.close_pages();
        self.app.look_up();
        let error = self.app.finder.error.take();
        let is_known = error.is_none();
        let field = field_of(&self.app);
        if let Some(form) = self.app.draft_mut() {
            form.error = error;
            if is_known {
                form.text.clear();
                put_cursor_at_end(ui, field, "");
            }
        }
    }

    fn bring(&mut self, ui: &Ui, index: usize) {
        let Some(page) = self.app.page() else { return };
        let Some(lookup) = page.brings(index) else {
            return;
        };
        let from = page.profile().to_owned();
        self.app.attach(lookup);
        let here = self.app.profile_here();
        if from != here {
            let (from, here) = (clean_line(&from), clean_line(here));
            self.app.tell(format!(
                "This was found with the profile {from}. The profile {here} may not see it."
            ));
        }
        self.write(ui);
    }
}
