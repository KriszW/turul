//! The controls that every part of the window uses.

use std::f32::consts::TAU;
use std::fmt::Debug;
use std::hash::Hash;
use std::sync::Arc;
use std::time::Duration;

use eframe::egui;
use egui::style::ScrollAnimation;
use egui::{
    Align, Align2, Color32, CornerRadius, CursorIcon, FontId, Frame, Galley, Id, Key, Label,
    Layout, Margin, Modal, Modifiers, Pos2, Rect, Response, RichText, ScrollArea, Sense, Shape,
    Stroke, StrokeKind, TextEdit, TextStyle, Ui, UiBuilder, Widget, WidgetInfo, WidgetType, pos2,
    vec2,
};

use crate::icons;
use crate::theme::{Tone, medium, palette, semibold};

/// The height of the line at the top of a part of the window.
pub const BAR: f32 = 52.0;

// --- focus and keys --------------------------------------------------------------------

/// Whether the keyboard moved the focus last. Only then does a ring show where it is.
fn by_keyboard() -> Id {
    Id::new("the keyboard moved the focus")
}

/// Notes what a person uses. Called once for every frame.
pub fn watch_hands(ctx: &egui::Context) {
    let (keys, pointer) = ctx.input(|input| {
        let keys = [
            Key::Tab,
            Key::ArrowUp,
            Key::ArrowDown,
            Key::ArrowLeft,
            Key::ArrowRight,
        ];
        let moves = keys.into_iter().any(|key| input.key_pressed(key));
        (moves, input.pointer.any_pressed())
    });
    if keys || pointer {
        ctx.data_mut(|data| data.insert_temp(by_keyboard(), keys));
    }
}

/// Shows that a control has the focus, after the keyboard has moved it there.
pub fn ring(ui: &Ui, response: &Response, radius: u8) {
    let moved = ui.data(|data| data.get_temp::<bool>(by_keyboard()));
    if response.has_focus() && moved.unwrap_or_default() {
        let line = Stroke::new(1.5, palette(ui).accent);
        ui.painter()
            .rect_stroke(response.rect, radius, line, StrokeKind::Outside);
    }
}

/// How a key together with the one for commands is written on this computer.
pub fn keys(key: &str) -> String {
    let command = if cfg!(target_os = "macos") {
        "Cmd"
    } else {
        "Ctrl"
    };
    format!("{command}+{key}")
}

/// Takes a key that is not meant for a text field.
pub fn pressed(ui: &Ui, key: Key) -> bool {
    ui.input_mut(|input| input.consume_key(Modifiers::NONE, key))
}

/// Gives the focus to the first control of a view that has just been opened.
pub fn first(fresh: &mut bool, response: &Response) {
    if std::mem::take(fresh) {
        response.request_focus();
    }
}

/// Drops the focus of a control that is not in the window any more.
///
/// A screen reader that is told about such a focus takes the whole program down.
pub fn drop_lost_focus(ctx: &egui::Context) {
    let Some(id) = ctx.memory(egui::Memory::focused) else {
        return;
    };
    if !ctx.viewport(|view| view.this_pass.used_ids.contains_key(&id)) {
        ctx.memory_mut(|memory| memory.surrender_focus(id));
    }
}

/// Keeps a control in view when the keyboard moves to it. A click moves the focus to it as
/// well, so that the way back leads to what was opened.
pub fn link(response: Response) -> Response {
    if response.clicked() {
        response.request_focus();
    }
    if response.gained_focus() && !response.clicked() {
        response.scroll_to_me(None);
    }
    response
}

/// Gives a control without a visible name one for a screen reader.
pub fn name(ui: &Ui, response: &Response, name: &str) {
    let ctx = ui.ctx();
    ctx.accesskit_node_builder(response.id, |node| node.set_label(name));
}

// --- buttons ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    /// Only its words, until somebody points at it.
    Ghost,
    Outline,
    Soft,
    Primary,
    Danger,
}

/// A button with an icon, a text or both.
pub struct Press<'a> {
    text: &'a str,
    name: String,
    icon: Option<char>,
    trail: Option<&'a str>,
    tip: Option<String>,
    kind: Kind,
    tone: Tone,
    is_chosen: bool,
    is_enabled: bool,
    is_wide: bool,
    is_small: bool,
}

