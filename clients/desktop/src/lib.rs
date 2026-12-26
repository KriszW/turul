//! Turul as a desktop application.
//!
//! Everything that is not about drawing is in [`turul_sdk::app::App`], which works on its
//! own threads, so the window never waits for the network.

mod accounts;
mod ask;
#[allow(dead_code)]
mod code;
mod connect;
mod dialogs;
mod found;
#[allow(dead_code)]
mod icons;
#[allow(dead_code)]
mod kit;
mod look;
#[allow(dead_code)]
mod prefs;
mod question;
#[allow(dead_code)]
mod rich;
#[allow(dead_code)]
mod theme;

use std::time::Duration;

use eframe::egui;
use egui::{CentralPanel, Id, Key, Modifiers, Panel, Popup, RichText, TextEdit, Ui};
use turul_sdk::app::{App, Confirm, Gate, unfinished};
use turul_sdk::text::clean_line;
use turul_sdk::{Client, Secret};
use uuid::Uuid;

use crate::ask::row_of;
use crate::connect::Connect;
pub use crate::connect::{Choice, Settings};
use crate::look::{Tone, pane, pressed};
use crate::question::Look;

/// The application: a form that asks for a server, and then a window on that server.
pub struct Desktop {
    connect: Connect,
    window: Option<Window>,
}

impl Desktop {
    pub fn new(ctx: &egui::Context, settings: Settings) -> Self {
        look::set(ctx);
        let mut connect = Connect::new(settings);
        let window = connect.start().map(|client| Window::new(client, ctx));
        Self { connect, window }
    }
}

impl eframe::App for Desktop {
    fn logic(&mut self, ctx: &egui::Context, _: &mut eframe::Frame) {
        if let Some(window) = &mut self.window {
            window.app.update();
            if window.app.is_watching() {
                ctx.request_repaint_after(Duration::from_millis(500));
            }
        }
    }

    fn ui(&mut self, ui: &mut Ui, _: &mut eframe::Frame) {
        let Some(window) = &mut self.window else {
            CentralPanel::default().show(ui, |ui| {
                pane(ui, "connect", |ui| {
                    if let Some(client) = self.connect.show(ui) {
                        self.window = Some(Window::new(client, ui.ctx()));
                    }
                });
            });
            return;
        };
        window.show(ui);
        if window.wants_other_server {
            window.app.close();
            self.window = None;
        }
    }

