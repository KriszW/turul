use eframe::egui::{self, Color32, RichText, Ui};
use serde_json::Value;
use std::{
    env,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
    time::{Duration, Instant},
};
use turul_sdk::{Api, Comparison, Error, Graph, NewReview, Profile, Review, Server, User};

mod panels;

const ACCENT: Color32 = Color32::from_rgb(91, 218, 189);
const WARN: Color32 = Color32::from_rgb(255, 184, 111);
const MUTED: Color32 = Color32::from_rgb(158, 174, 196);

fn main() -> eframe::Result {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([1180., 800.])
            .with_min_inner_size([820., 540.]),
        ..Default::default()
    };
    eframe::run_native(
        "Turul",
        options,
        Box::new(|cc| {
            let mut visuals = egui::Visuals::dark();
            visuals.panel_fill = Color32::from_rgb(18, 24, 36);
            visuals.window_fill = Color32::from_rgb(27, 36, 51);
            visuals.selection.bg_fill = Color32::from_rgb(26, 91, 86);
            cc.egui_ctx.set_visuals(visuals);
            cc.egui_ctx.style_mut(|style| {
                style.spacing.item_spacing = egui::vec2(10., 9.);
                style.spacing.button_padding = egui::vec2(12., 7.);
                style.spacing.interact_size.y = 29.;
            });
            Ok(Box::new(Desktop::new()))
        }),
    )
}

struct Session {
    api: Api,
    user: User,
    profiles: Vec<Profile>,
}

#[derive(Clone, Copy, PartialEq)]
enum Page {
    History,
    New,
    Findings,
    Changes,
    Graph,
    Usage,
    Account,
}

impl Page {
    fn title(self) -> &'static str {
        match self {
            Self::History => "Review history",
            Self::New => "New review",
            Self::Findings => "Findings",
            Self::Changes => "Changes",
            Self::Graph => "Graph",
            Self::Usage => "Usage",
            Self::Account => "Account",
        }
    }
}

enum Content {
    Empty,
    History(Vec<Value>),
    Review(Review),
    Changes(Comparison, Vec<Value>),
    Graph(Graph),
    Usage(Vec<Value>),
}

enum Reply {
    Connected(Session, Vec<Value>),
    Submitted(String),
    Loaded(Content),
    Matches(Vec<Value>),
}

struct Desktop {
    server: String,
    token: String,
    session: Option<Session>,
    page: Page,
    content: Content,
    form: NewReview,
    id: String,
    file: usize,
    explorer: panels::Explorer,
    pending: Option<Receiver<Result<Reply, Error>>>,
    refresh: Option<Instant>,
    error: String,
}

impl Desktop {
    fn disconnected(server: String) -> Self {
        Self {
            server,
            token: String::new(),
            session: None,
            page: Page::History,
            content: Content::Empty,
            form: NewReview::default(),
            id: String::new(),
            file: 0,
            explorer: panels::Explorer::default(),
            pending: None,
            refresh: None,
            error: String::new(),
        }
    }

    fn new() -> Self {
        let configured = env::var("TURUL_URL").ok();
        let mut app = Self::disconnected(
            configured
                .clone()
                .unwrap_or_else(|| "http://127.0.0.1:8000".into()),
        );
        if configured.is_some() {
            app.connect(true);
        }
        app
    }

    fn request(&mut self, f: impl FnOnce() -> Result<Reply, Error> + Send + 'static) {
        self.error.clear();
        self.refresh = None;
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        thread::spawn(move || {
            let _ = tx.send(f());
        });
    }

    fn connect(&mut self, from_env: bool) {
        let address = self.server.clone();
        let token = std::mem::take(&mut self.token);
        self.request(move || {
            let server = Server::new(&address)?;
            let api = if from_env {
                server.connect()?
            } else if token.is_empty() {
                server.saved()?
            } else {
                server.with_token(&token)?
            };
            let user = api.me()?;
            let profiles = api.profiles()?;
            let jobs = api.reviews()?;
            Ok(Reply::Connected(
                Session {
                    api,
                    user,
                    profiles,
                },
                jobs,
            ))
        });
    }