impl<'a> Press<'a> {
    pub fn new(text: &'a str) -> Self {
        Self {
            text,
            name: text.to_owned(),
            icon: None,
            trail: None,
            tip: None,
            kind: Kind::Ghost,
            tone: Tone::Soft,
            is_chosen: false,
            is_enabled: true,
            is_wide: false,
            is_small: false,
        }
    }

    /// Only an icon. Its name shows when somebody points at it.
    pub fn icon(icon: char, name: impl Into<String>) -> Self {
        let name = name.into();
        Self {
            icon: Some(icon),
            tip: Some(name.clone()),
            name,
            ..Self::new("")
        }
    }

    pub fn with(mut self, icon: char) -> Self {
        self.icon = Some(icon);
        self
    }

    /// Something in weak letters at the end, such as the keys that do the same.
    pub fn trail(mut self, trail: &'a str) -> Self {
        self.trail = Some(trail);
        self
    }

    /// What it is about, for somebody who does not see what stands around it.
    pub fn about(mut self, about: &str) -> Self {
        self.name = format!("{} {about}", self.name);
        self
    }

    pub fn named(mut self, name: impl Into<String>) -> Self {
        self.name = name.into();
        self
    }

    pub fn tip(mut self, tip: impl Into<String>) -> Self {
        self.tip = Some(tip.into());
        self
    }

    pub fn kind(mut self, kind: Kind) -> Self {
        self.kind = kind;
        self
    }

    pub fn tone(mut self, tone: Tone) -> Self {
        self.tone = tone;
        self
    }

    pub fn chosen(mut self, is_chosen: bool) -> Self {
        self.is_chosen = is_chosen;
        self
    }

    pub fn enabled(mut self, is_enabled: bool) -> Self {
        self.is_enabled = is_enabled;
        self
    }

    /// Takes the whole width, with its text on the left.
    pub fn wide(mut self) -> Self {
        self.is_wide = true;
        self
    }

    pub fn small(mut self) -> Self {
        self.is_small = true;
        self
    }

    pub fn show(self, ui: &mut Ui) -> Response {
        ui.add_enabled(self.is_enabled, self)
    }

    pub fn clicked(self, ui: &mut Ui) -> bool {
        self.show(ui).clicked()
    }

    fn colours(&self, ui: &Ui, response: &Response) -> (Color32, Color32, Color32) {
        let palette = palette(ui);
        let is_near = response.hovered() || response.is_pointer_button_down_on();
        let none = Color32::TRANSPARENT;
        match self.kind {
            Kind::Primary => {
                let fill = if is_near {
                    palette.accent.lerp_to_gamma(palette.text, 0.12)
                } else {
                    palette.accent
                };
                (fill, none, palette.on_accent)
            }
            Kind::Danger => {
                let fill = if is_near {
                    palette.bad.gamma_multiply(0.18)
                } else {
                    none
                };
                (fill, palette.bad.gamma_multiply(0.6), palette.bad)
            }
            Kind::Ghost | Kind::Outline | Kind::Soft => {
                let line = match self.kind {
                    Kind::Outline => palette.line,
                    _ => none,
                };
                let fill = match (is_near || self.is_chosen, self.kind) {
                    (true, Kind::Soft) => palette.line,
                    (true, _) | (_, Kind::Soft) => palette.hover,
                    _ => none,
                };
                let text = if is_near || self.is_chosen {
                    palette.text
                } else {
                    self.tone.colour(ui)
                };
                (fill, line, text)
            }
        }
    }
}

