//! The window on one server: what is open in it, and where everything stands.

use eframe::egui;
use egui::{
    Align2, Area, CentralPanel, Id, Margin, Modal, Order, Panel, Rect, Stroke, TextEdit, Ui,
    UiBuilder, UserAttentionType, Vec2, ViewportCommand, vec2,
};
use turul_sdk::app::{App, Gate, Section, unfinished};
use turul_sdk::text::clean_line;
use turul_sdk::{Client, Secret};
use uuid::Uuid;

use crate::chat::{self, Chat, Ground};
use crate::kit::{self, Kind, Press, callout, first, input};
use crate::palette::{Did, Palette};
use crate::panel::{self, Side};
use crate::prefs::Prefs;
use crate::theme::{self, Tone};
use crate::{Act, Place, accounts, dialogs, icons, settings, sidebar};

/// Below this width, there is room for only one part at a time.
const NARROW: f32 = 720.0;
const SIDEBAR: f32 = 264.0;
/// The least that a conversation and what is beside it need.
const CHAT: f32 = 420.0;
const PANEL: f32 = 340.0;
/// How long good news stays, in seconds.
const NEWS: f64 = 6.0;

/// A page of the panel that lies on top of the others.
pub struct View {
    /// Tells pages apart, so that each scrolls on its own.
    pub key: u64,
    /// What had the focus when it was opened.
    pub from: Option<Id>,
}

/// What lies on top of the whole window.
pub enum Over {
    Palette(Palette),
    Shortcuts,
}

pub struct Window {
    pub app: App,
    pub place: Place,
    pub chat: Chat,
    /// What the panel shows below its pages, and what had the focus before.
    pub side: Option<(Side, Option<Id>)>,
    pub views: Vec<View>,
    /// How many pages have been opened.
    opened: u64,
    was_open: bool,
    /// The question that was open last.
    last: Option<Uuid>,
    /// True until the part that was opened has given the focus to its first control.
    pub fresh: bool,
    /// The focus goes back to where it was. If that is not there any more, the field for
    /// questions gets it.
    pub is_back: bool,
    /// Which dialog was drawn last, and what had the focus before it.
    dialog: Option<(String, Option<Id>)>,
    /// What lies on top, what had the focus before, and whether it has just been opened.
    pub over: Option<(Over, Option<Id>, bool)>,
    /// What had the focus before something that has just been closed.
    before: Option<Option<Id>>,
    /// The token that is being typed where the server has no sign-in page.
    token: String,
    pub wants_other_server: bool,
    /// In a narrow window, the list of conversations lies on top of everything else.
    pub drawer: bool,
    pub is_narrow: bool,
    /// The panel hides the conversation.
    pub is_covered: bool,
    /// Where the parts were the last time.
    sidebar_at: Rect,
    panel_at: Rect,
    /// The message that is shown, and when it goes.
    pub news: Option<(String, f64)>,
    was_running: bool,
}

impl Window {
    pub fn new(client: Client, ctx: &egui::Context) -> Self {
        let ctx = ctx.clone();
        let mut app = App::new(client, move || ctx.request_repaint());
        app.beside = true;
        Self {
            app,
            place: Place::Chat,
            chat: Chat::default(),
            side: None,
            views: Vec::new(),
            opened: 0,
            was_open: false,
            last: None,
            fresh: true,
            is_back: false,
            dialog: None,
            over: None,
            before: None,
            token: String::new(),
            wants_other_server: false,
            drawer: false,
            is_narrow: false,
            is_covered: false,
            sidebar_at: Rect::NOTHING,
            panel_at: Rect::NOTHING,
            news: None,
            was_running: false,
        }
    }

    pub fn is_open(&self) -> bool {
        matches!(self.app.gate, Gate::Open(_))
    }

    /// What the window is about, for its title.
    pub fn about(&self) -> Option<String> {
        match self.place {
            Place::Chat => chat::heading(&self.app),
            Place::Accounts => Some("Accounts".into()),
            Place::Settings => Some("Settings".into()),
        }
    }

    pub fn has_panel(&self) -> bool {
        self.side.is_some() || self.app.depth() > 0
    }