    fn navigate(&mut self, page: Page) {
        self.page = page;
        self.error.clear();
        self.refresh = None;
        self.content = Content::Empty;
        self.explorer = panels::Explorer::default();
        if matches!(page, Page::New | Page::Account) {
            return;
        }
        let api = self.session.as_ref().unwrap().api.clone();
        let id = self.id.clone();
        let file = self.file;
        self.request(move || {
            Ok(Reply::Loaded(match page {
                Page::History => Content::History(api.reviews()?),
                Page::Usage => Content::Usage(api.usage_summary()?),
                Page::Findings => Content::Review(api.review(&id)?),
                Page::Changes => {
                    let diff = api.diff(&id, file)?;
                    let result = api.review(&id)?.result.unwrap_or_default();
                    Content::Changes(
                        diff,
                        result
                            .get("findings")
                            .and_then(Value::as_array)
                            .cloned()
                            .unwrap_or_default(),
                    )
                }
                Page::Graph => Content::Graph(api.graph(&id)?),
                _ => unreachable!(),
            }))
        });
    }

    fn open(&mut self, id: String) {
        self.id = id;
        self.file = 0;
        self.navigate(Page::Findings);
    }

    fn poll(&mut self, ctx: &egui::Context) {
        if let Some(at) = self.refresh {
            if Instant::now() >= at {
                self.navigate(self.page);
            } else {
                ctx.request_repaint_after(at.saturating_duration_since(Instant::now()));
            }
        }
        let Some(rx) = &self.pending else { return };
        let result = rx.try_recv();
        if matches!(result, Err(TryRecvError::Empty)) {
            ctx.request_repaint_after(Duration::from_millis(70));
            return;
        }
        self.pending = None;
        match result {
            Ok(Ok(Reply::Connected(session, jobs))) => {
                if let Some(profile) = session.profiles.first() {
                    self.form.profile.clone_from(&profile.name);
                }
                self.session = Some(session);
                self.content = Content::History(jobs);
            }
            Ok(Ok(Reply::Submitted(id))) => self.open(id),
            Ok(Ok(Reply::Loaded(content))) => {
                if let Content::Review(review) = &content
                    && matches!(review.status.as_str(), "queued" | "running")
                {
                    self.refresh = Some(Instant::now() + Duration::from_secs(2));
                }
                self.content = content;
            }
            Ok(Ok(Reply::Matches(hits))) => self.explorer.hits = Some(hits),
            Ok(Err(e)) => {
                self.content = Content::Empty;
                self.explorer = panels::Explorer::default();
                self.error = match e {
                    Error::Http(s) if s.as_u16() == 403 => {
                        "HTTP 403: Access denied. Check account and source permissions.".into()
                    }
                    Error::Http(s) if s.as_u16() == 410 => {
                        "Graph expired or incomplete. Submit a new review to rebuild it.".into()
                    }
                    Error::Http(s) if s.as_u16() == 409 => {
                        "This review has not completed. Check Findings for its status.".into()
                    }
                    _ => e.to_string(),
                };
            }
            Err(_) => self.error = "Request interrupted. Check history before resubmitting.".into(),
        }
        ctx.request_repaint();
    }