impl Widget for Press<'_> {
    fn ui(self, ui: &mut Ui) -> Response {
        let (height, side, size) = if self.is_small {
            (26.0, 7.0, 14.0)
        } else {
            (32.0, 10.0, 16.0)
        };
        let gap = 8.0;
        let font = if self.is_small {
            FontId::new(12.5, medium())
        } else {
            TextStyle::Button.resolve(ui.style())
        };
        let icon = self.icon.map_or(0.0, |_| size);
        let between = if icon > 0.0 && !self.text.is_empty() {
            gap - 1.0
        } else {
            0.0
        };
        let trail = self.trail.map(|trail| {
            let font = FontId::new(12.0, egui::FontFamily::Proportional);
            one_line(ui, trail, font, Color32::PLACEHOLDER, f32::INFINITY)
        });
        let trailing = trail.as_ref().map_or(0.0, |trail| trail.size().x + gap);
        let around = side * 2.0 + icon + between + trailing;
        let room =
            (ui.available_size_before_wrap().x.max(ui.max_rect().width()) - around).max(20.0);
        let text = one_line(ui, self.text, font, Color32::PLACEHOLDER, room);
        let width = if self.is_wide {
            ui.available_width()
        } else if self.text.is_empty() {
            height
        } else {
            around + text.size().x
        };
        let size_of = vec2(width.round(), height);
        let response = ui.allocate_response(size_of, Sense::click());
        let (is_enabled, is_chosen) = (ui.is_enabled(), self.is_chosen);
        response.widget_info(|| {
            if is_chosen {
                WidgetInfo::selected(WidgetType::Button, is_enabled, true, &self.name)
            } else {
                WidgetInfo::labeled(WidgetType::Button, is_enabled, &self.name)
            }
        });
        let response = link(response);
        let rect = response.rect;
        if ui.is_rect_visible(rect) {
            let (fill, line, colour) = self.colours(ui, &response);
            let radius = if self.is_small { 7 } else { 9 };
            ui.painter().rect(
                rect,
                radius,
                fill,
                Stroke::new(1.0, line),
                StrokeKind::Inside,
            );
            ring(ui, &response, radius);
            let middle = rect.center().y;
            let mut left = if self.text.is_empty() {
                rect.center().x - icon / 2.0
            } else {
                rect.left() + side
            };
            if let Some(sign) = self.icon {
                let at = pos2(left + icon / 2.0, middle);
                paint_icon(ui, at, sign, size, colour);
                left += icon + between;
            }
            let at = Align2::LEFT_CENTER.anchor_size(pos2(left, middle), text.size());
            ui.painter().galley(at.min, text, colour);
            if let Some(trail) = trail {
                let weak = if self.kind == Kind::Primary {
                    colour
                } else {
                    palette(ui).weak
                };
                let at = pos2(rect.right() - side, middle);
                let at = Align2::RIGHT_CENTER.anchor_size(at, trail.size());
                ui.painter().galley(at.min, trail, weak);
            }
        }
        match self.tip {
            Some(tip) if is_enabled => response.on_hover_text(tip),
            _ => response,
        }
    }
}

// --- small things ----------------------------------------------------------------------

pub fn paint_icon(ui: &Ui, at: Pos2, icon: char, size: f32, colour: Color32) {
    let font = FontId::new(size, crate::theme::icons());
    ui.painter()
        .text(at, Align2::CENTER_CENTER, icon, font, colour);
}

/// An icon that stands in a line with a text.
pub fn icon(ui: &mut Ui, icon: char, size: f32, tone: Tone) {
    let (rect, _) = ui.allocate_exact_size(vec2(size, size), Sense::hover());
    paint_icon(ui, rect.center(), icon, size, tone.colour(ui));
}

/// Whether the person wants nothing to move.
pub fn is_still(ui: &Ui) -> bool {
    ui.style().animation_time == 0.0
}

/// Turns while something is being waited for.
pub fn spinner(ui: &mut Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(vec2(size, size), Sense::hover());
    paint_spinner(ui, rect);
}

/// The same in a place that is already there.
pub fn paint_spinner(ui: &Ui, rect: Rect) {
    if !ui.is_rect_visible(rect) {
        return;
    }
    let palette = palette(ui);
    let radius = rect.width() / 2.0 - 1.5;
    let line = Stroke::new(1.75, palette.line);
    ui.painter().circle_stroke(rect.center(), radius, line);
    let start = if is_still(ui) {
        0.0
    } else {
        ui.ctx().request_repaint_after(Duration::from_millis(33));
        let time = ui.input(|input| input.time);
        #[expect(clippy::cast_possible_truncation, reason = "it is less than two")]
        let turn = (time * 1.1).fract() as f32;
        turn * TAU
    };
    let point = |step: u8| {
        let angle = start + f32::from(step) / 14.0 * TAU * 0.3;
        rect.center() + radius * egui::Vec2::angled(angle)
    };
    let points = (0..=14).map(point).collect();
    ui.painter()
        .add(Shape::line(points, Stroke::new(1.75, palette.accent)));
}

/// A part whose controls stay the same ones when something appears above it. Without this,
/// a control would lose the focus then.
pub fn block<R>(ui: &mut Ui, id: impl Hash + Debug, add: impl FnOnce(&mut Ui) -> R) -> R {
    let id = ui.id().with(id);
    ui.scope_builder(UiBuilder::new().id(id), add).inner
}