    fn on_exit(&mut self, _: Option<&eframe::glow::Context>) {
        if let Some(window) = &mut self.window {
            window.app.close();
        }
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Place {
    Ask,
    LookUp,
    Accounts,
}

impl Place {
    const ALL: [(Self, &'static str, Key); 3] = [
        (Self::Ask, "Ask", Key::Num1),
        (Self::LookUp, "Look up", Key::Num2),
        (Self::Accounts, "Accounts", Key::Num3),
    ];
}

/// A page that lies on top of the place that the person came from.
struct View {
    /// Tells pages apart, so that each scrolls on its own.
    key: u64,
    /// What had the focus when it was opened.
    from: Option<Id>,
}

struct Window {
    app: App,
    place: Place,
    look: Option<Look>,
    views: Vec<View>,
    /// How many pages have been opened.
    opened: u64,
    was_open: bool,
    /// True until the view that was opened has given the focus to its first control.
    fresh: bool,
    /// Which dialog was drawn last, and what had the focus before it.
    dialog: Option<(String, Option<Id>)>,
    /// The token that is being typed where the server has no sign-in page.
    token: String,
    wants_other_server: bool,
}

impl Window {
    fn new(client: Client, ctx: &egui::Context) -> Self {
        let ctx = ctx.clone();
        Self {
            app: App::new(client, move || ctx.request_repaint()),
            place: Place::Ask,
            look: None,
            views: Vec::new(),
            opened: 0,
            was_open: false,
            fresh: true,
            dialog: None,
            token: String::new(),
            wants_other_server: false,
        }
    }

    /// Shows what the application has opened or closed since the last time.
    fn follow(&mut self, ui: &Ui) {
        let is_open = matches!(self.app.gate, Gate::Open(_));
        if self.was_open != is_open {
            self.was_open = is_open;
            self.fresh = true;
            if !is_open {
                self.place = Place::Ask;
                self.look = None;
            }
        }
        self.follow_question(ui);
        self.follow_pages(ui);
        if self.app.page().is_some() {
            return;
        }
        match (self.place, &self.look) {
            (Place::Ask, Some(look)) => self.app.need(look.section),
            (Place::LookUp, _) => self.app.need_sources(),
            _ => {}
        }
    }

    fn follow_question(&mut self, ui: &Ui) {
        let last = self.look.as_ref().map(|look| look.id);
        let open = self.app.open.as_ref().map(|open| open.id);
        if last == open {
            return;
        }
        self.look = open.map(Look::new);
        self.start_over(ui);
        let rows = self.app.history.value.as_deref().unwrap_or_default();
        if open.is_none()
            && let Some(row) = rows.iter().find(|row| Some(row.id) == last)
        {
            ui.memory_mut(|memory| memory.request_focus(row_of(row.id)));
            self.fresh = false;
        }
    }

    fn follow_pages(&mut self, ui: &Ui) {
        while self.views.len() < self.app.depth() {
            self.opened += 1;
            self.views.push(View {
                key: self.opened,
                from: ui.memory(egui::Memory::focused),
            });
            self.start_over(ui);
        }
        while self.views.len() > self.app.depth() {
            let from = self.views.pop().and_then(|view| view.from);
            self.start_over(ui);
            self.fresh = false;
            if let Some(id) = from {
                ui.memory_mut(|memory| memory.request_focus(id));
            }
        }
    }

    /// What is on top of everything else that is open.
    fn what(&self) -> (usize, Option<Uuid>) {
        (self.app.depth(), self.app.open.as_ref().map(|open| open.id))
    }

    fn show(&mut self, ui: &mut Ui) {
        self.keys(ui);
        self.follow(ui);
        let shown = self.what();
        let is_open = matches!(self.app.gate, Gate::Open(_));
        Panel::top("top").show(ui, |ui| self.top(ui));
        if self.app.notice.is_some() {
            Panel::bottom("notice").show(ui, |ui| self.notice(ui));
        }
        CentralPanel::default().show(ui, |ui| {
            if !is_open {
                self.gate(ui);
            } else if self.app.page().is_some() {
                self.page(ui);
            } else {
                match self.place {
                    Place::Ask if self.look.is_some() => self.question(ui),
                    Place::Ask => self.ask(ui),
                    Place::LookUp => self.finder(ui),
                    Place::Accounts => self.accounts(ui),
                }
            }
        });
        self.dialogs(ui);
        if self.what() != shown {
            ui.ctx().request_repaint();
        }
        look::drop_lost_focus(ui.ctx());
    }

    /// Dialogs take the focus, and give it back when the last one is gone.
    fn dialogs(&mut self, ui: &Ui) {
        if let Some(name) = dialogs::name(&self.app) {
            let last = self.dialog.take();
            let is_new = last.as_ref().is_none_or(|(old, _)| *old != name);
            let before = last.map_or_else(|| ui.memory(egui::Memory::focused), |last| last.1);
            dialogs::show(&mut self.app, ui.ctx(), is_new);
            if dialogs::name(&self.app).as_ref() != Some(&name) {
                ui.ctx().request_repaint();
            }
            self.dialog = Some((name, before));
        } else if let Some((_, Some(id))) = self.dialog.take() {
            // A view that has opened in the meantime has given the focus to its own control.
            look::drop_lost_focus(ui.ctx());
            ui.memory_mut(|memory| {
                if memory.focused().is_none() {
                    memory.request_focus(id);
                }
            });
        }
    }

    // --- keys -------------------------------------------------------------------------

    fn keys(&mut self, ui: &Ui) {
        let command = |key| ui.input_mut(|input| input.consume_key(Modifiers::COMMAND, key));
        if command(Key::Q) {
            ui.ctx().send_viewport_cmd(egui::ViewportCommand::Close);
        }
        if dialogs::name(&self.app).is_some() {
            return;
        }
        let is_used = ui.input(|input| input.pointer.any_pressed())
            || ui.memory(|memory| memory.focused().is_some());
        if is_used {
            self.fresh = false;
        }
        if command(Key::R) || pressed(ui, Key::F5) {
            self.refresh();
        }
        if !matches!(self.app.gate, Gate::Open(_)) {
            return;
        }
        for (place, _, key) in Place::ALL {
            if command(key) {
                self.go(ui, place);
            }
        }
        if command(Key::N) {
            self.place = Place::Ask;
            self.go(ui, Place::Ask);
        }
        // An open list closes with the same key.
        if !Popup::is_any_open(ui.ctx()) && pressed(ui, Key::Escape) {
            self.leave(ui);
        }
        let is_writing = ui.ctx().text_edit_focused();
        if self.app.page().is_some() {
            if !is_writing {
                self.keys_of_page(ui);
            }
        } else if self.place == Place::Ask && self.look.is_some() {
            self.commands_of_question(ui);
            if !is_writing {
                self.keys_of_question(ui);
            }
        }
    }

    /// Goes one step back.
    fn leave(&mut self, ui: &Ui) {
        if self.app.back() {
            return;
        }
        if self.place != Place::Ask {
            self.go(ui, Place::Ask);
        } else if self.look.is_some() {
            self.app.close_question();
        } else {
            self.start_over(ui);
        }
    }

    fn refresh(&mut self) {
        if !matches!(self.app.gate, Gate::Open(_)) {
            return self.app.check_sign_in();
        }
        if self.app.page().is_some() {
            return self.app.refresh_page();
        }
        match (self.place, &self.look) {
            (Place::Ask, Some(look)) => self.app.refresh_with(look.section),
            (Place::Ask, None) => {
                self.app.refresh_history();
                self.app.refresh_profiles();
            }
            (Place::LookUp, _) => self.app.refresh_sources(),
            (Place::Accounts, _) => self.app.refresh_accounts(),
        }
    }

    /// Goes to a place. An open question waits there, until its place is chosen again.
    fn go(&mut self, ui: &Ui, place: Place) {
        while self.app.back() {}
        self.views.clear();
        if self.place == Place::Ask && place == Place::Ask {
            self.app.close_question();
            self.look = None;
        }
        self.app.notice = None;
        self.place = place;
        if place == Place::Accounts {
            self.app.refresh_accounts();
        }
        self.start_over(ui);
    }

    /// A new view starts without a focus and gives it to its first control.
    fn start_over(&mut self, ui: &Ui) {
        self.fresh = true;
        ui.memory_mut(|memory| {
            if let Some(id) = memory.focused() {
                memory.surrender_focus(id);
            }
        });
    }

    // --- around the views -------------------------------------------------------------

    fn top(&mut self, ui: &mut Ui) {
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            ui.strong("Turul");
            let server = clean_line(self.app.server());
            let Gate::Open(me) = &self.app.gate else {
                ui.label(server);
                if ui.button("Other server").clicked() {
                    self.wants_other_server = true;
                }
                return;
            };
            let person = format!("{} at {server}", me.subject.line());
            for (place, name, _) in Place::ALL {
                if ui.selectable_label(self.place == place, name).clicked() {
                    self.go(ui, place);
                }
            }
            ui.separator();
            if let Some(work) = self.app.history.value.as_deref().and_then(unfinished) {
                Tone::Busy.show(ui, work);
            }
            Tone::Weak.show(ui, person);
            if ui.button("Sign out").clicked() {
                self.app.ask_first(Confirm::SignOut);
            }
        });
        ui.add_space(4.0);
    }

    fn notice(&mut self, ui: &mut Ui) {
        let Some(notice) = &self.app.notice else {
            return;
        };
        let tone = if notice.is_problem {
            Tone::Bad
        } else {
            Tone::Good
        };
        let text = notice.text.clone();
        ui.add_space(4.0);
        ui.horizontal_wrapped(|ui| {
            if look::button(ui, "OK", "close this message").clicked() {
                self.app.notice = None;
            }
            tone.show(ui, text);
        });
        ui.add_space(4.0);
    }

    fn gate(&mut self, ui: &mut Ui) {
        let server = clean_line(self.app.server());
        match &self.app.gate {
            Gate::Failed(error) => {
                Tone::Bad.show(ui, error.sentence());
                ui.add_space(8.0);
                let again = ui.button("Try again");
                look::first(&mut self.fresh, &again);
                if again.clicked() {
                    self.app.check_sign_in();
                }
            }
            Gate::SignedOut => {
                ui.label(RichText::new(format!("You are not signed in to {server}.")).heading());
                ui.add_space(8.0);
                if self.app.takes_token {
                    return self.ask_token(ui);
                }
                ui.label("You sign in with a browser, on this computer or any other device.");
                ui.add_space(8.0);
                let sign_in = ui.button("Sign in");
                look::first(&mut self.fresh, &sign_in);
                if sign_in.clicked() {
                    self.app.sign_in();
                }
            }
            Gate::Checking | Gate::Open(_) => {
                ui.label(format!("Asking {server}\u{2026}"));
            }
        }
    }

    fn ask_token(&mut self, ui: &mut Ui) {
        let name = ui.label("Paste the token that its administrator gave you.");
        let field = TextEdit::singleline(&mut self.token)
            .password(true)
            .desired_width(ui.available_width().min(480.0));
        let field = ui.add(field).labelled_by(name.id);
        look::first(&mut self.fresh, &field);
        let enter = field.lost_focus() && ui.input(|input| input.key_pressed(Key::Enter));
        ui.add_space(8.0);
        let is_sent = ui.button("Sign in").clicked() || enter;
        if is_sent && !self.token.trim().is_empty() {
            let token = std::mem::take(&mut self.token);
            // Undo must not bring it back.
            TextEdit::store_state(ui.ctx(), field.id, Default::default());
            field.request_focus();
            self.app.sign_in_with_token(Secret::new(token.trim()));
        }
    }
}
