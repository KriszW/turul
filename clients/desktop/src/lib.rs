//! Turul as a desktop application.
//!
//! Everything that is not about drawing is in [`turul_sdk::app::App`], which works on its
//! own threads, so the window never waits for the network.

mod accounts;
mod connect;
mod dialogs;
mod diff;
mod form;
mod graph;
mod history;
mod look;
mod review;

use std::time::Duration;

use eframe::egui;
use egui::{CentralPanel, Id, Key, Modifiers, Panel, Popup, RichText, TextEdit, Ui};
use turul_sdk::app::{App, Gate, Question, Section, unfinished};
use turul_sdk::text::clean_line;
use turul_sdk::{Client, Secret};

use crate::connect::Connect;
pub use crate::connect::{Choice, Settings};
use crate::look::{Tone, pane, pressed};
use crate::review::Look;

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
    Reviews,
    NewReview,
    Accounts,
}

impl Place {
    const ALL: [(Self, &'static str, Key); 3] = [
        (Self::Reviews, "Reviews", Key::Num1),
        (Self::NewReview, "New review", Key::Num2),
        (Self::Accounts, "Accounts", Key::Num3),
    ];
}

struct Window {
    app: App,
    place: Place,
    look: Option<Look>,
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
            place: Place::Reviews,
            look: None,
            was_open: false,
            fresh: true,
            dialog: None,
            token: String::new(),
            wants_other_server: false,
        }
    }

    /// Shows what the application has opened or closed since the last time.
    fn follow(&mut self) {
        let is_open = matches!(self.app.gate, Gate::Open(_));
        if self.was_open != is_open {
            self.was_open = is_open;
            self.fresh = true;
        }
        let open = self.app.open.as_ref().map(|open| open.id);
        if self.look.as_ref().map(|look| look.id) != open {
            self.look = open.map(Look::new);
            self.fresh = true;
        }
        if let Some(look) = &self.look {
            self.app.need(look.section);
        }
    }

    fn show(&mut self, ui: &mut Ui) {
        self.keys(ui);
        self.follow();
        let is_open = matches!(self.app.gate, Gate::Open(_));
        Panel::top("top").show(ui, |ui| self.top(ui));
        if self.app.notice.is_some() {
            Panel::bottom("notice").show(ui, |ui| self.notice(ui));
        }
        CentralPanel::default().show(ui, |ui| {
            if !is_open {
                self.gate(ui);
            } else if self.look.is_some() {
                self.review(ui);
            } else {
                match self.place {
                    Place::Reviews => self.history(ui),
                    Place::NewReview => self.form(ui),
                    Place::Accounts => self.accounts(ui),
                }
            }
        });
        self.dialogs(ui);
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
            ui.memory_mut(|memory| memory.request_focus(id));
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
            self.go(ui, Place::NewReview);
        }
        // An open list closes with the same key.
        if !Popup::is_any_open(ui.ctx()) && pressed(ui, Key::Escape) {
            self.go(ui, Place::Reviews);
        }
        if ui.ctx().text_edit_focused() || self.look.is_none() {
            return;
        }
        let digits = [
            Key::Num1,
            Key::Num2,
            Key::Num3,
            Key::Num4,
            Key::Num5,
            Key::Num6,
            Key::Num7,
        ];
        for (section, key) in Section::ALL.into_iter().zip(digits) {
            if pressed(ui, key) {
                self.turn_to(ui, section);
            }
        }
        if pressed(ui, Key::X)
            && let Some(open) = self.app.open.as_ref().filter(|open| open.is_running())
        {
            self.app.ask(Question::Cancel(open.id));
        }
    }

    fn refresh(&mut self) {
        if !matches!(self.app.gate, Gate::Open(_)) {
            return self.app.check_sign_in();
        }
        if let Some(look) = &self.look {
            return self.app.refresh_with(look.section);
        }
        match self.place {
            Place::Reviews => self.app.refresh_history(),
            Place::Accounts => self.app.refresh_accounts(),
            Place::NewReview => {
                self.app.refresh_profiles();
                if self.app.form.uncommitted {
                    self.app.read_work();
                }
            }
        }
    }

    fn go(&mut self, ui: &Ui, place: Place) {
        self.app.close_review();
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
                let is_here = self.look.is_none() && self.place == place;
                if ui.selectable_label(is_here, name).clicked() {
                    self.go(ui, place);
                }
            }
            ui.separator();
            if let Some(work) = self.app.history.value.as_deref().and_then(unfinished) {
                Tone::Busy.show(ui, work);
            }
            Tone::Weak.show(ui, person);
            if ui.button("Sign out").clicked() {
                self.app.ask(Question::SignOut);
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