/// Controls that end where the line ends, in their usual order.
pub fn at_the_end(ui: &mut Ui, name: &str, add: impl FnOnce(&mut Ui)) {
    let id = ui.id().with(name);
    let last = ui.data(|data| data.get_temp::<f32>(id));
    // Without a width, they get all the room there is, so that nothing is cut. The pixel
    // makes up for rounding.
    let room = last.map_or(0.0, |last| ui.available_width() - last - 1.0);
    ui.add_space(room.max(0.0));
    let width = ui.horizontal(add).response.rect.width();
    if last.is_none_or(|last| (last - width).abs() > 0.5) {
        ui.data_mut(|data| data.insert_temp(id, width));
        ui.ctx().request_discard("the width is known now");
    }
}

/// Controls on one line, from the right.
pub fn from_right<R>(ui: &mut Ui, add: impl FnOnce(&mut Ui) -> R) -> R {
    ui.with_layout(Layout::right_to_left(Align::Center), add)
        .inner
}

pub fn heading(ui: &mut Ui, text: impl Into<String>) -> Response {
    ui.add(Label::new(RichText::new(text).heading()).wrap())
}

/// The name of a part of a page.
pub fn title(ui: &mut Ui, text: impl Into<String>) -> Response {
    let font = FontId::new(14.5, semibold());
    ui.add(Label::new(RichText::new(text).font(font)).wrap())
}

/// The name of a group in a list.
pub fn caption(ui: &mut Ui, text: impl Into<String>) -> Response {
    let font = FontId::new(12.0, medium());
    let colour = palette(ui).weak;
    ui.add(Label::new(RichText::new(text).font(font).color(colour)).selectable(false))
}

/// The same above rows, where their text begins.
pub fn list_caption(ui: &mut Ui, text: impl Into<String>) {
    ui.horizontal(|ui| {
        ui.add_space(10.0);
        caption(ui, text);
    });
}

/// The name of a field or of one thing among others.
pub fn label(ui: &mut Ui, text: impl Into<String>) -> Response {
    let font = FontId::new(13.5, medium());
    ui.add(Label::new(RichText::new(text).font(font)))
}

/// A field with one line.
pub fn input(text: &mut String) -> TextEdit<'_> {
    TextEdit::singleline(text)
        .margin(Margin::symmetric(10, 7))
        .desired_width(f32::INFINITY)
}

/// Something that has to be dealt with before anything else.
pub fn dialog(ctx: &egui::Context, id: Id) -> Modal {
    let frame = egui::Frame::popup(&ctx.global_style());
    Modal::new(id).frame(frame.corner_radius(14).inner_margin(Margin::same(20)))
}

/// The line at the top of a part of the window.
pub fn bar<R>(ui: &mut Ui, add: impl FnOnce(&mut Ui) -> R) -> R {
    let size = vec2(ui.available_width(), BAR);
    let (rect, _) = ui.allocate_exact_size(size, Sense::hover());
    let builder = UiBuilder::new()
        .id_salt("bar")
        .max_rect(rect.shrink2(vec2(10.0, 0.0)))
        .layout(Layout::left_to_right(Align::Center));
    ui.scope_builder(builder, |ui| {
        ui.spacing_mut().item_spacing.x = 4.0;
        add(ui)
    })
    .inner
}

pub fn card() -> Frame {
    Frame::new()
        .corner_radius(CornerRadius::same(12))
        .inner_margin(Margin::same(14))
}

/// A surface with a line around it.
pub fn surface<R>(ui: &mut Ui, add: impl FnOnce(&mut Ui) -> R) -> R {
    let palette = palette(ui);
    let frame = card()
        .fill(palette.raised)
        .stroke(Stroke::new(1.0, palette.line));
    let shown = frame.show(ui, |ui| {
        ui.set_width(ui.available_width());
        add(ui)
    });
    shown.inner
}

/// Something that a person should not miss.
pub fn callout<R>(ui: &mut Ui, tone: Tone, sign: char, add: impl FnOnce(&mut Ui) -> R) -> R {
    let colour = tone.colour(ui);
    let frame = Frame::new()
        .corner_radius(CornerRadius::same(10))
        .inner_margin(Margin::symmetric(12, 10))
        .fill(colour.gamma_multiply(0.08))
        .stroke(Stroke::new(1.0, colour.gamma_multiply(0.28)));
    let shown = frame.show(ui, |ui| {
        ui.set_width(ui.available_width());
        ui.horizontal_top(|ui| {
            ui.add_space(1.0);
            ui.vertical(|ui| {
                ui.add_space(2.0);
                icon(ui, sign, 16.0, tone);
            });
            ui.vertical(|ui| add(ui)).inner
        })
        .inner
    });
    shown.inner
}

