//! Colours, fonts and the widgets that every part of the window uses.

use std::sync::Arc;

use eframe::egui;
use egui::{
    Align2, Color32, FontData, FontId, Id, Key, Label, Modifiers, Response, RichText, ScrollArea,
    Sense, StrokeKind, TextStyle, Theme, Ui, WidgetInfo, WidgetType, vec2,
};
use turul_sdk::models::{NodeChange, ReviewState, Severity};

/// What a colour says. The words say it too, so nobody has to see the colours.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Tone {
    Plain,
    Weak,
    Good,
    Careful,
    Bad,
    Busy,
}

impl Tone {
    pub fn colour(self, ui: &Ui) -> Color32 {
        let dark = ui.visuals().dark_mode;
        let pick = |on_dark: [u8; 3], on_light: [u8; 3]| {
            let [r, g, b] = if dark { on_dark } else { on_light };
            Color32::from_rgb(r, g, b)
        };
        match self {
            Self::Plain => ui.visuals().text_color(),
            Self::Weak => ui.visuals().weak_text_color(),
            Self::Good => pick([115, 205, 125], [0, 105, 40]),
            Self::Careful => pick([235, 185, 90], [135, 80, 0]),
            Self::Bad => pick([245, 120, 115], [180, 20, 30]),
            Self::Busy => pick([115, 185, 245], [0, 85, 170]),
        }
    }

    /// Shows a line or paragraph.
    pub fn show(self, ui: &mut Ui, text: impl Into<String>) -> Response {
        let text = RichText::new(text).color(self.colour(ui));
        ui.add(Label::new(text).wrap())
    }
}

impl From<Severity> for Tone {
    fn from(severity: Severity) -> Self {
        match severity {
            Severity::Critical | Severity::High => Self::Bad,
            Severity::Medium => Self::Careful,
            Severity::Low => Self::Busy,
        }
    }
}

impl From<NodeChange> for Tone {
    fn from(change: NodeChange) -> Self {
        match change {
            NodeChange::Added => Self::Good,
            NodeChange::Removed => Self::Bad,
            NodeChange::Changed => Self::Careful,
            NodeChange::Unchanged => Self::Weak,
        }
    }
}

/// How a review is going. Only a completed review without findings looks good.
pub fn tone_of(state: ReviewState, findings: Option<u64>) -> Tone {
    match (state, findings) {
        (ReviewState::Queued | ReviewState::Running, _) => Tone::Busy,
        (ReviewState::Completed, Some(0)) => Tone::Good,
        (ReviewState::Completed, _) => Tone::Careful,
        (ReviewState::Failed | ReviewState::Interrupted | ReviewState::Cancelled, _) => Tone::Bad,
    }
}

/// Prepares fonts and spacing.
pub fn set(ctx: &egui::Context) {
    add_fonts(ctx);
    ctx.all_styles_mut(|style| {
        style.spacing.item_spacing = vec2(8.0, 6.0);
        style.spacing.button_padding = vec2(8.0, 3.0);
    });
    // Text that is easier to read than the usual greys.
    for (theme, plain, weak) in [(Theme::Dark, 210, 155), (Theme::Light, 40, 95)] {
        ctx.style_mut_of(theme, |style| {
            let visuals = &mut style.visuals;
            visuals.widgets.noninteractive.fg_stroke.color = Color32::from_gray(plain);
            visuals.widgets.inactive.fg_stroke.color = Color32::from_gray(plain);
            visuals.weak_text_color = Some(Color32::from_gray(weak));
            if theme == Theme::Light {
                visuals.widgets.active.bg_fill = Color32::from_gray(215);
                visuals.widgets.active.weak_bg_fill = Color32::from_gray(215);
            }
        });
    }
}

/// Adds a font of this computer for scripts that the built-in fonts do not have.
fn add_fonts(ctx: &egui::Context) {
    const FONTS: [&str; 8] = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\malgun.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    ];
    let Some(font) = FONTS.iter().find_map(|path| std::fs::read(path).ok()) else {
        return;
    };
    let mut fonts = egui::FontDefinitions::default();
    let data = Arc::new(FontData::from_owned(font));
    fonts.font_data.insert("system".into(), data);
    for family in fonts.families.values_mut() {
        family.push("system".into());
    }
    ctx.set_fonts(fonts);
}

/// Takes a key that is not meant for a text field.
pub fn pressed(ui: &Ui, key: Key) -> bool {
    ui.input_mut(|input| input.consume_key(Modifiers::NONE, key))
}