    pub fn show(&mut self, ui: &mut Ui, prefs: &mut Prefs) {
        let mut acts = Vec::new();
        self.keys(ui, &mut acts);
        self.follow(ui);
        let shown = (self.app.depth(), self.app.open.as_ref().map(|open| open.id));
        if self.is_open() {
            self.parts(ui, prefs, &mut acts);
        } else {
            self.gate(ui);
        }
        self.over(ui, &mut acts);
        self.dialogs(ui, &mut acts);
        self.tell_news(ui);
        let has_acts = !acts.is_empty();
        for act in acts {
            self.act(ui, act, prefs);
        }
        let is_shown = (self.app.depth(), self.app.open.as_ref().map(|open| open.id));
        if has_acts || shown != is_shown {
            ui.ctx().request_repaint();
        }
        self.leave_focus(ui);
    }

    /// Makes sure that the focus is on something that is there.
    fn leave_focus(&mut self, ui: &Ui) {
        // Whatever was opened now is only drawn the next time.
        if self.views.len() != self.app.depth() {
            return;
        }
        kit::drop_lost_focus(ui.ctx());
        if std::mem::take(&mut self.is_back)
            && self.place == Place::Chat
            && ui.memory(|memory| memory.focused().is_none())
        {
            self.chat.composer.wants_focus = true;
            ui.ctx().request_repaint();
        }
    }

    // --- following the application ----------------------------------------------------

    /// Shows what the application has opened or closed since the last time.
    fn follow(&mut self, ui: &Ui) {
        let is_open = self.is_open();
        if self.was_open != is_open {
            self.was_open = is_open;
            self.start_over(ui);
            self.chat.composer.wants_focus = true;
            if !is_open {
                self.place = Place::Chat;
                self.side = None;
                self.over = None;
                self.drawer = false;
                self.chat = Chat::default();
            }
        }
        self.follow_question(ui);
        self.follow_pages(ui);
        self.follow_work(ui);
        if !is_open || self.place != Place::Chat {
            return;
        }
        self.chat.need(&mut self.app);
        if let Some((Side::Details(id, _), _)) = self.side
            && self.app.opened(id).is_none()
        {
            self.side = None;
        }
        if self.app.page().is_some() {
            return;
        }
        match self.side {
            Some((Side::LookUp, _)) => self.app.need_sources(),
            Some((Side::Details(id, section), _)) => self.app.need_of(id, section),
            None => {}
        }
    }