/// A few words on a coloured ground.
pub fn badge(ui: &mut Ui, text: &str, tone: Tone) -> Response {
    let colour = tone.colour(ui);
    let font = FontId::new(11.5, medium());
    let text = one_line(ui, text, font, colour, ui.max_rect().width() - 14.0);
    let size = vec2((text.size().x + 14.0).round(), 20.0);
    let (rect, response) = ui.allocate_exact_size(size, Sense::hover());
    let words = text.text().to_owned();
    response.widget_info(|| WidgetInfo::labeled(WidgetType::Label, true, &words));
    let fill = match tone {
        Tone::Plain | Tone::Soft | Tone::Weak => palette(ui).hover,
        _ => colour.gamma_multiply(0.14),
    };
    ui.painter().rect_filled(rect, 6, fill);
    let at = Align2::CENTER_CENTER.anchor_size(rect.center(), text.size());
    ui.painter().galley(at.min, text, colour);
    response
}

/// Its own background keeps a text of others from passing for something that Turul says.
pub fn quoted<R>(ui: &mut Ui, add: impl FnOnce(&mut Ui) -> R) -> R {
    let palette = palette(ui);
    let frame = Frame::new()
        .fill(palette.quote)
        .stroke(Stroke::new(1.0, palette.line))
        .corner_radius(CornerRadius::same(8))
        .inner_margin(Margin::symmetric(12, 10));
    let shown = frame.show(ui, |ui| {
        ui.set_width(ui.available_width());
        add(ui)
    });
    shown.inner
}

/// Paints one line of text that ends with an ellipsis when it is too long.
pub fn cut(ui: &Ui, at: Pos2, width: f32, text: &str, font: FontId, colour: Color32) -> f32 {
    let galley = one_line(ui, text, font, colour, width);
    let width = galley.size().x;
    let rect = Align2::LEFT_CENTER.anchor_size(at, galley.size());
    ui.painter().galley(rect.min, galley, colour);
    width
}

pub fn one_line(ui: &Ui, text: &str, font: FontId, colour: Color32, width: f32) -> Arc<Galley> {
    let mut job = egui::text::LayoutJob::simple_singleline(text.into(), font, colour);
    job.wrap = egui::text::TextWrapping::truncate_at_width(width.max(1.0));
    ui.painter().layout_job(job)
}

/// A place that can be pressed, with whatever is painted on it.
pub fn area(ui: &mut Ui, id: Id, rect: Rect, name: &str) -> Response {
    let response = ui.interact(rect, id, Sense::click());
    response.widget_info(|| WidgetInfo::labeled(WidgetType::Button, true, name));
    link(response).on_hover_cursor(CursorIcon::PointingHand)
}

// --- scrolling -------------------------------------------------------------------------

/// Adds up what the keys scroll. Keys that also do something else count only while nothing
/// has the focus, or while no text is being written.
fn scrolled(ui: &Ui, keys: &[(Key, f32, Needs)]) -> f32 {
    let on_top = ui.memory(egui::Memory::top_modal_layer);
    if on_top.is_some_and(|layer| layer != ui.layer_id()) {
        return 0.0;
    }
    let is_writing = ui.ctx().text_edit_focused();
    let is_free = ui.memory(|memory| memory.focused().is_none());
    let may = |needs| match needs {
        Needs::Nothing => true,
        Needs::NoText => !is_writing,
        Needs::NoFocus => is_free,
    };
    let keys = keys
        .iter()
        .filter(|(key, _, needs)| may(*needs) && pressed(ui, *key));
    keys.map(|(_, by, _)| by).sum()
}

#[derive(Clone, Copy)]
enum Needs {
    Nothing,
    NoText,
    NoFocus,
}

/// Scrolls with the keyboard. Returns whether it did.
pub fn scroll_with_keys(ui: &mut Ui) -> bool {
    let page = (ui.clip_rect().height() - 40.0).max(40.0);
    let by = scrolled(
        ui,
        &[
            (Key::PageDown, page, Needs::Nothing),
            (Key::PageUp, -page, Needs::Nothing),
            (Key::End, 1e7, Needs::NoText),
            (Key::Home, -1e7, Needs::NoText),
            (Key::ArrowDown, 40.0, Needs::NoFocus),
            (Key::ArrowUp, -40.0, Needs::NoFocus),
        ],
    );
    if by != 0.0 {
        ui.scroll_with_delta_animation(vec2(0.0, -by), ScrollAnimation::none());
    }
    by != 0.0
}

