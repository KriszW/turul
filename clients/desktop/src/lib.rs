//! Turul as a desktop application.
//!
//! Everything that is not about drawing is in [`turul_sdk::app::App`], which works on its
//! own threads, so the window never waits for the network.

mod accounts;
mod act;
mod chat;
mod code;
mod composer;
mod connect;
mod dialogs;
mod icons;
mod items;
mod keys;
mod kit;
mod palette;
mod panel;
mod prefs;
mod rich;
mod settings;
mod sidebar;
mod theme;
mod turn;
mod window;

use std::time::Duration;

use eframe::egui;
use egui::{Ui, ViewportBuilder, ViewportCommand};
use turul_sdk::Text;
use turul_sdk::app::Section;
use turul_sdk::models::{Account, Tool};
use turul_sdk::requests::NewLookup;
use uuid::Uuid;

use crate::connect::Connect;
pub use crate::connect::{Choice, Settings};
use crate::prefs::{LEAST, Prefs, Shelf, Theme, ZOOM};
use crate::turn::Fold;
use crate::window::Window;

/// What a person wants. Views only draw and say this; [`Window`] does it.
enum Act {
    New,
    /// Opens the conversation with this question.
    Show(Uuid),
    Go(Place),
    /// Takes the focus to the field for questions, and another text into it.
    Suggest(String),
    /// Sends what is in the field.
    Submit,
    Stop(Uuid),
    Retry(Uuid),
    /// Takes a question back into the field.
    Change(Uuid),
    /// Goes on from this question instead of the last one.
    ReplyFrom(Uuid),
    /// A text for other programs, and what it is.
    Copy(String, &'static str),
    /// Opens a source of the answer to a question.
    Evidence(Uuid, Text),
    Details(Uuid, Section),
    /// Goes to another request of the same answer.
    Step(Uuid, i64),
    Fold(Fold, bool),
    LookUp,
    /// Looks something up with this tool.
    Find(Tool),
    /// The same in one source, and in one of its tables.
    Aim(Tool, Text, Option<Text>),
    /// Uses the fields for looking something up.
    LookItUp,
    OpenItem(usize),
    OpenPart(NewLookup),
    /// Brings something that was found along with the next question.
    Bring(usize),
    Detach(usize),
    Back,
    ClosePanel,
    /// Reads what is in the panel or on the page again.
    Reread,
    Profile(String),
    /// Shows tokens instead of names, or names again.
    Tokens(bool),
    Older,
    Refresh,
    RefreshHistory,
    /// Links these accounts, or all that are missing if there are none.
    Link(Vec<Text>),
    Type(Box<Account>),
    Check(Vec<Text>),
    Unlink(Text),
    SignOut,
    OtherServer,
    Palette,
    Shortcuts,
    Sidebar,
    Theme(Theme),
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Place {
    Chat,
    Accounts,
    Settings,
}

/// The window before anything is in it.
pub fn viewport(settings: &Settings) -> ViewportBuilder {
    let shelf = Shelf::open(settings.looks());
    let window = ViewportBuilder::default()
        .with_app_id("turul")
        .with_inner_size(shelf.prefs().size)
        .with_min_inner_size(LEAST);
    match eframe::icon_data::from_png_bytes(include_bytes!("../assets/turul.png")) {
        Ok(icon) => window.with_icon(icon),
        Err(_) => window,
    }
}

/// The application: a form that asks for a server, and then a window on that server.
pub struct Desktop {
    connect: Connect,
    window: Option<Window>,
    shelf: Shelf,
    prefs: Prefs,
    /// What the window looks like now.
    applied: Prefs,
    /// How much egui enlarged everything last. Its own keys change it as well.
    zoom: f32,
    title: String,
}

impl Desktop {
    pub fn new(ctx: &egui::Context, settings: Settings) -> Self {
        theme::set(ctx);
        let shelf = Shelf::open(settings.looks());
        let prefs = shelf.prefs().clone();
        prefs.apply(ctx);
        let mut connect = Connect::new(settings);
        let window = connect.start().map(|client| Window::new(client, ctx));
        Self {
            connect,
            window,
            shelf,
            applied: prefs.clone(),
            prefs,
            zoom: ctx.zoom_factor(),
            title: String::new(),
        }
    }

    fn follow_prefs(&mut self, ctx: &egui::Context) {
        let zoom = ctx.zoom_factor();
        if (zoom - self.zoom).abs() > f32::EPSILON {
            self.zoom = zoom;
            self.prefs.zoom = zoom.clamp(*ZOOM.start(), *ZOOM.end());
            ctx.set_zoom_factor(self.prefs.zoom);
        }
        let is_usual = ctx.input(|input| {
            let view = input.viewport();
            let is_some = |state: Option<bool>| state.unwrap_or_default();
            !is_some(view.minimized) && !is_some(view.maximized) && !is_some(view.fullscreen)
        });
        let size = ctx.content_rect().size() * zoom;
        if is_usual && size.x >= LEAST[0] && size.y >= LEAST[1] {
            self.prefs.size = [size.x.round(), size.y.round()];
        }
        let looks = Prefs {
            size: self.applied.size,
            ..self.prefs.clone()
        };
        if looks != self.applied {
            looks.apply(ctx);
            self.shelf.keep(&self.prefs);
            self.applied = looks;
            ctx.request_repaint();
        }
    }

    fn follow_title(&mut self, ctx: &egui::Context) {
        let about = self.window.as_ref().and_then(Window::about);
        let title = about.map_or_else(|| "Turul".into(), |about| format!("{about} \u{2013} Turul"));
        if self.title != title {
            ctx.send_viewport_cmd(ViewportCommand::Title(title.clone()));
            self.title = title;
        }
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
        let ground = theme::palette(ui).base;
        ui.painter().rect_filled(ui.max_rect(), 0, ground);
        kit::watch_hands(ui.ctx());
        if let Some(window) = &mut self.window {
            window.show(ui, &mut self.prefs);
            if window.wants_other_server {
                window.app.close();
                self.window = None;
                ui.ctx().request_repaint();
            }
        } else {
            keys::quit(ui);
            if let Some(client) = self.connect.show(ui) {
                self.window = Some(Window::new(client, ui.ctx()));
                ui.ctx().request_repaint();
            }
            kit::drop_lost_focus(ui.ctx());
        }
        self.follow_prefs(ui.ctx());
        self.follow_title(ui.ctx());
    }

    fn on_exit(&mut self, _: Option<&eframe::glow::Context>) {
        self.shelf.keep(&self.prefs);
        if let Some(window) = &mut self.window {
            window.app.close();
        }
    }
}