/// How far the keyboard scrolls the text that is shown. Arrows only do so while no
/// control has the focus, because otherwise they move the focus.
pub fn scroll_keys(ui: &Ui, height: f32) -> egui::Vec2 {
    let page = (height - 40.0).max(40.0);
    let mut by = egui::Vec2::ZERO;
    if ui.ctx().text_edit_focused() || ui.memory(|memory| memory.top_modal_layer().is_some()) {
        return by;
    }
    let is_free = ui.memory(|memory| memory.focused().is_none());
    let keys = [
        (Key::PageDown, vec2(0.0, page), false),
        (Key::PageUp, vec2(0.0, -page), false),
        (Key::End, vec2(0.0, 1e7), false),
        (Key::Home, vec2(0.0, -1e7), false),
        (Key::ArrowDown, vec2(0.0, 40.0), true),
        (Key::ArrowUp, vec2(0.0, -40.0), true),
        (Key::ArrowRight, vec2(40.0, 0.0), true),
        (Key::ArrowLeft, vec2(-40.0, 0.0), true),
    ];
    for (key, step, needs_freedom) in keys {
        if (is_free || !needs_freedom) && pressed(ui, key) {
            by += step;
        }
    }
    by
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

/// Keeps a control in view when the keyboard moves to it.
pub fn link(response: Response) -> Response {
    if response.gained_focus() {
        response.scroll_to_me(None);
    }
    response
}

/// A text that scrolls with the wheel and with the keyboard.
pub fn pane<R>(ui: &mut Ui, id: &str, add: impl FnOnce(&mut Ui) -> R) -> R {
    let area = ScrollArea::vertical().id_salt(id).auto_shrink(false);
    let shown = area.show(ui, |ui| {
        let by = scroll_keys(ui, ui.clip_rect().height());
        if by.y != 0.0 {
            ui.scroll_with_delta_animation(-by, egui::style::ScrollAnimation::none());
        }
        add(ui)
    });
    shown.inner
}

/// One column of a row: its share of the width and what it says.
pub struct Cell {
    pub share: f32,
    pub text: String,
    pub tone: Tone,
}

impl Cell {
    pub fn new(share: f32, text: impl Into<String>, tone: Tone) -> Self {
        Self {
            share,
            text: text.into(),
            tone,
        }
    }
}

/// A line of a list that can be opened with the mouse or the keyboard. Narrow windows
/// leave out the cells before `first`, but a screen reader says them.
pub fn row(ui: &mut Ui, id: Id, cells: &[Cell], first: usize) -> Response {
    let height = ui.text_style_height(&TextStyle::Body) + 10.0;
    let (_, rect) = ui.allocate_space(vec2(ui.available_width(), height));
    let response = ui.interact(rect, id, Sense::click());
    response.widget_info(|| {
        let words: Vec<_> = cells.iter().map(|cell| cell.text.as_str()).collect();
        WidgetInfo::labeled(WidgetType::Button, true, words.join("  "))
    });
    let response = link(response);
    if ui.is_rect_visible(rect) {
        let cells = &cells[first..];
        let look = ui.style().interact(&response);
        if response.hovered() || response.has_focus() {
            let painter = ui.painter();
            painter.rect(rect, 4, look.bg_fill, look.bg_stroke, StrokeKind::Inside);
        }
        let total: f32 = cells.iter().map(|cell| cell.share).sum();
        let mut left = rect.left() + 6.0;
        for cell in cells {
            let width = (rect.width() - 12.0) * cell.share / total;
            let colour = cell.tone.colour(ui);
            cut(ui, [left, rect.center().y], width - 8.0, &cell.text, colour);
            left += width;
        }
    }
    response
}

/// Paints one line of text that ends with an ellipsis when it is too long.
pub fn cut(ui: &Ui, [x, y]: [f32; 2], width: f32, text: &str, colour: Color32) {
    let font = TextStyle::Body.resolve(ui.style());
    let galley = one_line(ui, text, font, colour, width);
    let at = Align2::LEFT_CENTER.anchor_size(egui::pos2(x, y), galley.size());
    ui.painter().galley(at.min, galley, colour);
}

fn one_line(ui: &Ui, text: &str, font: FontId, colour: Color32, width: f32) -> Arc<egui::Galley> {
    let mut job = egui::text::LayoutJob::simple_singleline(text.into(), font, colour);
    job.wrap = egui::text::TextWrapping::truncate_at_width(width.max(1.0));
    ui.painter().layout_job(job)
}

/// The names of the columns above a list.
pub fn columns(ui: &mut Ui, names: &[(f32, &str)]) {
    let height = ui.text_style_height(&TextStyle::Body) + 4.0;
    let (_, rect) = ui.allocate_space(vec2(ui.available_width(), height));
    let total: f32 = names.iter().map(|(share, _)| share).sum();
    let mut left = rect.left() + 6.0;
    for (share, name) in names {
        let width = (rect.width() - 12.0) * share / total;
        let colour = Tone::Weak.colour(ui);
        cut(ui, [left, rect.center().y], width - 8.0, name, colour);
        left += width;
    }
}

/// A button whose name for a screen reader says what it is about.
pub fn button(ui: &mut Ui, text: &str, about: &str) -> Response {
    let response = link(ui.button(text));
    let enabled = response.enabled();
    response.widget_info(|| {
        WidgetInfo::labeled(WidgetType::Button, enabled, format!("{text} {about}"))
    });
    response
}
