//! The conversation: its questions and answers, and the field for the next question.

use eframe::egui;
use egui::style::ScrollAnimation;
use egui::{
    Align, FontId, Label, Layout, Margin, Panel, Rect, RichText, ScrollArea, Ui, UiBuilder, Vec2,
    pos2, vec2,
};
use turul_sdk::app::{App, Load, Section, TOOLS, about};
use turul_sdk::models::QuestionSummary;
use turul_sdk::text::clean_line;
use uuid::Uuid;

use crate::composer::{self, Composer};
use crate::kit::{
    self, Kind, Press, block, caption, cut, from_right, one_line, paint_icon, ring,
    scroll_with_keys,
};
use crate::panel::title;
use crate::theme::{Tone, medium, palette, semibold};
use crate::turn::{Fold, Folds, Turn};
use crate::{Act, icons};

/// How wide a conversation becomes at most.
const WIDTH: f32 = 780.0;
/// How many questions are drawn at first, and how many more each time.
const MOST: usize = 12;
/// A turn is at the top of the view when it is at most so far from it.
const NEAR: f32 = 24.0;

/// What is around the conversation.
#[derive(Clone, Copy)]
pub struct Ground {
    /// The list of conversations is hidden, so its button is here.
    pub has_menu: bool,
    pub has_panel: bool,
    /// Whether the keys that scroll are meant for the conversation.
    pub has_keys: bool,
    /// What was looked up stays unfolded.
    pub keeps_steps: bool,
}

pub struct Chat {
    pub composer: Composer,
    folds: Folds,
    /// How many questions are drawn, counted from the newest.
    most: usize,
    /// The questions that were drawn last, and how far each was from the top of the view.
    drawn: Vec<(Uuid, f32)>,
    /// Counts conversations, so that each scrolls on its own.
    run: u64,
    /// The question that is being brought to the top of the view. Texts that arrive
    /// meanwhile would move it away again.
    jump: Option<Uuid>,
    /// Everything has arrived, so the next jump is the last one.
    is_settled: bool,
    /// The person has sent a question that is not open yet.
    pub awaits: bool,
    /// The question that was asked last. It starts at the top of the view, and its answer
    /// has all the room below.
    asked: Option<Uuid>,
    /// The next question that is opened stays where it is.
    pub stays: bool,
    to_end: bool,
}

impl Default for Chat {
    fn default() -> Self {
        Self {
            composer: Composer::default(),
            folds: Folds::default(),
            most: MOST,
            drawn: Vec::new(),
            run: 0,
            jump: None,
            is_settled: false,
            awaits: false,
            asked: None,
            stays: false,
            to_end: false,
        }
    }
}

/// The questions of the open conversation, the oldest first.
fn questions(app: &App) -> Vec<Uuid> {
    let Some(open) = &app.open else {
        return Vec::new();
    };
    let thread = open.thread.value.iter().flatten();
    let ids: Vec<_> = thread.map(|row| row.id).collect();
    if ids.contains(&open.id) {
        ids
    } else {
        vec![open.id]
    }
}

/// What the open conversation is about.
pub fn heading(app: &App) -> Option<String> {
    let open = app.open.as_ref()?;
    let first = open.thread.value.as_ref().and_then(|thread| thread.first());
    let first = first.map(QuestionSummary::heading);
    let question = open.question.value.as_ref();
    let heading = first.or_else(|| Some(question?.title.line()));
    Some(heading.unwrap_or_else(|| "Loading\u{2026}".into()))
}

impl Chat {
    /// Another question has been opened, or none.
    pub fn opened(&mut self, app: &App) {
        self.composer.wants_focus = true;
        let Some(open) = &app.open else {
            *self = Self {
                composer: std::mem::take(&mut self.composer),
                run: self.run,
                awaits: self.awaits,
                ..Self::default()
            };
            return;
        };
        let was_drawn = |id: Uuid| self.drawn.iter().any(|(drawn, _)| *drawn == id);
        if self.awaits && !was_drawn(open.id) {
            self.awaits = false;
            self.asked = Some(open.id);
        }
        if !questions(app).into_iter().any(was_drawn) {
            self.run += 1;
            self.most = MOST;
            self.drawn.clear();
            self.folds.clear();
        }
        if !std::mem::take(&mut self.stays) {
            self.jump_to(open.id);
        }
    }

