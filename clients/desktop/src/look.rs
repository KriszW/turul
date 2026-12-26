//! Colours, fonts and the widgets that every part of the window uses.

use std::fmt::Debug;
use std::hash::Hash;
use std::sync::Arc;

use eframe::egui;
use egui::accesskit::Role;
use egui::style::ScrollAnimation;
use egui::{
    Align2, Color32, FontData, FontId, Id, Key, Label, Modifiers, Response, RichText, ScrollArea,
    Sense, StrokeKind, TextStyle, Theme, Ui, UiBuilder, WidgetInfo, WidgetText, WidgetType, vec2,
};
use turul_sdk::models::ReviewState;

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

/// How a question is going. Only an answer looks good: finding nothing does not.
pub fn tone_of(state: ReviewState, statements: Option<u64>) -> Tone {
    match (state, statements) {
        (ReviewState::Queued | ReviewState::Running, _) => Tone::Busy,
        (ReviewState::Completed, None | Some(0)) => Tone::Careful,
        (ReviewState::Completed, _) => Tone::Good,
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
                visuals.hyperlink_color = Color32::from_rgb(0, 85, 170);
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

/// Adds up what the keys scroll. Keys that also do something else count only while nothing
/// has the focus, or while no text is being written.
fn scrolled(ui: &Ui, keys: &[(Key, f32, Needs)]) -> f32 {
    if ui.memory(|memory| memory.top_modal_layer().is_some()) {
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
    if response.gained_focus() {
        response.scroll_to_me(None);
    }
    response
}

/// A text that opens something in this window.
pub fn text_link(ui: &mut Ui, text: impl Into<WidgetText>) -> Response {
    let response = link(ui.link(text));
    // Because its text can be selected, egui calls it a mere text.
    let ctx = ui.ctx();
    ctx.accesskit_node_builder(response.id, |node| node.set_role(Role::Link));
    response
}

/// A part whose controls stay the same ones when something appears above it. Without this,
/// a control would lose the focus then.
pub fn block<R>(ui: &mut Ui, id: impl Hash + Debug, add: impl FnOnce(&mut Ui) -> R) -> R {
    let id = ui.id().with(id);
    ui.scope_builder(UiBuilder::new().id(id), add).inner
}

/// A text that scrolls with the wheel and with the keyboard.
pub fn pane<R>(ui: &mut Ui, id: impl Hash + Debug, add: impl FnOnce(&mut Ui) -> R) -> R {
    let area = ScrollArea::vertical().id_salt(id).auto_shrink(false);
    let shown = area.show(ui, |ui| {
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

/// Gives a control without a visible name one for a screen reader.
pub fn name(ui: &Ui, response: &Response, name: &str) {
    let ctx = ui.ctx();
    ctx.accesskit_node_builder(response.id, |node| node.set_label(name));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_answer_looks_good() {
        for (state, statements, tone) in [
            (ReviewState::Completed, Some(2), Tone::Good),
            (ReviewState::Completed, Some(0), Tone::Careful),
            (ReviewState::Completed, None, Tone::Careful),
            (ReviewState::Running, Some(2), Tone::Busy),
            (ReviewState::Queued, None, Tone::Busy),
            (ReviewState::Failed, Some(2), Tone::Bad),
            (ReviewState::Interrupted, None, Tone::Bad),
            (ReviewState::Cancelled, None, Tone::Bad),
        ] {
            assert_eq!(tone_of(state, statements), tone, "{state:?} {statements:?}");
        }
    }

    /// Not every computer has a font with everything.
    #[test]
    fn the_built_in_fonts_have_every_sign_of_the_window() {
        let ctx = egui::Context::default();
        let _ = ctx.run_ui(egui::RawInput::default(), |_| {});
        let font = FontId::proportional(14.0);
        for sign in [crate::ask::FOLLOWS, "\u{2026}", "\u{b7}", "\u{2022}"] {
            assert!(
                ctx.fonts_mut(|fonts| fonts.has_glyphs(&font, sign)),
                "{sign}"
            );
        }
    }
}