    fn follow_question(&mut self, ui: &Ui) {
        let open = self.app.open.as_ref().map(|open| open.id);
        if self.last == open {
            return;
        }
        self.last = open;
        self.chat.opened(&self.app);
        surrender_focus(ui);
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
            self.give_back(ui, from);
        }
    }

    /// Calls the person back when the last answer is there.
    fn follow_work(&mut self, ui: &Ui) {
        let rows = self.app.history.value.as_deref();
        let is_running = rows.and_then(unfinished).is_some();
        let has_finished = std::mem::replace(&mut self.was_running, is_running) && !is_running;
        let is_away = ui.input(|input| input.viewport().focused == Some(false));
        if has_finished && is_away {
            let kind = UserAttentionType::Informational;
            ui.ctx()
                .send_viewport_cmd(ViewportCommand::RequestUserAttention(kind));
        }
    }

    /// A part that opens starts without a focus and gives it to its first control.
    pub fn start_over(&mut self, ui: &Ui) {
        self.fresh = true;
        self.is_back = false;
        surrender_focus(ui);
    }

    pub fn give_back(&mut self, ui: &Ui, id: Option<Id>) {
        self.fresh = false;
        self.is_back = true;
        surrender_focus(ui);
        if let Some(id) = id {
            ui.memory_mut(|memory| memory.request_focus(id));
        }
    }

    // --- the parts of the window ------------------------------------------------------

    /// Whether the keys that scroll are meant for a part: it has the focus, or nothing has
    /// it and the pointer is there.
    fn has_keys(ui: &Ui, part: Rect) -> bool {
        match ui.memory(egui::Memory::focused) {
            Some(id) => {
                let control = ui.ctx().read_response(id);
                control.is_some_and(|control| part.contains(control.rect.center()))
            }
            None => ui.rect_contains_pointer(part),
        }
    }

    fn parts(&mut self, ui: &mut Ui, prefs: &mut Prefs, acts: &mut Vec<Act>) {
        self.is_narrow = ui.max_rect().width() < NARROW;
        self.drawer &= self.is_narrow;
        let palette = theme::palette(ui);
        let side = egui::Frame::new().fill(palette.side);
        if self.drawer {
            self.show_drawer(ui, side, acts);
        }
        let has_sidebar = !self.is_narrow && prefs.sidebar;
        let has_keys = has_sidebar && Self::has_keys(ui, self.sidebar_at);
        if has_sidebar {
            let shown = Panel::left("sidebar")
                .resizable(false)
                .exact_size(SIDEBAR)
                .frame(side)
                .show(ui, |ui| {
                    sidebar::show(ui, &self.app, self.place, has_keys, acts);
                });
            self.sidebar_at = shown.response.rect;
        }
        let has_keys = has_keys || self.drawer;
        CentralPanel::no_frame().show(ui, |ui| {
            if self.place == Place::Chat {
                self.conversation(ui, prefs, !has_sidebar, !has_keys, acts);
                return;
            }
            kit::bar(ui, |ui| {
                let menu = Press::icon(icons::SIDEBAR, "Show the conversations");
                if !has_sidebar && menu.tone(Tone::Weak).clicked(ui) {
                    acts.push(Act::Sidebar);
                }
                let back = Press::new("Back to the conversation").with(icons::ARROW_LEFT);
                if back.clicked(ui) {
                    acts.push(Act::Go(Place::Chat));
                }
            });
            if self.place == Place::Accounts {
                accounts::show(ui, &self.app, !has_keys, &mut self.fresh, acts);
            } else {
                settings::show(ui, &self.app, prefs, !has_keys, &mut self.fresh, acts);
            }
        });
    }

    fn show_drawer(&mut self, ui: &Ui, frame: egui::Frame, acts: &mut Vec<Act>) {
        let window = ui.max_rect();
        let id = Id::new("drawer");
        let area = Modal::default_area(id).anchor(Align2::LEFT_TOP, Vec2::ZERO);
        let shown = Modal::new(id).area(area).frame(frame).show(ui.ctx(), |ui| {
            let size = vec2((SIDEBAR + 16.0).min(window.width()), window.height());
            let (rect, _) = ui.allocate_exact_size(size, egui::Sense::hover());
            let mut ui = ui.new_child(UiBuilder::new().max_rect(rect));
            sidebar::show(&mut ui, &self.app, self.place, true, acts);
        });
        if shown.should_close() {
            acts.push(Act::Sidebar);
        }
    }

    /// The conversation and, if there is something in it, the panel beside it.
    fn conversation(
        &mut self,
        ui: &mut Ui,
        prefs: &Prefs,
        has_menu: bool,
        has_keys: bool,
        acts: &mut Vec<Act>,
    ) {
        let has_panel = self.has_panel();
        let room = ui.available_width();
        self.is_covered = has_panel && room < CHAT + PANEL;
        if self.is_covered {
            self.panel(ui, has_keys, acts);
            return;
        }
        let in_panel = has_panel && has_keys && Self::has_keys(ui, self.panel_at);
        if has_panel {
            let usual = (room * 0.42).clamp(PANEL, 520.0).min(room - CHAT);
            let shown = Panel::right("panel")
                .resizable(true)
                .default_size(usual)
                .size_range(PANEL..=(room - CHAT))
                .frame(panel::frame(ui))
                .show(ui, |ui| self.panel(ui, in_panel, acts));
            self.panel_at = shown.response.rect;
        }
        let ground = Ground {
            has_menu,
            has_panel,
            has_keys: has_keys && !in_panel,
            keeps_steps: prefs.steps,
        };
        CentralPanel::no_frame().show(ui, |ui| {
            self.chat.show(ui, &mut self.app, ground, acts);
        });
    }

    fn panel(&mut self, ui: &mut Ui, has_keys: bool, acts: &mut Vec<Act>) {
        panel::Panel {
            side: self.side.map(|(side, _)| side),
            key: self.views.last().map_or(0, |view| view.key),
            has_keys,
            fresh: &mut self.fresh,
        }
        .show(ui, &mut self.app, acts);
    }

    // --- what lies on top -------------------------------------------------------------

    pub fn open_over(&mut self, ui: &Ui, over: Over) {
        let before = match self.over.take() {
            Some((_, before, _)) => before,
            None => ui.memory(egui::Memory::focused),
        };
        self.over = Some((over, before, true));
    }

    pub fn close_over(&mut self, ui: &Ui) {
        if let Some((_, before, _)) = self.over.take() {
            self.before = Some(before);
            ui.ctx().request_repaint();
        }
    }

    fn over(&mut self, ui: &Ui, acts: &mut Vec<Act>) {
        let Some((over, _, is_new)) = &mut self.over else {
            if let Some(before) = self.before.take() {
                self.give_back_after(ui, before);
            }
            return;
        };
        let is_new = std::mem::take(is_new);
        match over {
            Over::Palette(palette) => match palette.show(ui.ctx(), &self.app, is_new) {
                Did::Nothing => {}
                Did::Leave => self.close_over(ui),
                Did::Take(act) => {
                    if !matches!(*act, Act::Older) {
                        self.close_over(ui);
                    }
                    acts.push(*act);
                }
            },
            Over::Shortcuts => {
                if settings::show_shortcuts(ui.ctx(), is_new) {
                    self.close_over(ui);
                }
            }
        }
    }

    /// Dialogs take the focus, and give it back when the last one is gone.
    fn dialogs(&mut self, ui: &Ui, acts: &mut Vec<Act>) {
        if let Some(name) = dialogs::name(&self.app) {
            let last = self.dialog.take();
            let is_new = last.as_ref().is_none_or(|(old, _)| *old != name);
            let before = last.map_or_else(|| ui.memory(egui::Memory::focused), |last| last.1);
            dialogs::show(&mut self.app, ui.ctx(), is_new, acts);
            if dialogs::name(&self.app).as_ref() != Some(&name) {
                ui.ctx().request_repaint();
            }
            self.dialog = Some((name, before));
        } else if let Some((_, before)) = self.dialog.take() {
            self.give_back_after(ui, before);
        }
    }

    /// Gives the focus back when what lay on top is gone. No control can have it before
    /// that. A part that has opened in the meantime has given it to its own control.
    fn give_back_after(&mut self, ui: &Ui, before: Option<Id>) {
        kit::drop_lost_focus(ui.ctx());
        if !self.fresh && ui.memory(|memory| memory.focused().is_none()) {
            self.give_back(ui, before);
        }
    }

    /// Shows what has happened. Good news goes by itself.
    fn tell_news(&mut self, ui: &Ui) {
        let Some(notice) = &self.app.notice else {
            self.news = None;
            return;
        };
        let ctx = ui.ctx();
        let now = ctx.input(|input| input.time);
        let news = self.news.take().filter(|(text, _)| *text == notice.text);
        let (text, end) = news.unwrap_or_else(|| (notice.text.clone(), now + NEWS));
        if !notice.is_problem {
            if now >= end {
                self.app.notice = None;
                return;
            }
            let left = std::time::Duration::from_secs_f64(end - now);
            ctx.request_repaint_after(left);
        }
        let (tone, sign) = if notice.is_problem {
            (Tone::Bad, icons::ALERT)
        } else {
            (Tone::Good, icons::DONE)
        };
        let palette = theme::palette(ui);
        let most = (ctx.content_rect().width() - 80.0).clamp(160.0, 520.0);
        let mut is_closed = false;
        Area::new(Id::new("news"))
            .order(Order::Tooltip)
            .anchor(Align2::CENTER_TOP, vec2(0.0, 12.0))
            .show(ctx, |ui| {
                let frame = egui::Frame::popup(ui.style())
                    .fill(palette.raised)
                    .stroke(Stroke::new(1.0, tone.colour(ui).gamma_multiply(0.5)))
                    .corner_radius(12)
                    .inner_margin(Margin::symmetric(12, 8));
                frame.show(ui, |ui| {
                    ui.horizontal(|ui| {
                        kit::icon(ui, sign, 17.0, tone);
                        ui.scope(|ui| {
                            ui.set_max_width(most);
                            Tone::Plain.show(ui, &text);
                        });
                        let close = Press::icon(icons::CLOSE, "Close this message").small();
                        is_closed = close.clicked(ui);
                    });
                });
            });
        if is_closed {
            self.app.notice = None;
            ctx.request_repaint();
        } else {
            self.news = Some((text, end));
        }
    }

    // --- before there is a conversation -----------------------------------------------

    fn gate(&mut self, ui: &mut Ui) {
        kit::middle(ui, "gate", 420.0, true, |ui| {
            ui.vertical_centered(|ui| {
                kit::logo(ui, 48.0);
                ui.add_space(14.0);
                self.gate_content(ui);
                ui.add_space(18.0);
                let other = Press::new("Other server").with(icons::SERVER);
                if other.tone(Tone::Weak).small().clicked(ui) {
                    self.wants_other_server = true;
                }
            });
        });
    }

    fn gate_content(&mut self, ui: &mut Ui) {
        let server = clean_line(self.app.server());
        match &self.app.gate {
            Gate::Failed(error) => {
                kit::heading(ui, "This did not work");
                ui.add_space(8.0);
                callout(ui, Tone::Bad, icons::ALERT, |ui| {
                    Tone::Plain.show(ui, error.sentence());
                });
                ui.add_space(12.0);
                let again = Press::new("Try again").with(icons::REFRESH);
                let again = again.kind(Kind::Primary).show(ui);
                first(&mut self.fresh, &again);
                if again.clicked() {
                    self.app.check_sign_in();
                }
            }
            Gate::SignedOut => {
                kit::heading(ui, format!("You are not signed in to {server}."));
                ui.add_space(8.0);
                if self.app.takes_token {
                    self.ask_token(ui);
                    return;
                }
                let how = "You sign in with a browser, on this computer or any other device.";
                Tone::Soft.show(ui, how);
                ui.add_space(12.0);
                let sign_in = Press::new("Sign in").with(icons::LOG_IN);
                let sign_in = sign_in.kind(Kind::Primary).show(ui);
                first(&mut self.fresh, &sign_in);
                if sign_in.clicked() {
                    self.app.sign_in();
                }
            }
            Gate::Checking | Gate::Open(_) => {
                Tone::Soft.show(ui, format!("Asking {server}\u{2026}"));
                ui.add_space(6.0);
                kit::spinner(ui, 18.0);
            }
        }
    }

    fn ask_token(&mut self, ui: &mut Ui) {
        let name = kit::label(ui, "Paste the token that its administrator gave you.");
        let field = ui.add(input(&mut self.token).password(true));
        let field = field.labelled_by(name.id);
        first(&mut self.fresh, &field);
        let enter = field.lost_focus() && ui.input(|input| input.key_pressed(egui::Key::Enter));
        ui.add_space(10.0);
        let sign_in = Press::new("Sign in").with(icons::LOG_IN);
        let is_sent = sign_in.kind(Kind::Primary).clicked(ui) || enter;
        if is_sent && !self.token.trim().is_empty() {
            let token = std::mem::take(&mut self.token);
            // Undo must not bring it back.
            TextEdit::store_state(ui.ctx(), field.id, Default::default());
            field.request_focus();
            self.app.sign_in_with_token(Secret::new(token.trim()));
        }
    }

    /// The part of a question that is open beside the conversation.
    pub fn details(&self) -> Option<(Uuid, Section)> {
        match self.side {
            Some((Side::Details(id, section), _)) => Some((id, section)),
            _ => None,
        }
    }
}

pub fn surrender_focus(ui: &Ui) {
    ui.memory_mut(|memory| {
        if let Some(id) = memory.focused() {
            memory.surrender_focus(id);
        }
    });
}