    fn jump_to(&mut self, id: Uuid) {
        self.jump = Some(id);
        self.is_settled = false;
    }

    /// Fetches what is going to be drawn. It is cheap to call every time.
    pub fn need(&mut self, app: &mut App) {
        let Some(open) = app.open.as_ref().map(|open| open.id) else {
            return;
        };
        let ids = questions(app);
        let from_end = ids.iter().rev().position(|id| *id == open);
        self.most = self.most.max(from_end.unwrap_or_default() + 1);
        app.need_thread(self.most);
        for id in ids.iter().rev().take(self.most) {
            app.need_of(*id, Section::Answer);
        }
    }

    pub fn fold(&mut self, fold: Fold, is_unfolded: bool) {
        self.folds.insert(fold, is_unfolded);
    }

    /// Goes to the question before or after the one at the top of the view.
    pub fn step(&mut self, by: isize) {
        let mut drawn = self.drawn.iter();
        let next = if by < 0 {
            drawn.rev().find(|(_, top)| *top < -NEAR)
        } else {
            drawn.find(|(_, top)| *top > NEAR)
        };
        if let Some((id, _)) = next.copied() {
            self.jump_to(id);
        }
    }

    pub fn show(&mut self, ui: &mut Ui, app: &mut App, ground: Ground, acts: &mut Vec<Act>) {
        kit::bar(ui, |ui| head(ui, app, ground, acts));
        if app.open.is_none() {
            self.start(ui, app, ground, acts);
            return;
        }
        Panel::bottom("composer")
            .resizable(false)
            .show_separator_line(false)
            .frame(egui::Frame::new().inner_margin(Margin {
                top: 6,
                bottom: 8,
                ..Margin::ZERO
            }))
            .show(ui, |ui| {
                kit::column(ui, WIDTH, |ui| self.composer.show(ui, app, acts));
            });
        egui::CentralPanel::no_frame().show(ui, |ui| self.thread(ui, app, ground, acts));
    }

    // --- a new conversation -----------------------------------------------------------

    fn start(&mut self, ui: &mut Ui, app: &mut App, ground: Ground, acts: &mut Vec<Act>) {
        kit::middle(ui, "start", WIDTH, ground.has_keys, |ui| {
            self.welcome(ui, app, acts);
        });
    }

    fn welcome(&mut self, ui: &mut Ui, app: &mut App, acts: &mut Vec<Act>) {
        ui.vertical_centered(|ui| {
            kit::logo(ui, 44.0);
            ui.add_space(12.0);
            let size = if ui.available_width() < 420.0 {
                22.0
            } else {
                28.0
            };
            let question = RichText::new("What do you want to know?");
            let question = question.family(semibold()).size(size);
            ui.add(Label::new(question).wrap());
        });
        ui.add_space(20.0);
        self.composer.show(ui, app, acts);
        ui.add_space(8.0);
        composer::about_profile(ui, app, acts);
        ui.add_space(14.0);
        let is_empty = app.form.text.trim().is_empty() && app.form.lookups.is_empty();
        let has_model = app.profile().is_some_and(|profile| profile.model.is_some());
        if is_empty && has_model {
            examples(ui, app, acts);
        }
        if app.profile().is_some() {
            caption(ui, "Or look something up yourself");
            ui.horizontal_wrapped(|ui| {
                ui.spacing_mut().item_spacing = vec2(6.0, 6.0);
                for tool in TOOLS {
                    let button = Press::new(title(tool))
                        .with(icons::tool(tool))
                        .kind(Kind::Outline)
                        .tip(about(tool))
                        .small();
                    if button.clicked(ui) {
                        acts.push(Act::Find(tool));
                    }
                }
            });
        }
        ui.add_space(20.0);
    }