/// A text that scrolls with the wheel and, if the keys are meant for it, with the keyboard.
pub fn pane<R>(
    ui: &mut Ui,
    id: impl Hash + Debug,
    has_keys: bool,
    add: impl FnOnce(&mut Ui) -> R,
) -> R {
    let area = ScrollArea::vertical().id_salt(&id).auto_shrink(false);
    let shown = area.show(ui, |ui| {
        if has_keys {
            scroll_with_keys(ui);
        }
        block(ui, "content", add)
    });
    shown.inner
}

/// Something that may be wider than the window. The first one in view that is takes the
/// arrow keys.
pub fn sideways<R>(ui: &mut Ui, id: impl Hash + Debug, add: impl FnOnce(&mut Ui) -> R) -> R {
    let id = ui.id().with(id);
    let is_wide = ui.data_mut(|data| data.get_temp::<bool>(id).unwrap_or_default());
    let area = ScrollArea::horizontal()
        .id_salt(id)
        .auto_shrink([false, true]);
    let shown = area.show(ui, |ui| {
        if is_wide && ui.clip_rect().is_positive() {
            let keys = [
                (Key::ArrowRight, 80.0, Needs::NoFocus),
                (Key::ArrowLeft, -80.0, Needs::NoFocus),
            ];
            let by = scrolled(ui, &keys);
            if by != 0.0 {
                ui.scroll_with_delta_animation(vec2(-by, 0.0), ScrollAnimation::none());
            }
        }
        add(ui)
    });
    let is_wide = shown.content_size.x > shown.inner_rect.width() + 1.0;
    ui.data_mut(|data| data.insert_temp(id, is_wide));
    shown.inner
}

/// The middle of a wide window, so that lines do not become too long to read.
pub fn column<R>(ui: &mut Ui, most: f32, add: impl FnOnce(&mut Ui) -> R) -> R {
    let room = ui.available_width();
    let side = if room < 480.0 { 14.0 } else { 24.0 };
    let width = (room - 2.0 * side).min(most).round();
    let left = ((room - width) / 2.0).round();
    let start = ui.cursor().min;
    let rect = Rect::from_min_size(
        pos2(start.x + left, start.y),
        vec2(width, ui.available_height()),
    );
    let builder = UiBuilder::new()
        .id_salt("column")
        .max_rect(rect)
        .layout(Layout::top_down(Align::Min));
    ui.scope_builder(builder, |ui| {
        ui.set_width(width);
        add(ui)
    })
    .inner
}

/// Something in the middle of the window, as long as it fits there.
pub fn middle<R>(
    ui: &mut Ui,
    id: &str,
    most: f32,
    has_keys: bool,
    add: impl FnOnce(&mut Ui) -> R,
) -> R {
    pane(ui, id, has_keys, |ui| {
        let room = ui.clip_rect().height();
        let id = ui.id().with("height");
        let last = ui.data(|data| data.get_temp::<f32>(id));
        // Before its height is known, nothing can be in the middle.
        ui.add_space(((room - last.unwrap_or(420.0)) * 0.42).max(16.0));
        let top = ui.cursor().top();
        let shown = column(ui, most, add);
        let height = ui.cursor().top() - top;
        if last.is_none_or(|last| (last - height).abs() > 1.0) {
            ui.data_mut(|data| data.insert_temp(id, height));
            ui.ctx().request_discard("the height is known now");
        }
        shown
    })
}

/// A page of its own, such as the settings: a heading and what comes below it.
pub fn page_title(ui: &mut Ui, sign: char, text: &str) {
    ui.horizontal(|ui| {
        icon(ui, sign, 22.0, Tone::Accent);
        heading(ui, text);
    });
}

/// The sign of Turul.
pub fn logo(ui: &mut Ui, size: f32) {
    let (rect, _) = ui.allocate_exact_size(vec2(size, size), Sense::hover());
    let accent = crate::theme::DARK.accent;
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "it is small"
    )]
    let radius = (size * 0.26) as u8;
    ui.painter().rect_filled(rect, radius, accent);
    let ink = crate::theme::DARK.on_accent;
    paint_icon(ui, rect.center(), icons::BIRD, size * 0.66, ink);
}