    fn login(&mut self, ui: &mut Ui) {
        ui.add_space(42.);
        ui.vertical_centered(|ui| {
            ui.set_max_width(480.);
            ui.heading("Server setup");
            ui.label("Enter your trusted server address and personal Turul token.");
            ui.label("Server");
            ui.text_edit_singleline(&mut self.server);
            ui.label("Token  /  leave blank for the system keyring");
            let input = ui.add(egui::TextEdit::singleline(&mut self.token).password(true));
            ui.label("Typed tokens are only used for this session.");
            if ui.button("Connect").clicked()
                || (input.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)))
            {
                self.connect(false);
            }
        });
    }

    fn body(&mut self, ui: &mut Ui) {
        let Some(session) = &self.session else {
            return self.login(ui);
        };
        match (&self.page, &self.content) {
            (Page::New, _) => {
                if panels::submit(ui, &session.profiles, &mut self.form) {
                    let api = session.api.clone();
                    let input = self.form.clone();
                    self.request(move || Ok(Reply::Submitted(api.submit(&input)?.id)));
                }
            }
            (Page::Account, _) => {
                ui.heading(&session.user.sub);
                ui.label(&self.server);
                ui.label("Available profiles");
                for profile in &session.profiles {
                    panels::profile(ui, profile);
                }
                if ui.button("Disconnect").clicked() {
                    *self = Self::disconnected(self.server.clone());
                }
            }
            (_, Content::History(jobs)) => {
                if let Some(id) = panels::history(ui, jobs) {
                    self.open(id);
                }
            }
            (_, Content::Review(review)) => {
                if let Some(page) = panels::findings(ui, review) {
                    self.navigate(page);
                }
            }
            (_, Content::Changes(diff, findings)) => {
                if let Some(index) = panels::comparison(ui, diff, findings) {
                    self.file = index;
                    self.navigate(Page::Changes);
                }
            }
            (_, Content::Graph(graph)) => {
                if let Some(impact) = self.explorer.show(ui, graph) {
                    let api = session.api.clone();
                    let id = self.id.clone();
                    let query = self.explorer.query.clone();
                    self.request(move || {
                        Ok(Reply::Matches(if impact {
                            api.impact(&id, &query)?
                        } else {
                            api.search(&id, &query)?
                        }))
                    });
                }
            }
            (_, Content::Usage(rows)) => panels::usage(ui, rows),
            (_, Content::Empty) => {}
        }
    }
}

impl eframe::App for Desktop {
    fn update(&mut self, ctx: &egui::Context, _: &mut eframe::Frame) {
        self.poll(ctx);
        let busy = self.pending.is_some();
        egui::SidePanel::left("navigation")
            .exact_width(182.)
            .resizable(false)
            .show(ctx, |ui| {
                ui.add_space(16.);
                ui.label(RichText::new("TURUL").strong().size(26.).color(ACCENT));
                ui.colored_label(MUTED, "CODE REVIEW");
                ui.add_space(16.);
                if self.session.is_some() {
                    for page in [
                        Page::History,
                        Page::New,
                        Page::Findings,
                        Page::Changes,
                        Page::Graph,
                        Page::Usage,
                        Page::Account,
                    ] {
                        let scoped = matches!(page, Page::Findings | Page::Changes | Page::Graph);
                        if matches!(page, Page::Findings | Page::Usage) {
                            ui.separator();
                        }
                        ui.add_enabled_ui(!busy && (!scoped || !self.id.is_empty()), |ui| {
                            if ui
                                .selectable_label(
                                    page == self.page,
                                    RichText::new(page.title()).size(16.),
                                )
                                .clicked()
                            {
                                self.navigate(page);
                            }
                        });
                    }
                    if !self.id.is_empty() {
                        ui.add_space(20.);
                        ui.colored_label(MUTED, "ACTIVE REVIEW");
                        ui.monospace(self.id.chars().take(12).collect::<String>());
                        if ui.small_button("Copy ID").clicked() {
                            ctx.copy_text(self.id.clone());
                        }
                    }
                }
            });
        egui::CentralPanel::default().show(ctx, |ui| {
            ui.add_space(12.);
            if self.session.is_some() {
                ui.horizontal(|ui| {
                    ui.heading(self.page.title());
                    if !matches!(self.page, Page::Account | Page::New)
                        && ui
                            .add_enabled(!busy, egui::Button::new("Refresh"))
                            .clicked()
                    {
                        self.navigate(self.page);
                    }
                });
                ui.separator();
            }
            if !self.error.is_empty() {
                ui.colored_label(WARN, &self.error);
            }
            if self.pending.is_some() {
                ctx.request_repaint_after(Duration::from_millis(70));
                ui.horizontal(|ui| {
                    ui.spinner();
                    ui.label("Loading...");
                });
            } else {
                egui::ScrollArea::vertical()
                    .id_salt((self.page as u8, &self.id, self.file))
                    .show(ui, |ui| self.body(ui));
            }
        });
    }
}