    // --- a conversation ---------------------------------------------------------------

    fn thread(&mut self, ui: &mut Ui, app: &App, ground: Ground, acts: &mut Vec<Act>) {
        let ids = questions(app);
        let view = ui.max_rect();
        if self.is_scrolled_by_hand(ui, view) {
            self.jump = None;
        }
        let area = ScrollArea::vertical()
            .id_salt(("thread", self.run))
            .auto_shrink(false);
        let shown = area.show(ui, |ui| {
            if ground.has_keys && scroll_with_keys(ui) {
                self.jump = None;
            }
            kit::column(ui, WIDTH, |ui| {
                self.turns(ui, app, &ids, view, ground, acts)
            });
            if std::mem::take(&mut self.to_end) {
                self.jump = None;
                ui.scroll_to_cursor_animation(Some(Align::BOTTOM), ScrollAnimation::none());
            }
        });
        if self.jump.is_some() {
            let is_settled = is_all_here(app, &self.drawn);
            if std::mem::replace(&mut self.is_settled, is_settled) && is_settled {
                self.jump = None;
            } else if is_settled {
                ui.ctx().request_repaint();
            }
        }
        let below = shown.content_size.y - shown.inner_rect.height() - shown.state.offset.y;
        if below > 80.0 {
            self.end_button(ui, view);
        }
    }

    /// Whoever scrolls decides what is in view.
    fn is_scrolled_by_hand(&self, ui: &Ui, view: Rect) -> bool {
        self.jump.is_some()
            && ui.rect_contains_pointer(view)
            && ui.input(|input| input.smooth_scroll_delta().y != 0.0 || input.pointer.any_pressed())
    }

    fn turns(
        &mut self,
        ui: &mut Ui,
        app: &App,
        ids: &[Uuid],
        view: Rect,
        ground: Ground,
        acts: &mut Vec<Act>,
    ) {
        ui.add_space(8.0);
        let Some(open) = &app.open else { return };
        if let Some(note) = failed(&open.thread) {
            Tone::Careful.show(ui, note);
        }
        let hidden = ids.len().saturating_sub(self.most);
        if hidden > 0 {
            ui.vertical_centered(|ui| {
                let more = Press::new("Show earlier questions").with(icons::UP);
                if more.kind(Kind::Outline).small().clicked(ui) {
                    self.most += MOST;
                    if let Some(first) = ids.get(hidden) {
                        self.jump_to(*first);
                    }
                }
            });
            ui.add_space(12.0);
        }
        let rows = open.thread.value.as_deref().unwrap_or_default();
        self.drawn.clear();
        for (index, id) in ids.iter().enumerate().skip(hidden) {
            let top = ui.cursor().top();
            let is_last = index + 1 == ids.len();
            block(ui, id, |ui| {
                if is_last && self.asked == Some(*id) {
                    ui.set_min_height((view.height() - 20.0).max(0.0));
                }
                let turn = Turn {
                    app,
                    folds: &self.folds,
                    id: *id,
                    row: rows.iter().find(|row| row.id == *id),
                    above: index.checked_sub(1).map(|index| ids[index]),
                    is_last,
                    keeps_steps: ground.keeps_steps,
                };
                turn.show(ui, acts);
                ui.add_space(if is_last { 12.0 } else { 26.0 });
            });
            self.drawn.push((*id, top - view.top()));
            if self.jump == Some(*id) {
                let bottom = ui.cursor().top();
                let rect = Rect::from_x_y_ranges(ui.max_rect().x_range(), top..=bottom);
                ui.scroll_to_rect_animation(rect, Some(Align::TOP), ScrollAnimation::none());
            }
        }
    }

    fn end_button(&mut self, ui: &mut Ui, view: Rect) {
        let middle = pos2(view.center().x, view.bottom() - 26.0);
        let rect = Rect::from_center_size(middle, Vec2::splat(32.0));
        let palette = palette(ui);
        let builder = UiBuilder::new()
            .id_salt("end")
            .max_rect(rect)
            .layout(Layout::left_to_right(Align::Center));
        ui.scope_builder(builder, |ui| {
            ui.painter().rect_filled(rect, 16, palette.raised);
            let button = Press::icon(icons::ARROW_DOWN, "Go to the end").kind(Kind::Outline);
            if button.clicked(ui) {
                self.to_end = true;
                ui.ctx().request_repaint();
            }
        });
    }
}

fn failed<T>(load: &Load<T>) -> Option<String> {
    load.error.as_ref()?;
    load.note()
}

/// Whether everything that was drawn has arrived, or never will.
fn is_all_here(app: &App, drawn: &[(Uuid, f32)]) -> bool {
    let has_thread = app.open.as_ref().is_some_and(|open| {
        let is_known = open.thread.value.is_some() || open.thread.error.is_some();
        is_known || open.question.error.is_some()
    });
    let mut drawn = drawn.iter();
    has_thread
        && drawn.all(|(id, _)| {
            let question = app.opened(*id).map(|open| &open.question);
            question.is_some_and(|question| question.value.is_some() || question.error.is_some())
        })
}

fn head(ui: &mut Ui, app: &App, ground: Ground, acts: &mut Vec<Act>) {
    if ground.has_menu {
        let menu = Press::icon(icons::SIDEBAR, "Show the conversations").tone(Tone::Weak);
        if menu.clicked(ui) {
            acts.push(Act::Sidebar);
        }
        if app.open.is_some() {
            let new = Press::icon(icons::PLUS, "New question").tone(Tone::Weak);
            if new.clicked(ui) {
                acts.push(Act::New);
            }
        }
    } else {
        ui.add_space(8.0);
    }
    from_right(ui, |ui| {
        let name = if ground.has_panel {
            "Close the panel beside"
        } else {
            "Look something up beside"
        };
        let panel = Press::icon(icons::PANEL, name).tone(Tone::Weak);
        if panel.chosen(ground.has_panel).clicked(ui) {
            acts.push(if ground.has_panel {
                Act::ClosePanel
            } else {
                Act::LookUp
            });
        }
        if let Some(open) = &app.open {
            let again = Press::icon(icons::REFRESH, "Read the conversation again");
            if again.tone(Tone::Weak).clicked(ui) {
                acts.push(Act::Refresh);
            }
            if open.tokens || has_names(app) {
                let (sign, name) = if open.tokens {
                    (icons::EYE_OFF, "Show names instead of tokens")
                } else {
                    (icons::EYE, "Show tokens instead of names")
                };
                if Press::icon(sign, name).tone(Tone::Weak).clicked(ui) {
                    acts.push(Act::Tokens(!open.tokens));
                }
            }
        }
        ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
            let Some(heading) = heading(app) else { return };
            let font = FontId::new(14.0, medium());
            ui.add(Label::new(RichText::new(heading).font(font)).truncate());
        });
    });
}

/// Whether an answer has names in it, which the model saw as tokens.
fn has_names(app: &App) -> bool {
    let ids = questions(app);
    let mut opened = ids.iter().filter_map(|id| app.opened(*id));
    opened.any(|open| !open.names.is_untouched())
}

/// Questions that fit the profile, to start from.
fn examples(ui: &mut Ui, app: &App, acts: &mut Vec<Act>) {
    let examples = app.profile().map_or(&[][..], |profile| &profile.examples);
    if examples.is_empty() {
        return;
    }
    let profile = clean_line(&app.form.profile);
    caption(ui, format!("Questions to start with, for {profile}"));
    let columns: usize = if ui.available_width() < 520.0 { 1 } else { 2 };
    for (row, pair) in examples.chunks(columns).enumerate() {
        block(ui, ("examples", row), |ui| {
            ui.columns(columns, |uis| {
                for (index, example) in pair.iter().enumerate() {
                    let text = example.line();
                    if card(&mut uis[index], &text, (row, index)) {
                        acts.push(Act::Suggest(text));
                    }
                }
            });
        });
    }
    ui.add_space(12.0);
}

/// A question that can be taken over. It has two lines at most.
fn card(ui: &mut Ui, text: &str, place: (usize, usize)) -> bool {
    let palette = palette(ui);
    let size = vec2(ui.available_width(), 58.0);
    let (rect, _) = ui.allocate_exact_size(size, egui::Sense::hover());
    let id = ui.id().with(("example", place));
    let response = kit::area(ui, id, rect, text);
    let (fill, line) = if response.hovered() {
        (palette.hover, palette.weak)
    } else {
        (palette.raised, palette.line)
    };
    let stroke = egui::Stroke::new(1.0, line);
    let painter = ui.painter();
    painter.rect(rect, 12, fill, stroke, egui::StrokeKind::Inside);
    paint_icon(
        ui,
        pos2(rect.left() + 20.0, rect.center().y),
        icons::TALK,
        15.0,
        palette.accent,
    );
    let font = FontId::proportional(13.5);
    let mut job = egui::text::LayoutJob::simple(text.to_owned(), font, palette.soft, 0.0);
    job.wrap.max_width = rect.width() - 52.0;
    job.wrap.max_rows = 2;
    let galley = ui.painter().layout_job(job);
    let at = pos2(rect.left() + 38.0, rect.center().y - galley.size().y / 2.0);
    ui.painter().galley(at, galley, palette.soft);
    ring(ui, &response, 12);
    response.on_hover_text(text).clicked()
}

/// A conversation in a list: what it is about, and what is to be said about it.
pub struct Row<'a> {
    pub id: egui::Id,
    pub heading: &'a str,
    /// What a screen reader says after the heading.
    pub about: &'a str,
    /// What stands at the end of the line.
    pub trail: &'a str,
    /// What stands before the heading.
    pub lead: Option<char>,
    /// Something that is worth a look.
    pub sign: Option<(char, Tone)>,
    pub is_running: bool,
    pub is_chosen: bool,
}

impl Row<'_> {
    pub fn show(&self, ui: &mut Ui) -> egui::Response {
        let palette = palette(ui);
        let size = vec2(ui.available_width(), 32.0);
        let (rect, _) = ui.allocate_exact_size(size, egui::Sense::hover());
        let name = format!("{}  {}", self.heading, self.about);
        let row = kit::area(ui, self.id, rect, &name);
        if !ui.is_rect_visible(rect) {
            return row;
        }
        if row.hovered() || self.is_chosen {
            ui.painter().rect_filled(rect, 8, palette.hover);
        }
        ring(ui, &row, 8);
        let middle = rect.center().y;
        let small = FontId::proportional(12.0);
        let trail = one_line(ui, self.trail, small, palette.weak, 70.0);
        let mut right = rect.right() - 10.0 - trail.size().x;
        let at = pos2(right, middle - trail.size().y / 2.0);
        ui.painter().galley(at, trail, palette.weak);
        if self.is_running {
            right -= 20.0;
            let place = Rect::from_center_size(pos2(right + 6.0, middle), Vec2::splat(14.0));
            kit::paint_spinner(ui, place);
        } else if let Some((sign, tone)) = self.sign {
            right -= 20.0;
            paint_icon(ui, pos2(right + 6.0, middle), sign, 13.0, tone.colour(ui));
        }
        let colour = if self.is_chosen || row.hovered() {
            palette.text
        } else {
            palette.soft
        };
        let mut left = rect.left() + 10.0;
        if let Some(lead) = self.lead {
            paint_icon(ui, pos2(left + 8.0, middle), lead, 15.0, palette.weak);
            left += 26.0;
        }
        let font = FontId::proportional(13.5);
        cut(
            ui,
            pos2(left, middle),
            right - left - 8.0,
            self.heading,
            font,
            colour,
        );
        row
    }
}
